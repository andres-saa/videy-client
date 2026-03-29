"""
Videy Cliente API  –  Multi-cuenta + Cifrado AES-256-GCM
=========================================================

Seguridad
---------
  Todas las rutas de API requieren el header:
      X-Client-Secret: <hex(SHA-256("1003.Pazw"))>

  Los cuerpos JSON se reciben y envían cifrados con AES-256-GCM.
  Las subidas multipart solo requieren el header (el cuerpo binario no se cifra).

Auth
  POST /auth/signup                   Crear cuenta nueva en Videy
  POST /auth/login                    Login con cuenta existente

Cuentas locales
  GET  /accounts                      Listar cuentas guardadas
  GET  /accounts/{id}                 Detalle de una cuenta
  POST /accounts/{id}/set-active      Activar cuenta por defecto
  GET  /accounts/{id}/info            Info live en Videy
  GET  /accounts/{id}/sync            Sincronizar uploads de esa cuenta
  DELETE /accounts/{id}               Eliminar cuenta local

Videos
  POST /videos/upload                 Subir video (multipart, usa activa o ?account_id)
  GET  /videos                        Listar (todos o ?account_id=)
  GET  /videos/{slug}                 Detalle
  PATCH /videos/{slug}                Renombrar
  DELETE /videos/{slug}               Eliminar de DB local
"""

import asyncio
import json
import shutil
import sys
from contextlib import asynccontextmanager

# Windows: el SelectorEventLoop no soporta subprocesos (ffmpeg).
# Cambiamos a ProactorEventLoop antes de que uvicorn tome el control.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session
import httpx
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

import videy_client as vc
from bulk_worker import bulk_worker
from database import get_db, init_db
from thumbs import ffmpeg_available, generate_missing_thumbs, generate_thumb_bg, thumb_url
from models import Account, BulkItem, BulkJob, Video, VideoCover, CuratedList, CuratedItem

COVERS_DIR = Path("static") / "covers"
COVERS_DIR.mkdir(parents=True, exist_ok=True)
from schemas import (
    AccountOut,
    AuthResponse,
    BulkJobOut,
    BulkJobSummary,
    LoginRequest,
    SignupRequest,
    UploadResponse,
    VideyAccountInfo,
    VideoOut,
)
from security import decrypt_json, encrypt_json, verify_header


# ── Lifespan ──────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    worker_task = asyncio.create_task(bulk_worker())

    # Generar miniaturas faltantes al arrancar (en background)
    async def _startup_thumbs():
        from database import SessionLocal as _SL
        db = _SL()
        try:
            videos = db.query(Video).all()
            pairs = [(v.slug, v.url) for v in videos]
        finally:
            db.close()
        if pairs:
            await generate_missing_thumbs(pairs)

    asyncio.create_task(_startup_thumbs())
    yield
    worker_task.cancel()
    try:
        await worker_task
    except asyncio.CancelledError:
        pass


# ── Security middleware ────────────────────────────────────────────────────────

class SecurityMiddleware(BaseHTTPMiddleware):
    """
    1. Valida X-Client-Secret en todas las rutas de API.
    2. Descifra body JSON entrante si contiene { "enc": "..." }.
    3. Cifra toda respuesta JSON saliente como { "enc": "..." }.
    """

    _PUBLIC = {"/", "/administrador-melo", "/terms", "/unauthorized", "/docs", "/redoc", "/openapi.json", "/favicon.ico", "/galeria", "/video"}

    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        # Rutas públicas (frontend + docs)
        if path in self._PUBLIC or path.startswith("/static"):
            return await call_next(request)

        # GET /covers, /video-info/ son públicos; /v/ y /*.mp4 son landings públicas de video
        if request.method == "GET" and (
            path == "/covers" or path.startswith("/v/") or path.endswith(".mp4")
            or path.startswith("/video-info/")
        ):
            return await call_next(request)

        # Validar header de autenticación
        if not verify_header(request.headers.get("X-Client-Secret")):
            return JSONResponse(
                {"detail": "Acceso no autorizado. Header X-Client-Secret inválido o ausente."},
                status_code=401,
            )

        # Descifrar body JSON si viene como { "enc": "..." }
        if "application/json" in request.headers.get("content-type", ""):
            raw = await request.body()
            if raw:
                try:
                    payload = json.loads(raw)
                    if "enc" in payload:
                        decrypted = json.dumps(decrypt_json(payload["enc"])).encode()
                        request._body = decrypted  # reemplaza el body cacheado
                except Exception as exc:
                    return JSONResponse(
                        {"detail": f"Error al descifrar payload: {exc}"},
                        status_code=400,
                    )

        # Ejecutar el endpoint
        response = await call_next(request)

        # Cifrar respuesta JSON
        if "application/json" in response.headers.get("content-type", ""):
            body = b"".join([chunk async for chunk in response.body_iterator])
            try:
                data = json.loads(body)
                encrypted = encrypt_json(data)
                return Response(
                    content=json.dumps({"enc": encrypted}),
                    media_type="application/json",
                    status_code=response.status_code,
                )
            except Exception:
                return Response(
                    content=body,
                    media_type="application/json",
                    status_code=response.status_code,
                )

        return response


