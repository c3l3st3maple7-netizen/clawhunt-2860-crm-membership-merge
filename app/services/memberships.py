"""Fragment / shadowed detection and contiguous membership merge (S2-CRM-035)."""

from __future__ import annotations

import uuid
from itertools import groupby
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.changelog import record_change
from app.clock import business_date, derives_status, next_day
from app.core import DomainError, utcnow
from app.iam import Principal, require
from app.models import EFFECTIVE_STATUSES, Company, Contract, Membership
from app.schemas import (
    DuplicatesOut,
    FragmentOut,
    MembershipOut,
    MergeOut,
    RepointedOut,
    ShadowedOut,
)

MAX_MERGE_DUPLICATES = 12
MERGE_PERMISSION = "crm.membership.merge"


def _require_company(session: Session, org_id: uuid.UUID, company_id: uuid.UUID) -> Company:
    company = session.get(Company, company_id)
    if company is None or company.org_id != org_id or company.deleted_at is not None:
        raise DomainError(
            404,
            "CRM_COMPANY_NOT_FOUND",
            "company does not exist in this organisation",
            {"company_id": str(company_id)},
        )
    return company


def _rows_of_company(session: Session, org_id: uuid.UUID, company_id: uuid.UUID) -> list[Membership]:
    return list(
        session.execute(
            select(Membership)
            .where(
                Membership.org_id == org_id,
                Membership.company_id == company_id,
                Membership.deleted_at.is_(None),
            )
            .order_by(Membership.start_date, Membership.id)
        ).scalars()
    )


def _effective(row: Membership) -> bool:
    """Not terminated and not deleted (deleted rows never reach this function)."""
    return row.status in EFFECTIVE_STATUSES


def _contracts_compatible(chain: list[Membership], row: Membership) -> bool:
    """Same contract, or at least one side empty: the ticket's fragment rule.

    The comparison is made against *every* contract already in the chain, not
    only the previous row: an empty-contract row may sit between two different
    contracts, and merging that chain would then be refused with 409. A fragment
    the endpoint offers must always be a merge the merge endpoint accepts.
    """
    if row.contract_id is None:
        return True
    return all(
        member.contract_id is None or member.contract_id == row.contract_id for member in chain
    )


def _chains(rows: list[Membership]) -> list[list[Membership]]:
    chains: list[list[Membership]] = []
    ordered = sorted(rows, key=lambda row: (row.tier, row.start_date))
    for _tier, tier_rows in groupby(ordered, key=lambda row: row.tier):
        current: list[Membership] = []
        for row in tier_rows:
            if (
                current
                and next_day(current[-1].end_date) == row.start_date
                and _contracts_compatible(current, row)
            ):
                current.append(row)
                continue
            if len(current) >= 2:
                chains.append(current)
            current = [row]
        if len(current) >= 2:
            chains.append(current)
    return chains


def detect_duplicates(session: Session, principal: Principal, company_id: uuid.UUID) -> DuplicatesOut:
    _require_company(session, principal.org_id, company_id)
    as_of = business_date()
    rows = _rows_of_company(session, principal.org_id, company_id)
    effective = [row for row in rows if _effective(row)]
    terminated = [row for row in rows if row.status == "terminated"]

    fragments = [
        FragmentOut(
            tier=chain[0].tier,
            membership_ids=[row.id for row in chain],
            start_date=min(row.start_date for row in chain),
            end_date=max(row.end_date for row in chain),
            count=len(chain),
        )
        for chain in _chains(effective)
    ]
    shadowed = []
    for ghost in terminated:
        # Same tier on purpose: a terminated gold membership covered by an
        # active platinum one is a tier upgrade, not a duplicate import, and
        # offering it for deletion would erase the real history.
        cover = next(
            (
                row
                for row in effective
                if row.tier == ghost.tier
                and row.start_date <= ghost.start_date
                and row.end_date >= ghost.end_date
            ),
            None,
        )
        if cover is not None:
            shadowed.append(
                ShadowedOut(
                    id=ghost.id,
                    covered_by_id=cover.id,
                    tier=ghost.tier,
                    start_date=ghost.start_date,
                    end_date=ghost.end_date,
                )
            )
    return DuplicatesOut(company_id=company_id, as_of=as_of, fragments=fragments, shadowed=shadowed)


def _union_is_continuous(rows: list[Membership]) -> bool:
    """The union of the date ranges must be one unbroken span (overlap is fine)."""
    spans = sorted((row.start_date, row.end_date) for row in rows)
    _start, end = spans[0]
    for start, span_end in spans[1:]:
        if start > next_day(end):
            return False
        end = max(end, span_end)
    return True


def _snapshot(row: Membership) -> dict[str, Any]:
    return {
        "tier": row.tier,
        "start_date": row.start_date.isoformat(),
        "end_date": row.end_date.isoformat(),
        "status": row.status,
        "contract_id": str(row.contract_id) if row.contract_id else None,
        "seat_count": row.seat_count,
        "annual_fee_fen": row.annual_fee_fen,
        "renewal_of_id": str(row.renewal_of_id) if row.renewal_of_id else None,
        "merged_into_id": str(row.merged_into_id) if row.merged_into_id else None,
        "deleted_at": row.deleted_at.isoformat() if row.deleted_at else None,
    }


