"""Runtime wiring shared by this ticket's service and tests.

Nothing secret is stored in the repository: the DSN, the tenant scope and every
limit are read from environment variables (see README "Configuration").
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, String, create_engine, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


def env_str(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value


def env_int(name: str, default: int) -> int:
    raw = env_str(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:  # pragma: no cover - misconfiguration, not a data path
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from exc


def utcnow() -> datetime:
    """Single clock for every timestamp this service writes (tests freeze it)."""
    return datetime.now(tz=UTC)


def database_url() -> str:
    """Return DATABASE_URL or fail loudly: the repository ships no credentials."""
    url = env_str("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Export a PostgreSQL 16 DSN "
            "(postgresql+psycopg://user:password@host:port/database)."
        )
    return url


class Base(DeclarativeBase):
    """Declarative base for every table in this ticket."""


class TenantMixin:
    """id / org_id / site_id / created_at / created_by / updated_at / deleted_at.

    Every business table carries these seven columns so that a row is always
    attributable to a tenant and a soft delete never loses the audit trail.
    """

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DomainError(Exception):
    """A refusal the API renders as ``{"error": {"code", "message", "details"}}``.

    Business rules never raise HTTPException inside services: the code and the
    HTTP status stay attached to the rule so the router cannot silently turn a
    conflict into a 500.
    """

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


_engine: Engine | None = None
_session_factory: sessionmaker | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(database_url(), pool_pre_ping=True, pool_size=5, max_overflow=5, future=True)
    return _engine


def get_session_factory() -> sessionmaker:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)
    return _session_factory


def reset_engine() -> None:
    """Drop the cached engine (tests point DATABASE_URL at a scratch database)."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None