# ── App ───────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Videy Cliente API",
    description="API local multi-cuenta con cifrado AES-256-GCM para videy.co.",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(SecurityMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/", include_in_schema=False)
async def serve_landing():
    return FileResponse("static/landing.html")


@app.get("/administrador-melo", include_in_schema=False)
async def serve_frontend():
    return FileResponse("static/index.html")


@app.get("/terms", include_in_schema=False)
async def serve_terms():
    return FileResponse("static/terms.html")


@app.get("/unauthorized", include_in_schema=False)
async def serve_unauthorized():
    return FileResponse("static/unauthorized.html")


@app.get("/galeria", include_in_schema=False)
async def serve_gallery():
    return FileResponse("static/galeria.html")


@app.get("/video-info/{slug}", include_in_schema=False)
def get_video_info_public(slug: str, db: Session = Depends(get_db)):
    """Endpoint público: devuelve url y nombre de un video por slug (sin auth)."""
    v = db.get(Video, slug)
    if not v:
        raise HTTPException(status_code=404, detail="Video no encontrado.")
    return {"slug": v.slug, "name": v.name, "url": v.url}


@app.get("/v/{video_slug}", include_in_schema=False)
async def serve_video_landing(video_slug: str):
    return FileResponse("static/video.html")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_account_or_404(account_id: int, db: Session) -> Account:
    acc = db.get(Account, account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="Cuenta no encontrada.")
    return acc


def _get_active_account(db: Session) -> Account:
    acc = db.query(Account).filter(Account.is_active == True).first()  # noqa: E712
    if not acc:
        raise HTTPException(
            status_code=400,
            detail="No hay cuenta activa. Usa POST /accounts/{id}/set-active.",
        )
    return acc


def _resolve_account(db: Session, account_id: Optional[int]) -> Account:
    return _get_account_or_404(account_id, db) if account_id else _get_active_account(db)


def _deactivate_all(db: Session) -> None:
    db.query(Account).filter(Account.is_active == True).update({"is_active": False})  # noqa: E712


def _save_account(db: Session, email: str, token_key: str, token_secret: str, make_active: bool) -> Account:
    existing = db.query(Account).filter(Account.email == email).first()
    if existing:
        existing.token_key = token_key
        existing.token_secret = token_secret
        acc = existing
    else:
        acc = Account(email=email, token_key=token_key, token_secret=token_secret)
        db.add(acc)
        db.flush()

    if make_active:
        _deactivate_all(db)
        acc.is_active = True

    db.commit()
    db.refresh(acc)
    return acc


def _video_out(video: Video) -> VideoOut:
    return VideoOut(
        slug=video.slug,
        name=video.name,
        url=video.url,
        thumb_url=thumb_url(video.slug),
        created_at=video.created_at,
        videy_created_ms=video.videy_created_ms,
        synced_from_videy=video.synced_from_videy,
        account_id=video.account_id,
        account_email=video.account.email if video.account else None,
    )


# ── Auth ──────────────────────────────────────────────────────────────────────

@app.post("/auth/signup", response_model=AuthResponse, status_code=201, tags=["Auth"])
async def signup(
    body: SignupRequest,
    set_active: bool = Query(True),
    db: Session = Depends(get_db),
):
    """Crea una cuenta nueva en Videy y la guarda localmente."""
    try:
        data = await vc.signup(body.email, body.password)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    acc = _save_account(db, body.email, data["token_key"], data["token_secret"], make_active=set_active)
    return AuthResponse(
        id=acc.id, email=acc.email,
        token_key=acc.token_key, token_secret=acc.token_secret,
        is_active=acc.is_active, message="Cuenta creada y guardada.",
    )


@app.post("/auth/login", response_model=AuthResponse, tags=["Auth"])
async def login(
    body: LoginRequest,
    set_active: bool = Query(True),
    db: Session = Depends(get_db),
):
    """Inicia sesión con una cuenta existente y la guarda localmente."""
    try:
        data = await vc.login(body.email, body.password)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    acc = _save_account(db, body.email, data["token_key"], data["token_secret"], make_active=set_active)
    return AuthResponse(
        id=acc.id, email=acc.email,
        token_key=acc.token_key, token_secret=acc.token_secret,
        is_active=acc.is_active, message="Sesión iniciada correctamente.",
    )


# ── Cuentas ───────────────────────────────────────────────────────────────────

@app.get("/accounts", response_model=list[AccountOut], tags=["Cuentas"])
def list_accounts(db: Session = Depends(get_db)):
    return db.query(Account).order_by(Account.created_at.desc()).all()


@app.get("/accounts/{account_id}", response_model=AccountOut, tags=["Cuentas"])
def get_local_account(account_id: int, db: Session = Depends(get_db)):
    return _get_account_or_404(account_id, db)


@app.post("/accounts/{account_id}/set-active", response_model=AccountOut, tags=["Cuentas"])
def set_active_account(account_id: int, db: Session = Depends(get_db)):
    """Activa una cuenta como predeterminada y desactiva las demás."""
    acc = _get_account_or_404(account_id, db)
    _deactivate_all(db)
    acc.is_active = True
    db.commit()
    db.refresh(acc)
    return acc


@app.get("/accounts/{account_id}/info", response_model=VideyAccountInfo, tags=["Cuentas"])
async def get_videy_account_info(account_id: int, db: Session = Depends(get_db)):
    """Consulta la información de la cuenta directamente en Videy."""
    acc = _get_account_or_404(account_id, db)
    try:
        data = await vc.get_account(acc.token_key, acc.token_secret)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return VideyAccountInfo(**data)


@app.get("/accounts/{account_id}/sync", tags=["Cuentas"])
async def sync_account_uploads(account_id: int, db: Session = Depends(get_db)):
    """Sincroniza uploads de Videy a la DB local (solo agrega nuevos)."""
    acc = _get_account_or_404(account_id, db)
    try:
        remote_videos = await vc.get_uploads(acc.token_key, acc.token_secret)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    added = 0
    new_slugs = []
    for v in remote_videos:
        slug = v["id"]
        if not db.get(Video, slug):
            url = vc.video_url(slug)
            db.add(Video(
                slug=slug, name=slug, url=url,
                videy_created_ms=v.get("created"),
                synced_from_videy=True,
                created_at=datetime.now(timezone.utc),
                account_id=acc.id,
            ))
            new_slugs.append((slug, url))
            added += 1

    db.commit()

    if new_slugs:
        asyncio.create_task(generate_missing_thumbs(new_slugs))

    return {"account_id": acc.id, "account_email": acc.email, "synced": added, "total_remote": len(remote_videos)}


@app.delete("/accounts/{account_id}", status_code=204, tags=["Cuentas"])
def delete_account(account_id: int, db: Session = Depends(get_db)):
    """Elimina la cuenta local junto con todos sus videos."""
    acc = _get_account_or_404(account_id, db)
    db.delete(acc)
    db.commit()


# ── Videos ────────────────────────────────────────────────────────────────────

@app.post("/videos/upload", response_model=UploadResponse, status_code=201, tags=["Videos"])
async def upload_video(
    file: UploadFile = File(...),
    name: Optional[str] = Form(None),
    account_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
):
    """
    Sube un video a Videy y lo guarda en la DB.
    - **name**: nombre personalizado (usa el slug si se omite).
    - **account_id**: usa la cuenta activa si se omite.
    """
    acc = _resolve_account(db, account_id)
    file_bytes = await file.read()

    try:
        data = await vc.upload_video(file_bytes, file.filename or "video.mp4", acc.token_key, acc.token_secret)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    slug = data["id"]
    video_name = name.strip() if name and name.strip() else slug
    url = vc.video_url(slug)

    db.add(Video(slug=slug, name=video_name, url=url, created_at=datetime.now(timezone.utc), account_id=acc.id))
    db.commit()

    asyncio.create_task(generate_thumb_bg(slug, url))

    return UploadResponse(slug=slug, name=video_name, url=url, account_email=acc.email, message="Video subido.")


class _UploadFromUrlBody(BaseModel):
    url: str
    name: Optional[str] = None
    account_id: Optional[int] = None


@app.post("/videos/upload-from-url", response_model=UploadResponse, status_code=201, tags=["Videos"])
async def upload_video_from_url(body: _UploadFromUrlBody, db: Session = Depends(get_db)):
    """
    Descarga un video desde una URL pública y lo sube a Videy.
    - **url**: enlace directo al archivo de video (mp4, etc.).
    - **name**: nombre personalizado (usa el slug si se omite).
    - **account_id**: usa la cuenta activa si se omite.
    """
    acc = _resolve_account(db, body.account_id)

    try:
        async with httpx.AsyncClient(timeout=180, follow_redirects=True) as client:
            resp = await client.get(body.url)
            resp.raise_for_status()
            file_bytes = resp.content
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"No se pudo descargar el video: {exc}")

    filename = body.url.split("/")[-1].split("?")[0] or "video.mp4"
    if "." not in filename:
        filename += ".mp4"

    try:
        data = await vc.upload_video(file_bytes, filename, acc.token_key, acc.token_secret)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    slug = data["id"]
    video_name = body.name.strip() if body.name and body.name.strip() else slug
    url = vc.video_url(slug)

    db.add(Video(slug=slug, name=video_name, url=url, created_at=datetime.now(timezone.utc), account_id=acc.id))
    db.commit()
    asyncio.create_task(generate_thumb_bg(slug, url))

    return UploadResponse(slug=slug, name=video_name, url=url, account_email=acc.email, message="Video subido desde URL.")


