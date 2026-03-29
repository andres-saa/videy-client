from datetime import datetime, timezone
from sqlalchemy import Boolean, String, Integer, BigInteger, DateTime, Text, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship
from database import Base

# Status values for BulkJob:  pending | running | completed | cancelled
# Status values for BulkItem: pending | downloading | uploading | done | failed | cancelled


class Account(Base):
    """Cuenta de Videy guardada localmente."""
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    token_key: Mapped[str] = mapped_column(String(100), nullable=False)
    token_secret: Mapped[str] = mapped_column(String(100), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )

    videos: Mapped[list["Video"]] = relationship(
        "Video", back_populates="account", cascade="all, delete-orphan"
    )


class BulkJob(Base):
    """Cola de subida masiva: un job = un archivo TXT con N URLs."""
    __tablename__ = "bulk_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    total: Mapped[int] = mapped_column(Integer, default=0)
    done: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    account: Mapped["Account | None"] = relationship("Account")
    items: Mapped[list["BulkItem"]] = relationship(
        "BulkItem", back_populates="job", cascade="all, delete-orphan"
    )


class BulkItem(Base):
    """Un item dentro de una cola: una URL a descargar y subir a Videy."""
    __tablename__ = "bulk_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("bulk_jobs.id", ondelete="CASCADE"), nullable=False
    )
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    slug: Mapped[str | None] = mapped_column(String(50), nullable=True)
    videy_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    local_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    job: Mapped["BulkJob"] = relationship("BulkJob", back_populates="items")


class VideoCover(Base):
    """Imagen de portada de un video, identificada por slug combinado."""
    __tablename__ = "video_covers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    combined_slug: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    photo_id: Mapped[str] = mapped_column(String(3), nullable=False)
    video_slug: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    image_ext: Mapped[str] = mapped_column(String(10), nullable=False, default="jpg")
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class CuratedList(Base):
    """Lista de URLs importada desde TXT para curar antes de subida masiva."""
    __tablename__ = "curated_lists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    items: Mapped[list["CuratedItem"]] = relationship(
        "CuratedItem", back_populates="curated_list",
        cascade="all, delete-orphan",
        order_by="CuratedItem.position",
    )


class CuratedItem(Base):
    """URL individual dentro de una lista curada."""
    __tablename__ = "curated_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    list_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("curated_lists.id", ondelete="CASCADE"), nullable=False
    )
    url: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_kept: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    curated_list: Mapped["CuratedList"] = relationship("CuratedList", back_populates="items")


class Video(Base):
    """Video subido a Videy, referenciado a una cuenta local."""
    __tablename__ = "videos"

    slug: Mapped[str] = mapped_column(String(50), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )
    videy_created_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    synced_from_videy: Mapped[bool] = mapped_column(Boolean, default=False)

    account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=True
    )
    account: Mapped["Account | None"] = relationship("Account", back_populates="videos")