def merge_memberships(session: Session, principal: Principal, payload: Any) -> MergeOut:
    require(principal, MERGE_PERMISSION)
    if not payload.confirm:
        raise DomainError(
            422,
            "CRM_MERGE_CONFIRM_REQUIRED",
            "merge needs confirm=true: the absorbed records are soft-deleted",
            {"field": "confirm"},
        )
    duplicate_ids: list[uuid.UUID] = list(payload.duplicate_ids)
    if not 1 <= len(duplicate_ids) <= MAX_MERGE_DUPLICATES:
        raise DomainError(
            422,
            "CRM_MERGE_DUPLICATE_COUNT_INVALID",
            f"duplicate_ids must hold 1-{MAX_MERGE_DUPLICATES} records",
            {"count": len(duplicate_ids)},
        )
    if len(set(duplicate_ids)) != len(duplicate_ids):
        raise DomainError(422, "CRM_MERGE_DUPLICATE_IDS_INVALID", "duplicate_ids repeats a record")
    if payload.master_id in duplicate_ids:
        raise DomainError(422, "CRM_MERGE_MASTER_IN_DUPLICATES", "master_id cannot also be a duplicate")

    wanted = [payload.master_id, *duplicate_ids]
    locked = list(
        session.execute(
            select(Membership)
            .where(
                Membership.org_id == principal.org_id,
                Membership.id.in_(wanted),
                Membership.deleted_at.is_(None),
            )
            # Ascending id: the same lock order for every caller, so two merges on
            # one company queue instead of deadlocking.
            .order_by(Membership.id)
            .with_for_update()
        ).scalars()
    )
    rows = {row.id: row for row in locked}
    missing = [str(item) for item in wanted if item not in rows]
    if missing:
        raise DomainError(
            404, "CRM_MEMBERSHIP_NOT_FOUND", "membership not found in this organisation", {"ids": missing}
        )
    master = rows[payload.master_id]
    duplicates = [rows[item] for item in duplicate_ids]
    records = [master, *duplicates]

    companies = {row.company_id for row in records}
    if len(companies) != 1:
        # The ticket puts "same company and same tier" in one precondition and
        # answers 422 for it; 409 is reserved for the contract and terminated rules.
        raise DomainError(
            422,
            "CRM_MERGE_NOT_SAME_COMPANY",
            "every membership of a merge must belong to the same company",
            {"company_ids": sorted(str(item) for item in companies)},
        )
    tiers = {row.tier for row in records}
    if len(tiers) != 1:
        raise DomainError(
            422,
            "CRM_MERGE_NOT_SAME_TIER",
            "every membership of a merge must sit on the same tier",
            {"tiers": sorted(tiers)},
        )
    terminated = [str(row.id) for row in records if row.status == "terminated"]
    if terminated:
        raise DomainError(
            409,
            "CRM_MERGE_TERMINATED",
            "a terminated membership cannot take part in a merge",
            {"terminated_ids": terminated},
        )
    contracts = {row.contract_id for row in records if row.contract_id is not None}
    if len(contracts) > 1:
        raise DomainError(
            409,
            "CRM_MERGE_CONTRACT_CONFLICT",
            "two memberships point at different contracts",
            {"contract_ids": sorted(str(item) for item in contracts)},
        )
    if not _union_is_continuous(records):
        raise DomainError(
            422,
            "CRM_MERGE_NOT_CONTIGUOUS",
            "the merged date ranges must join without a gap",
            {
                "ranges": [
                    {"id": str(row.id), "start_date": row.start_date.isoformat(), "end_date": row.end_date.isoformat()}
                    for row in sorted(records, key=lambda item: item.start_date)
                ]
            },
        )

    before = {row.id: _snapshot(row) for row in records}
    now = utcnow()
    new_start = min(row.start_date for row in records)
    new_end = max(row.end_date for row in records)
    operation_id = uuid.uuid4()

    try:
        # 1) Remove the absorbed rows first: while they are visible the exclusion
        #    constraint rejects a wider master range, which is how PostgreSQL blocks
        #    double-declared days.
        for row in duplicates:
            row.merged_into_id = master.id
            row.deleted_at = now
        session.flush()

        # 2) Widen the master, keeping its own seat count and fee.
        master.start_date = new_start
        master.end_date = new_end
        master.status = derives_status(new_start, new_end, business_date())
        session.flush()

        # 3) A renewal that pointed at an absorbed row now continues from the master.
        #    The master itself is excluded: a master whose own renewal_of_id pointed
        #    at a duplicate would otherwise be rewritten to point at itself.
        renewals = session.execute(
            update(Membership)
            .where(
                Membership.org_id == principal.org_id,
                Membership.renewal_of_id.in_(duplicate_ids),
                Membership.deleted_at.is_(None),
                Membership.id != master.id,
            )
            .values(renewal_of_id=master.id)
        ).rowcount  # type: ignore[attr-defined]

        after = {row.id: _snapshot(row) for row in records}
        for row in records:
            record_change(
                session,
                "crm_membership",
                row.id,
                "merge",
                before[row.id],
                after[row.id],
                principal.user_id,
                reason=f"merged into {master.id}",
                operation_id=operation_id,
            )
        session.commit()
    except IntegrityError as exc:
        # A concurrent writer can still take one of the merged days; the database
        # is the last word, and the caller gets a conflict instead of a 500.
        session.rollback()
        raise DomainError(
            409,
            "CRM_MERGE_PERIOD_CONFLICT",
            "the merged span collides with another effective membership",
            {
                "company_id": str(master.company_id),
                "tier": master.tier,
                "start_date": new_start.isoformat(),
                "end_date": new_end.isoformat(),
            },
        ) from exc

    return MergeOut(
        master=MembershipOut.model_validate(master),
        merged_ids=duplicate_ids,
        status=master.status,
        operation_id=operation_id,
        repointed=RepointedOut(renewals=int(renewals or 0)),
    )


def find_contract(session: Session, org_id: uuid.UUID, contract_id: uuid.UUID | None) -> Contract | None:
    if contract_id is None:
        return None
    return session.execute(
        select(Contract).where(
            Contract.id == contract_id, Contract.org_id == org_id, or_(Contract.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