@app.get("/videos", response_model=list[VideoOut], tags=["Videos"])
def list_videos(account_id: Optional[int] = Query(None), db: Session = Depends(get_db)):
    q = db.query(Video)
    if account_id:
        q = q.filter(Video.account_id == account_id)
    return [_video_out(v) for v in q.order_by(Video.created_at.desc()).all()]


@app.get("/videos/{slug}", response_model=VideoOut, tags=["Videos"])
def get_video(slug: str, db: Session = Depends(get_db)):
    v = db.get(Video, slug)
    if not v:
        raise HTTPException(status_code=404, detail="Video no encontrado.")
    return _video_out(v)


@app.patch("/videos/{slug}", response_model=VideoOut, tags=["Videos"])
def rename_video(slug: str, name: str, db: Session = Depends(get_db)):
    v = db.get(Video, slug)
    if not v:
        raise HTTPException(status_code=404, detail="Video no encontrado.")
    v.name = name.strip()
    db.commit()
    db.refresh(v)
    return _video_out(v)


@app.delete("/videos/{slug}", status_code=204, tags=["Videos"])
def delete_video(slug: str, db: Session = Depends(get_db)):
    v = db.get(Video, slug)
    if not v:
        raise HTTPException(status_code=404, detail="Video no encontrado.")
    db.delete(v)
    db.commit()


