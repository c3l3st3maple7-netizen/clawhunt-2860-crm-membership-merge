"""Tables for S2-CRM-035: company, contract and membership.

The membership table carries the exclusion constraint the merge has to respect:
two effective memberships of one company and tier may never cover the same day.
That is why the merge soft-deletes the absorbed rows *before* widening the
master's date range — otherwise the widening itself would trip the constraint.
"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base, TenantMixin

MEMBERSHIP_STATUSES: tuple[str, ...] = ("pending", "active", "expired", "terminated")
# ""有效会籍"" is every record that is not terminated and not deleted: a fragment
# imported for a past period is still a valid record worth merging, so the end
# date never disqualifies it. Terminated rows are the residue a merge must refuse.
EFFECTIVE_STATUSES: tuple[str, ...] = ("pending", "active", "expired")


class Company(TenantMixin, Base):
    __tablename__ = "crm_company"

    name: Mapped[str] = mapped_column(String(255), nullable=False)

    __table_args__ = (Index("ix_crm_company_org_name", "org_id", "name"),)


class Contract(TenantMixin, Base):
    __tablename__ = "crm_contract"

    company_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_company.id"), nullable=False
    )
    contract_no: Mapped[str] = mapped_column(String(64), nullable=False)
    amount_fen: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    __table_args__ = (
        Index(
            "uq_crm_contract_org_no",
            "org_id",
            "contract_no",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )


class Membership(TenantMixin, Base):
    __tablename__ = "crm_membership"

    company_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_company.id"), nullable=False
    )
    tier: Mapped[str] = mapped_column(String(32), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    contract_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_contract.id"), nullable=True
    )
    seat_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    annual_fee_fen: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    renewal_of_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_membership.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_membership.id"), nullable=True
    )

    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="ck_crm_membership_period"),
        CheckConstraint(
            "status IN ('pending', 'active', 'expired', 'terminated')",
            name="ck_crm_membership_status",
        ),
        # Declared here so a bare metadata.create_all() builds the same schema as
        # the migration; Alembic does not diff exclusion constraints, so the
        # migration adds the identical statement explicitly.
        ExcludeConstraint(
            ("company_id", "="),
            ("tier", "="),
            (text("daterange(start_date, end_date, '[]')"), "&&"),
            using="gist",
            where=text("deleted_at IS NULL AND status <> 'terminated'"),
            name="excl_crm_membership_effective_period",
        ),
        Index("ix_crm_membership_org_company", "org_id", "company_id"),
        Index("ix_crm_membership_org_company_tier", "org_id", "company_id", "tier"),
        Index("ix_crm_membership_org_renewal", "org_id", "renewal_of_id"),
    )
