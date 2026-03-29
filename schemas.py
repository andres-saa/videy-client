from datetime import datetime
from pydantic import BaseModel, EmailStr


# ── Auth / Accounts ───────────────────────────────────────────────────────────

class SignupRequest(BaseModel):
    email: EmailStr
    password: str


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class AuthResponse(BaseModel):
    id: int
    email: str
    token_key: str
    token_secret: str
    is_active: bool
    message: str

    model_config = {"from_attributes": True}


class AccountOut(BaseModel):
    id: int
    email: str
    token_key: str
    token_secret: str
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class VideyAccountInfo(BaseModel):
    """Datos que devuelve Videy en GET /api/account/get."""
    email: str
    created: int
    status: bool


# ── Videos ────────────────────────────────────────────────────────────────────

class VideoOut(BaseModel):
    slug: str
    name: str
    url: str
    thumb_url: str | None = None   # /static/thumbs/{slug}.jpg si ya fue generada
    created_at: datetime
    videy_created_ms: int | None
    synced_from_videy: bool
    account_id: int | None
    account_email: str | None = None

    model_config = {"from_attributes": True}


class UploadResponse(BaseModel):
    slug: str
    name: str
    url: str
    account_email: str
    message: str


# ── Bulk Jobs ─────────────────────────────────────────────────────────────────

class BulkItemOut(BaseModel):
    id: int
    source_url: str
    name: str | None
    status: str
    slug: str | None
    videy_url: str | None
    local_path: str | None
    error: str | None
    processed_at: datetime | None

    model_config = {"from_attributes": True}


class BulkJobOut(BaseModel):
    id: int
    account_id: int | None
    account_email: str | None = None
    status: str
    total: int
    done: int
    failed: int
    created_at: datetime
    items: list[BulkItemOut] = []

    model_config = {"from_attributes": True}


class BulkJobSummary(BaseModel):
    id: int
    account_id: int | None
    account_email: str | None = None
    status: str
    total: int
    done: int
    failed: int
    created_at: datetime

    model_config = {"from_attributes": True}
