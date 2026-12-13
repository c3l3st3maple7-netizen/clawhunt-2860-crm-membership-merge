"""The Alembic migration must go up, down and back up on a real PostgreSQL 16."""

from __future__ import annotations

import os
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _parts() -> dict[str, str]:
    dsn = os.environ["DATABASE_URL"].replace("postgresql+psycopg", "postgresql")
    parsed = urlsplit(dsn)
    return {
        "host": parsed.hostname or "127.0.0.1",
        "port": str(parsed.port or 5432),
        "user": unquote(parsed.username or "postgres"),
        "password": unquote(parsed.password or ""),
        "database": (parsed.path or "/postgres").lstrip("/"),
    }


def connect(parts: dict[str, str], database: str):  # noqa: ANN201 - psycopg connection
    import psycopg

    return psycopg.connect(
        host=parts["host"],
        port=parts["port"],
        user=parts["user"],
        password=parts["password"] or None,
        dbname=database,
    )


@pytest.fixture()
def scratch_database() -> Iterator[str]:
    parts = _parts()
    name = f"qa_2860_mig_{uuid.uuid4().hex[:8]}"
    try:
        with connect(parts, "postgres") as conn:
            conn.autocommit = True
            conn.execute(f'CREATE DATABASE "{name}"')
    except Exception as exc:  # pragma: no cover - depends on role privileges
        pytest.skip(f"cannot create a scratch database: {exc}")
    url = (
        f"postgresql+psycopg://{parts['user']}:{parts['password']}@"
        f"{parts['host']}:{parts['port']}/{name}"
    )
    yield url
    with connect(parts, "postgres") as conn:
        conn.autocommit = True
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def run_alembic(url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "DATABASE_URL": url}
    return subprocess.run(
        ["python3", "-m", "alembic", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def test_migration_round_trip(scratch_database: str) -> None:
    up = run_alembic(scratch_database, "upgrade", "head")
    assert up.returncode == 0, up.stderr

    check = run_alembic(scratch_database, "check")
    assert check.returncode == 0, check.stderr
    assert "No new upgrade operations detected" in (check.stdout + check.stderr)

    down = run_alembic(scratch_database, "downgrade", "base")
    assert down.returncode == 0, down.stderr

    again = run_alembic(scratch_database, "upgrade", "head")
    assert again.returncode == 0, again.stderr

    parts = _parts()
    name = scratch_database.rsplit("/", 1)[-1]
    with connect(parts, name) as conn:
        tables = conn.execute(
            "select count(*) from information_schema.tables where table_schema = 'public'"
        ).fetchone()
        exclusion = conn.execute(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conname = 'excl_crm_membership_effective_period'"
        ).fetchone()
    assert tables is not None and tables[0] == 4  # 3 business tables + alembic_version
    assert exclusion is not None and "daterange" in exclusion[0] and "&&" in exclusion[0]