# ── Bulk Jobs ─────────────────────────────────────────────────────────────────

def _bulk_job_out(job: BulkJob, include_items: bool = False) -> dict:
    d = {
        "id": job.id,
        "account_id": job.account_id,
        "account_email": job.account.email if job.account else None,
        "status": job.status,
        "total": job.total,
        "done": job.done,
        "failed": job.failed,
        "created_at": job.created_at.isoformat(),
    }
    if include_items:
        d["items"] = [
            {
                "id": it.id,
                "source_url": it.source_url,
                "name": it.name,
                "status": it.status,
                "slug": it.slug,
                "videy_url": it.videy_url,
                "local_path": it.local_path,
                "error": it.error,
                "processed_at": it.processed_at.isoformat() if it.processed_at else None,
            }
            for it in job.items
        ]
    return d


@app.post("/bulk-jobs", status_code=201, tags=["Bulk"])
async def create_bulk_job(
    file: UploadFile = File(..., description="Archivo TXT con URLs (una por línea)"),
    account_id: Optional[int] = Form(None, description="Cuenta a usar (activa por defecto)"),
    db: Session = Depends(get_db),
):
    """
    Crea una cola de subida masiva a partir de un archivo TXT.

    Cada línea del TXT debe contener una URL de video. Las líneas vacías o que
    comiencen con `#` se ignoran.
    El worker descargará y subirá un video cada **60 segundos** para evitar bans.
    """
    content = await file.read()
    lines = content.decode("utf-8", errors="ignore").splitlines()
    urls = [l.strip() for l in lines if l.strip() and not l.strip().startswith("#")]

    if not urls:
        raise HTTPException(status_code=400, detail="El archivo no contiene URLs válidas.")

    # Validar cuenta si se especificó
    if account_id:
        _get_account_or_404(account_id, db)

    job = BulkJob(account_id=account_id, total=len(urls), status="pending")
    db.add(job)
    db.flush()

    for url in urls:
        db.add(BulkItem(job_id=job.id, source_url=url, status="pending"))

    db.commit()
    db.refresh(job)

    return {
        "id": job.id,
        "total": job.total,
        "status": job.status,
        "message": f"Cola creada con {job.total} videos. Se procesará uno cada 60 s.",
        "estimated_minutes": job.total,
    }


