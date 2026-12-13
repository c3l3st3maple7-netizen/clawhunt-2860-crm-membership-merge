"""Fixtures: a real PostgreSQL 16 schema, tenant seeds and membership builders."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

if not os.environ.get("DATABASE_URL"):
    raise RuntimeError(
        "DATABASE_URL must point at a PostgreSQL 16 database; run `sh scripts/test.sh` "
        "or export a DSN such as postgresql+psycopg://user:pass@127.0.0.1:5432/db"
    )
if not os.environ.get("CRM_AS_OF"):
    os.environ["CRM_AS_OF"] = "2025-06-15"

from app import core  # noqa: E402
from app.changelog import RECORDER  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Company, Contract, Membership  # noqa: E402

ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
OTHER_ORG_ID = uuid.UUID("99999999-9999-4999-8999-999999999999")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
AS_OF = date(2025, 6, 15)

TABLES = ("crm_membership", "crm_contract", "crm_company")


@pytest.fixture(autouse=True)
def _reset_recorder() -> None:
    RECORDER.reset()


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    engine = core.get_engine()
    # A bare create_all() would otherwise die on the EXCLUDE constraint: uuid has
    # no default GiST operator class without btree_gist. Production installs it in
    # the migration; the test schema must do the same so `pytest` alone works on
    # an empty database, not only after `alembic upgrade head`.
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS btree_gist"))
    core.Base.metadata.create_all(engine)
    yield engine


@pytest.fixture()
def truncate_all(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))


@pytest.fixture()
def session(engine: Engine, truncate_all: None) -> Iterator[Session]:
    session = core.get_session_factory()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture()
def client() -> Iterator[TestClient]:
    with TestClient(app, headers={"X-User-Id": "membership-a", "X-Org-Id": str(ORG_ID)}) as test_client:
        yield test_client


def headers(
    *, user: str = "membership-a", permissions: tuple[str, ...] = (), org_id: uuid.UUID = ORG_ID
) -> dict[str, str]:
    return {"X-User-Id": user, "X-Org-Id": str(org_id), "X-Permissions": ",".join(permissions)}


def make_company(session: Session, org_id: uuid.UUID = ORG_ID, name: str = "虚构会员企业甲") -> Company:
    company = Company(org_id=org_id, site_id=SITE_ID, name=name, created_by="seed")
    session.add(company)
    session.commit()
    return company


def make_contract(session: Session, company: Company, number: str = "HT-2025-001") -> Contract:
    contract = Contract(
        org_id=company.org_id,
        site_id=SITE_ID,
        created_by="seed",
        company_id=company.id,
        contract_no=number,
        amount_fen=1_200_000,
    )
    session.add(contract)
    session.commit()
    return contract


def monthly_ranges(start: date, months: int) -> list[tuple[date, date]]:
    """Twelve contiguous monthly spans, the way an import splits an annual deal."""
    spans = []
    cursor = start
    for _ in range(months):
        next_month = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
        spans.append((cursor, next_month - timedelta(days=1)))
        cursor = next_month
    return spans


def make_membership(
    session: Session,
    company: Company,
    *,
    start: date,
    end: date,
    tier: str = "gold",
    contract: Contract | None = None,
    seat_count: int = 10,
    annual_fee_fen: int = 1_200_000,
    status: str = "active",
    renewal_of: Membership | None = None,
) -> Membership:
    row = Membership(
        org_id=company.org_id,
        site_id=SITE_ID,
        created_by="seed",
        company_id=company.id,
        tier=tier,
        start_date=start,
        end_date=end,
        contract_id=contract.id if contract is not None else None,
        seat_count=seat_count,
        annual_fee_fen=annual_fee_fen,
        renewal_of_id=renewal_of.id if renewal_of is not None else None,
        status=status,
    )
    session.add(row)
    session.commit()
    return row


def fetch(session: Session, row_id: uuid.UUID) -> Membership:
    session.expire_all()
    return session.execute(select(Membership).where(Membership.id == row_id)).scalar_one()


NOW = datetime(2025, 6, 15, 3, 0, tzinfo=UTC)
