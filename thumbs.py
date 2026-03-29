"""
Generación de miniaturas en el backend usando ffmpeg.

Flujo
-----
1. ffmpeg descarga directamente desde cdn.videy.co (busca el keyframe más cercano
   al segundo 1.5 sin decodificar el video completo gracias a -ss antes de -i).
2. Guarda la miniatura como JPEG en static/thumbs/{slug}.jpg.
3. El frontend la sirve como imagen estática → carga instantánea.

Requisito
---------
ffmpeg debe estar instalado y disponible en el PATH del sistema.
Windows: https://www.gyan.dev/ffmpeg/builds/  →  ffmpeg-release-essentials.zip
         Extrae y agrega la carpeta bin/ al PATH.
"""

import asyncio
import logging
from pathlib import Path

logger = logging.getLogger("thumbs")

THUMBS_DIR = Path("static") / "thumbs"
THUMBS_DIR.mkdir(parents=True, exist_ok=True)

_ffmpeg_ok: bool | None = None  # resultado cacheado del check inicial


async def ffmpeg_available() -> bool:
    """Comprueba si ffmpeg está instalado (solo una vez)."""
    global _ffmpeg_ok
    if _ffmpeg_ok is not None:
        return _ffmpeg_ok
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-version",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.wait()
        _ffmpeg_ok = proc.returncode == 0
    except FileNotFoundError:
        _ffmpeg_ok = False
        logger.warning(
            "ffmpeg no encontrado. Instala ffmpeg y agrégalo al PATH para activar miniaturas."
        )
    except NotImplementedError:
        # Windows SelectorEventLoop no soporta subprocesos.
        # El servidor se inició sin ProactorEventLoop; las miniaturas quedan desactivadas.
        _ffmpeg_ok = False
        logger.warning(
            "El event loop actual no soporta subprocesos (Windows SelectorEventLoop). "
            "Las miniaturas con ffmpeg están desactivadas. "
            "Para activarlas inicia uvicorn con: uvicorn main:app --loop asyncio --port 8304"
        )
    return _ffmpeg_ok


async def generate_thumb(slug: str, video_url: str) -> bool:
    """
    Genera miniatura JPEG para un video.

    Parámetros
    ----------
    slug      : ID del video en Videy (ej: 'OkbtMk2a1')
    video_url : URL completa del video en CDN (ej: 'https://cdn.videy.co/OkbtMk2a1.mp4')

    Retorna True si la miniatura se generó/ya existe, False si falló.
    """
    thumb_path = THUMBS_DIR / f"{slug}.jpg"

    # Ya existe y no está vacía → nada que hacer
    if thumb_path.exists() and thumb_path.stat().st_size > 500:
        return True

    if not await ffmpeg_available():
        return False

    # -ss antes de -i = seek rápido (no decodifica hasta ese punto)
    # -vframes 1     = solo un frame
    # -vf            = escala hasta llenar 480x480 y recorta al centro → cuadrado 1:1
    # -q:v 4         = calidad JPEG (2=mejor, 31=peor; 4 es buen balance tamaño/calidad)
    cmd = [
        "ffmpeg", "-y",
        "-ss", "1.5",
        "-i", video_url,
        "-vframes", "1",
        "-vf", "scale=480:480:force_original_aspect_ratio=increase,crop=480:480",
        "-q:v", "4",
        str(thumb_path),
    ]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=60)
        ok = proc.returncode == 0 and thumb_path.exists() and thumb_path.stat().st_size > 500
        if ok:
            logger.info("Miniatura generada: %s", slug)
        else:
            thumb_path.unlink(missing_ok=True)  # borrar archivo vacío/corrupto
        return ok
    except asyncio.TimeoutError:
        logger.warning("Timeout generando miniatura: %s", slug)
        thumb_path.unlink(missing_ok=True)
        return False
    except (NotImplementedError, OSError) as exc:
        logger.warning("Subproceso no disponible para miniatura %s: %s", slug, exc)
        thumb_path.unlink(missing_ok=True)
        return False
    except Exception as exc:
        logger.warning("Error generando miniatura %s: %s", slug, exc)
        thumb_path.unlink(missing_ok=True)
        return False


async def generate_thumb_bg(slug: str, video_url: str) -> None:
    """Fire-and-forget: genera la miniatura sin bloquear el caller."""
    await generate_thumb(slug, video_url)


async def generate_missing_thumbs(slugs_and_urls: list[tuple[str, str]], force: bool = False) -> int:
    """
    Genera miniaturas para todos los videos que no tengan una.
    Se ejecuta al arrancar la app y después de cada sync masivo.
    Retorna la cantidad de miniaturas generadas.

    force=True regenera incluso las que ya existen (útil al cambiar el tamaño del thumb).
    """
    if not await ffmpeg_available():
        return 0

    pending = [
        (slug, url)
        for slug, url in slugs_and_urls
        if force or not (THUMBS_DIR / f"{slug}.jpg").exists()
    ]

    if not pending:
        return 0

    logger.info("Generando %d miniaturas pendientes...", len(pending))
    count = 0
    for slug, url in pending:
        if await generate_thumb(slug, url):
            count += 1
        # Pequeña pausa entre requests al CDN para no saturarlo
        await asyncio.sleep(0.5)

    logger.info("Miniaturas generadas: %d/%d", count, len(pending))
    return count


def thumb_url(slug: str) -> str | None:
    """Retorna la URL de la miniatura si existe, None si no."""
    path = THUMBS_DIR / f"{slug}.jpg"
    return f"/static/thumbs/{slug}.jpg" if path.exists() else None