@app.get("/bulk-jobs", tags=["Bulk"])
def list_bulk_jobs(db: Session = Depends(get_db)):
    """Lista todos los jobs de subida masiva (sin items detallados)."""
    jobs = db.query(BulkJob).order_by(BulkJob.created_at.desc()).all()
    return [_bulk_job_out(j) for j in jobs]


@app.get("/bulk-jobs/{job_id}", tags=["Bulk"])
def get_bulk_job(job_id: int, db: Session = Depends(get_db)):
    """Detalle de un job incluyendo todos sus items."""
    job = db.get(BulkJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job no encontrado.")
    return _bulk_job_out(job, include_items=True)


@app.get("/system/ffmpeg", tags=["Sistema"])
async def check_ffmpeg():
    """Comprueba si ffmpeg está disponible para generar miniaturas."""
    ok = await ffmpeg_available()
    return {"ffmpeg_available": ok, "thumbs_dir": "static/thumbs/"}


@app.post("/system/thumbs/generate", tags=["Sistema"])
async def regenerate_thumbs(force: bool = Query(False), db: Session = Depends(get_db)):
    """
    Genera miniaturas para todos los videos (background).
    - **force=true**: regenera también las que ya existen (útil tras cambiar el tamaño).
    """
    if not await ffmpeg_available():
        raise HTTPException(status_code=503, detail="ffmpeg no disponible.")
    videos = db.query(Video).all()
    pairs = [(v.slug, v.url) for v in videos]
    asyncio.create_task(generate_missing_thumbs(pairs, force=force))
    return {"message": f"Generando miniaturas para {len(pairs)} videos en background.", "force": force}


# ── Video Covers ──────────────────────────────────────────────────────────────

_ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
_EXT_MAP = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}


def _cover_out(cover: VideoCover) -> dict:
    return {
        "id": cover.id,
        "combined_slug": cover.combined_slug,
        "photo_id": cover.photo_id,
        "video_slug": cover.video_slug,
        "title": cover.title,
        "image_url": f"/static/covers/{cover.combined_slug}.{cover.image_ext}",
        "videy_url": f"https://videy.co/v?id={cover.video_slug}",
        "created_at": cover.created_at.isoformat(),
    }


@app.get("/covers", tags=["Portadas"])
def list_covers(video_slug: Optional[str] = Query(None), db: Session = Depends(get_db)):
    """Lista portadas de video. Filtra por ?video_slug= para un video específico (endpoint público)."""
    q = db.query(VideoCover)
    if video_slug:
        q = q.filter(VideoCover.video_slug == video_slug)
    covers = q.order_by(VideoCover.photo_id.asc()).all()
    return [_cover_out(c) for c in covers]


