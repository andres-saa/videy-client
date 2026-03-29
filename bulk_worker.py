"""
Worker de subida masiva
=======================
- Procesa un item de la cola cada 60 segundos (para no ser baneado en Videy).
- Por cada item:
    1. Descarga el video desde la URL fuente → lo guarda en downloads/ como backup.
    2. Sube el archivo a Videy con las credenciales de la cuenta asignada.
    3. Guarda el video en la tabla `videos` de la DB local.
- Si falla la descarga o la subida, marca el item como "failed" y sigue con el siguiente.
- El worker se reinicia automáticamente con la aplicación y retoma items pendientes.
"""

import asyncio
import os
from datetime import datetime, timezone
from pathlib import Path

import httpx

import videy_client as vc
from database import SessionLocal
from models import Account, BulkItem, BulkJob, Video
from thumbs import generate_thumb

DOWNLOADS_DIR = Path("downloads")
DOWNLOADS_DIR.mkdir(exist_ok=True)


def _filename_from_url(url: str, fallback: str) -> str:
    """Extrae el nombre de archivo de una URL, o usa el fallback."""
    name = url.split("?")[0].rstrip("/").split("/")[-1]
    return name if name and "." in name else fallback


def _check_job_done(job: BulkJob) -> None:
    if job.done + job.failed >= job.total:
        job.status = "completed"


async def process_item(item_id: int) -> None:
    """Descarga y sube un item de la cola."""
    db = SessionLocal()
    try:
        item: BulkItem = db.get(BulkItem, item_id)
        if not item or item.status != "pending":
            return

        job: BulkJob = db.get(BulkJob, item.job_id)
        if not job or job.status == "cancelled":
            item.status = "cancelled"
            db.commit()
            return

        # Resolver cuenta a usar
        acc: Account | None = None
        if job.account_id:
            acc = db.get(Account, job.account_id)
        if not acc:
            acc = db.query(Account).filter(Account.is_active == True).first()  # noqa: E712
        if not acc:
            item.status = "failed"
            item.error = "Sin cuenta activa. Activa una cuenta en /accounts."
            job.failed += 1
            _check_job_done(job)
            db.commit()
            return

        # ── 1. Descarga ──────────────────────────────────────────────────────
        item.status = "downloading"
        db.commit()

        fallback_name = f"bulk_j{item.job_id}_i{item.id}.mp4"
        filename = _filename_from_url(item.source_url, fallback_name)
        save_path = DOWNLOADS_DIR / f"j{item.job_id}_i{item.id}_{filename}"

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(30, read=300),
                follow_redirects=True,
            ) as client:
                async with client.stream("GET", item.source_url) as resp:
                    resp.raise_for_status()
                    with open(save_path, "wb") as f:
                        async for chunk in resp.aiter_bytes(512 * 1024):
                            f.write(chunk)
        except Exception as exc:
            item.status = "failed"
            item.error = f"Descarga fallida: {exc}"
            job.failed += 1
            _check_job_done(job)
            db.commit()
            return

        item.local_path = str(save_path)

        # ── 2. Subida a Videy ────────────────────────────────────────────────
        item.status = "uploading"
        db.commit()

        try:
            file_bytes = save_path.read_bytes()
            data = await vc.upload_video(
                file_bytes, filename, acc.token_key, acc.token_secret
            )
        except Exception as exc:
            item.status = "failed"
            item.error = f"Subida fallida: {exc}"
            job.failed += 1
            _check_job_done(job)
            db.commit()
            return

        slug = data["id"]
        videy_url = vc.video_url(slug)
        video_name = item.name or os.path.splitext(filename)[0]

        # ── 3. Guardar en tabla videos ───────────────────────────────────────
        if not db.get(Video, slug):
            db.add(Video(
                slug=slug,
                name=video_name,
                url=videy_url,
                created_at=datetime.now(timezone.utc),
                synced_from_videy=False,
                account_id=acc.id,
            ))

        item.status = "done"
        item.slug = slug
        item.videy_url = videy_url
        item.processed_at = datetime.now(timezone.utc)
        job.done += 1
        _check_job_done(job)
        db.commit()

        print(f"[BulkWorker] ✓ item {item_id} → {videy_url}")
        await generate_thumb(slug, videy_url)

    except Exception as exc:
        db.rollback()
        # Reabrir sesión para registrar el error sin fallar
        db2 = SessionLocal()
        try:
            it = db2.get(BulkItem, item_id)
            if it:
                it.status = "failed"
                it.error = str(exc)[:500]
                jb = db2.get(BulkJob, it.job_id)
                if jb:
                    jb.failed += 1
                    _check_job_done(jb)
                db2.commit()
        finally:
            db2.close()
    finally:
        db.close()


async def bulk_worker() -> None:
    """
    Bucle principal del worker.
    - Cuando hay items pendientes: procesa uno y espera 60 s.
    - Cuando no hay nada: comprueba cada 5 s.
    """
    await asyncio.sleep(3)  # Pequeño delay al arranque
    print("[BulkWorker] Iniciado.")

    while True:
        try:
            db = SessionLocal()
            item = (
                db.query(BulkItem)
                .filter(BulkItem.status == "pending")
                .order_by(BulkItem.id)
                .first()
            )
            if item:
                item_id = item.id
                job_id  = item.job_id

                # Marcar job como running
                job = db.get(BulkJob, job_id)
                if job and job.status == "pending":
                    job.status = "running"
                    db.commit()

                db.close()
                print(f"[BulkWorker] Procesando item {item_id} (job {job_id})…")
                await process_item(item_id)
                print(f"[BulkWorker] Item {item_id} finalizado. Esperando 60 s…")
                await asyncio.sleep(60)
            else:
                db.close()
                await asyncio.sleep(5)

        except asyncio.CancelledError:
            print("[BulkWorker] Detenido.")
            break
        except Exception as exc:
            print(f"[BulkWorker] Error inesperado: {exc}")
            try:
                db.close()
            except Exception:
                pass
            await asyncio.sleep(10)
