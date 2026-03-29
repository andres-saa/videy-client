"""
Thin async client for the Videy API.

Authentication flow
-------------------
1. POST /api/account/signup?email=&password=  → { token_key, token_secret }
2. POST /api/account/login?email=&password=   → { token_key, token_secret }
3. All authenticated requests carry:
       x-api-key:    token_key
       x-api-secret: token_secret

Upload flow
-----------
POST https://videy.co/api/upload?visitorId=<uuid>
    multipart/form-data  { file: <binary> }
    → { id: "<slug>", ... }   (video URL: https://cdn.videy.co/<slug>.mp4)
"""

import uuid
import httpx

VIDEY_API_BASE = "https://api.videy.co"
VIDEY_UPLOAD_BASE = "https://videy.co"
CDN_BASE = "https://cdn.videy.co"


def video_url(slug: str) -> str:
    return f"{CDN_BASE}/{slug}.mp4"


def _auth_headers(token_key: str, token_secret: str) -> dict[str, str]:
    return {
        "x-api-key": token_key,
        "x-api-secret": token_secret,
    }


async def signup(email: str, password: str) -> dict:
    """
    Crea una cuenta nueva en Videy.
    Retorna { token_key, token_secret, status }.
    """
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{VIDEY_API_BASE}/api/account/signup",
            params={"email": email, "password": password},
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("status"):
            raise ValueError(f"Signup fallido: {data}")
        return data


async def login(email: str, password: str) -> dict:
    """
    Inicia sesión en una cuenta existente.
    Retorna { token_key, token_secret, status }.
    """
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{VIDEY_API_BASE}/api/account/login",
            params={"email": email, "password": password},
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("status"):
            raise ValueError("Credenciales incorrectas.")
        return data


async def get_account(token_key: str, token_secret: str) -> dict:
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            f"{VIDEY_API_BASE}/api/account/get",
            headers=_auth_headers(token_key, token_secret),
        )
        resp.raise_for_status()
        return resp.json()


async def get_uploads(token_key: str, token_secret: str) -> list[dict]:
    """Retorna lista de { id, created }."""
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            f"{VIDEY_API_BASE}/api/account/uploads",
            headers=_auth_headers(token_key, token_secret),
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("videos", [])


async def upload_video(
    file_bytes: bytes,
    filename: str,
    token_key: str,
    token_secret: str,
) -> dict:
    """
    Sube un video y retorna la respuesta de Videy (contiene 'id').
    """
    visitor_id = str(uuid.uuid4())
    async with httpx.AsyncClient(timeout=120) as client:
        resp = await client.post(
            f"{VIDEY_UPLOAD_BASE}/api/upload",
            params={"visitorId": visitor_id},
            headers=_auth_headers(token_key, token_secret),
            files={"file": (filename, file_bytes, "video/mp4")},
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("id"):
            raise ValueError(f"Upload fallido: {data}")
        return data