@app.post("/covers", status_code=201, tags=["Portadas"])
async def upload_cover(
    combined_slug: str = Form(..., description="Ej: 001OkbtMk2a1 → foto 001, video OkbtMk2a1"),
    image: UploadFile = File(...),
    title: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    """
    Sube una imagen de portada para un video.
    - **combined_slug**: primeros 3 chars = ID de foto, resto = slug de Videy.
    - **image**: archivo de imagen (JPG, PNG, WEBP, GIF).
    - **title**: título opcional para mostrar en la galería.
    """
    combined_slug = combined_slug.strip()
    if len(combined_slug) <= 3:
        raise HTTPException(status_code=400, detail="combined_slug debe tener más de 3 caracteres.")

    content_type = image.content_type or ""
    if content_type not in _ALLOWED_IMAGE_TYPES:
        raise HTTPException(status_code=415, detail=f"Tipo de imagen no soportado: {content_type}. Usa JPG, PNG, WEBP o GIF.")

    photo_id = combined_slug[:3]
    video_slug = combined_slug[3:]
    ext = _EXT_MAP[content_type]

    image_bytes = await image.read()
    dest = COVERS_DIR / f"{combined_slug}.{ext}"
    dest.write_bytes(image_bytes)

    existing = db.query(VideoCover).filter(VideoCover.combined_slug == combined_slug).first()
    if existing:
        existing.image_ext = ext
        existing.title = title.strip() if title and title.strip() else existing.title
        db.commit()
        db.refresh(existing)
        return _cover_out(existing)

    cover = VideoCover(
        combined_slug=combined_slug,
        photo_id=photo_id,
        video_slug=video_slug,
        image_ext=ext,
        title=title.strip() if title and title.strip() else None,
    )
    db.add(cover)
    db.commit()
    db.refresh(cover)
    return _cover_out(cover)


@app.patch("/covers/{combined_slug}", tags=["Portadas"])
def update_cover_title(combined_slug: str, title: str, db: Session = Depends(get_db)):
    """Actualiza el título de una portada."""
    cover = db.query(VideoCover).filter(VideoCover.combined_slug == combined_slug).first()
    if not cover:
        raise HTTPException(status_code=404, detail="Portada no encontrada.")
    cover.title = title.strip()
    db.commit()
    db.refresh(cover)
    return _cover_out(cover)


@app.delete("/covers/{combined_slug}", status_code=204, tags=["Portadas"])
def delete_cover(combined_slug: str, db: Session = Depends(get_db)):
    """Elimina una portada de la DB y su archivo de imagen."""
    cover = db.query(VideoCover).filter(VideoCover.combined_slug == combined_slug).first()
    if not cover:
        raise HTTPException(status_code=404, detail="Portada no encontrada.")
    img_path = COVERS_DIR / f"{combined_slug}.{cover.image_ext}"
    if img_path.exists():
        img_path.unlink()
    db.delete(cover)
    db.commit()


# ── Bulk Jobs ─────────────────────────────────────────────────────────────────

@app.delete("/bulk-jobs/{job_id}/cancel", status_code=200, tags=["Bulk"])
def cancel_bulk_job(job_id: int, db: Session = Depends(get_db)):
    """
    Cancela un job: marca como 'cancelled' todos sus items pendientes
    y el job mismo. Los items ya procesados no se modifican.
    """
    job = db.get(BulkJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job no encontrado.")
    if job.status == "completed":
        raise HTTPException(status_code=400, detail="El job ya está completado.")

    cancelled = 0
    for it in job.items:
        if it.status == "pending":
            it.status = "cancelled"
            cancelled += 1

    job.status = "cancelled"
    db.commit()
    return {"cancelled_items": cancelled, "message": "Job cancelado."}


# ── Curated Lists ─────────────────────────────────────────────────────────────

def _curated_summary(cl: CuratedList) -> dict:
    kept = sum(1 for i in cl.items if i.is_kept)
    return {
        "id": cl.id,
        "name": cl.name,
        "total": len(cl.items),
        "kept": kept,
        "discarded": len(cl.items) - kept,
        "created_at": cl.created_at.isoformat(),
    }


def _curated_item_out(item: CuratedItem) -> dict:
    return {"id": item.id, "url": item.url, "position": item.position, "is_kept": item.is_kept}


@app.post("/curated", status_code=201, tags=["Curador"])
async def create_curated_list(
    file: UploadFile = File(...),
    name: str = Form("Sin nombre"),
    db: Session = Depends(get_db),
):
    """Importa un TXT de URLs y crea una lista curada."""
    content = await file.read()
    lines = content.decode("utf-8", errors="ignore").splitlines()
    urls = [l.strip() for l in lines if l.strip() and not l.strip().startswith("#")]
    if not urls:
        raise HTTPException(status_code=400, detail="El archivo no contiene URLs válidas.")

    cl = CuratedList(name=name.strip() or "Sin nombre")
    db.add(cl)
    db.flush()
    for i, url in enumerate(urls):
        db.add(CuratedItem(list_id=cl.id, url=url, position=i))
    db.commit()
    db.refresh(cl)
    return _curated_summary(cl)


@app.get("/curated", tags=["Curador"])
def list_curated(db: Session = Depends(get_db)):
    """Lista todas las listas curadas."""
    return [_curated_summary(cl) for cl in
            db.query(CuratedList).order_by(CuratedList.created_at.desc()).all()]


@app.get("/curated/{list_id}", tags=["Curador"])
def get_curated(list_id: int, db: Session = Depends(get_db)):
    """Detalle de una lista con todos sus items."""
    cl = db.get(CuratedList, list_id)
    if not cl:
        raise HTTPException(status_code=404, detail="Lista no encontrada.")
    result = _curated_summary(cl)
    result["items"] = [_curated_item_out(i) for i in cl.items]
    return result


@app.patch("/curated/{list_id}/items/{item_id}", tags=["Curador"])
def toggle_curated_item(
    list_id: int, item_id: int,
    is_kept: bool = Query(...),
    db: Session = Depends(get_db),
):
    """Marca un item como conservado o descartado."""
    item = db.get(CuratedItem, item_id)
    if not item or item.list_id != list_id:
        raise HTTPException(status_code=404, detail="Item no encontrado.")
    item.is_kept = is_kept
    db.commit()
    return _curated_item_out(item)


@app.delete("/curated/{list_id}", status_code=204, tags=["Curador"])
def delete_curated_list(list_id: int, db: Session = Depends(get_db)):
    """Elimina una lista curada y todos sus items."""
    cl = db.get(CuratedList, list_id)
    if not cl:
        raise HTTPException(status_code=404, detail="Lista no encontrada.")
    db.delete(cl)
    db.commit()


@app.get("/curated/{list_id}/export", tags=["Curador"])
def export_curated(list_id: int, db: Session = Depends(get_db)):
    """Devuelve las URLs conservadas como texto plano (.txt)."""
    cl = db.get(CuratedList, list_id)
    if not cl:
        raise HTTPException(status_code=404, detail="Lista no encontrada.")
    urls = "\n".join(i.url for i in cl.items if i.is_kept)
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(
        content=urls,
        headers={"Content-Disposition": f'attachment; filename="{cl.name}.txt"'},
    )


@app.post("/bulk-jobs/from-curated", status_code=201, tags=["Bulk"])
async def create_bulk_job_from_curated(
    list_id: int = Query(..., description="ID de la lista curada a usar"),
    account_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    """Crea una cola de subida masiva a partir de una lista curada (solo URLs conservadas)."""
    cl = db.get(CuratedList, list_id)
    if not cl:
        raise HTTPException(status_code=404, detail="Lista no encontrada.")
    if account_id:
        _get_account_or_404(account_id, db)

    urls = [i.url for i in cl.items if i.is_kept]
    if not urls:
        raise HTTPException(status_code=400, detail="La lista no tiene URLs conservadas.")

    job = BulkJob(account_id=account_id, total=len(urls), status="pending")
    db.add(job)
    db.flush()
    for url in urls:
        db.add(BulkItem(job_id=job.id, source_url=url, status="pending"))
    db.commit()
    db.refresh(job)
    return {
        "id": job.id, "total": job.total, "status": job.status,
        "message": f"Cola creada con {job.total} URLs de '{cl.name}'.",
        "estimated_minutes": job.total,
    }


# ── Catch-all: /{combined_slug}.mp4 landings ─────────────────────────────────
# MUST be last — any more-specific route above takes priority.

@app.get("/{slug_file}", include_in_schema=False)
async def serve_cover_landing(slug_file: str):
    """Sirve la landing de portada para URLs del tipo /001OkbtMk2a1.mp4"""
    if slug_file.endswith(".mp4") and len(slug_file) > 7:
        return FileResponse("static/video.html")
    raise HTTPException(status_code=404)
