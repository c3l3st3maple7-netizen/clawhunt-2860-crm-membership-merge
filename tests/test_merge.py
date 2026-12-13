"""AC1/AC2/AC3 surface: the merge itself, its refusals and the exclusion constraint."""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.changelog import RECORDER
from app.models import Membership
from tests.conftest import (
    OTHER_ORG_ID,
    fetch,
    headers,
    make_company,
    make_contract,
    make_membership,
    monthly_ranges,
)

MERGE = "/api/crm/memberships/merge"
MERGE_PERM = ("crm.membership.merge",)


def body(master: Membership, duplicates: list[Membership], **overrides):  # noqa: ANN202
    payload = {
        "master_id": str(master.id),
        "duplicate_ids": [str(row.id) for row in duplicates],
        "confirm": True,
    }
    payload.update(overrides)
    return payload


def twelve_of_a_year(session: Session, company) -> list[Membership]:  # noqa: ANN001
    spans = monthly_ranges(date(2025, 1, 1), 12)
    return [make_membership(session, company, start=start, end=end) for start, end in spans]


def test_twelve_monthly_rows_merge_into_one(client: TestClient, session: Session) -> None:
    """AC1: 12 条首尾相接的月度会籍合并为 1 条，起止日期为首条 start_date 与末条 end_date，status 重新派生正确."""
    company = make_company(session)
    rows = twelve_of_a_year(session, company)
    master, duplicates = rows[0], rows[1:]

    response = client.post(MERGE, json=body(master, duplicates), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["merged_ids"] == [str(row.id) for row in duplicates]
    stored = fetch(session, master.id)
    assert stored.start_date == date(2025, 1, 1)
    assert stored.end_date == date(2025, 12, 31)
    # 2025-06-15 falls inside the merged span, so the derived status is active.
    assert stored.status == "active"
    assert result["status"] == "active"
    assert session.query(Membership).filter(Membership.deleted_at.is_(None)).count() == 1


def test_a_one_day_gap_is_refused_with_CRM_MERGE_NOT_CONTIGUOUS(
    client: TestClient, session: Session
) -> None:
    """AC2: 中间断开 1 天的两条会籍合并返回 422 CRM_MERGE_NOT_CONTIGUOUS（测试断言）."""
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, company, start=date(2025, 2, 2), end=date(2025, 2, 28))

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "CRM_MERGE_NOT_CONTIGUOUS"
    assert len(error["details"]["ranges"]) == 2
    assert fetch(session, duplicate.id).deleted_at is None


def test_a_renewal_pointing_at_an_absorbed_row_now_points_at_the_master(
    client: TestClient, session: Session
) -> None:
    """AC3: 原 renewal_of_id 指向被合并记录的续约会籍，合并后指向主记录（测试断言）."""
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))
    renewal = make_membership(
        session, company, start=date(2025, 3, 1), end=date(2025, 12, 31), renewal_of=duplicate
    )

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 200
    assert response.json()["repointed"] == {"renewals": 1}
    assert fetch(session, renewal.id).renewal_of_id == master.id


def test_the_master_keeps_its_seat_count_and_fee(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(
        session, company, start=date(2025, 1, 1), end=date(2025, 1, 31), seat_count=8, annual_fee_fen=800_000
    )
    duplicate = make_membership(
        session, company, start=date(2025, 2, 1), end=date(2025, 2, 28), seat_count=30, annual_fee_fen=9_000_000
    )

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 200
    stored = fetch(session, master.id)
    assert stored.seat_count == 8
    assert stored.annual_fee_fen == 800_000


def test_overlaps_cannot_exist_on_the_effective_set(client: TestClient, session: Session) -> None:
    """Real overlap never reaches the merge: the exclusion constraint stops it at insert."""
    company = make_company(session)
    make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 3, 31))
    overlapping = Membership(
        org_id=company.org_id,
        company_id=company.id,
        tier="gold",
        start_date=date(2025, 3, 1),
        end_date=date(2025, 5, 31),
        seat_count=1,
        annual_fee_fen=0,
        status="active",
    )
    session.add(overlapping)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_same_tier_is_required(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31), tier="gold")
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28), tier="platinum")

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_MERGE_NOT_SAME_TIER"


def test_same_company_is_required(client: TestClient, session: Session) -> None:
    """The ticket groups "same company, same tier" under one 422 precondition."""
    first = make_company(session)
    second = make_company(session, name="虚构会员企业乙")
    master = make_membership(session, first, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, second, start=date(2025, 2, 1), end=date(2025, 2, 28))

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_MERGE_NOT_SAME_COMPANY"


def test_a_terminated_record_is_refused(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(
        session, company, start=date(2025, 2, 1), end=date(2025, 2, 28), status="terminated"
    )

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "CRM_MERGE_TERMINATED"
    assert error["details"]["terminated_ids"] == [str(duplicate.id)]


def test_two_different_contracts_are_refused(client: TestClient, session: Session) -> None:
    company = make_company(session)
    first = make_contract(session, company, "HT-2025-001")
    second = make_contract(session, company, "HT-2025-002")
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31), contract=first)
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28), contract=second)

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "CRM_MERGE_CONTRACT_CONFLICT"
    assert set(error["details"]["contract_ids"]) == {str(first.id), str(second.id)}


def test_merge_needs_confirm(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))

    response = client.post(
        MERGE, json=body(master, [duplicate], confirm=False), headers=headers(permissions=MERGE_PERM)
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_MERGE_CONFIRM_REQUIRED"


def test_merge_needs_its_permission(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers())

    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "crm.membership.merge"
    assert fetch(session, duplicate.id).deleted_at is None


def test_at_most_twelve_duplicates(client: TestClient, session: Session) -> None:
    company = make_company(session)
    spans = monthly_ranges(date(2024, 1, 1), 14)
    rows = [make_membership(session, company, start=start, end=end) for start, end in spans]
    master, duplicates = rows[0], rows[1:]

    response = client.post(MERGE, json=body(master, duplicates), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_MERGE_DUPLICATE_COUNT_INVALID"


def test_repeated_or_master_duplicate_ids_are_refused(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))

    repeated = client.post(
        MERGE,
        json=body(master, [duplicate], duplicate_ids=[str(duplicate.id), str(duplicate.id)]),
        headers=headers(permissions=MERGE_PERM),
    )
    with_master = client.post(
        MERGE,
        json=body(master, [duplicate], duplicate_ids=[str(duplicate.id), str(master.id)]),
        headers=headers(permissions=MERGE_PERM),
    )

    assert repeated.status_code == 422
    assert repeated.json()["error"]["code"] == "CRM_MERGE_DUPLICATE_IDS_INVALID"
    assert with_master.status_code == 422
    assert with_master.json()["error"]["code"] == "CRM_MERGE_MASTER_IN_DUPLICATES"


def test_duplicates_are_soft_deleted_with_merged_into_id(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))

    client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    absorbed = fetch(session, duplicate.id)
    assert absorbed.deleted_at is not None
    assert absorbed.merged_into_id == master.id


def test_the_merged_status_follows_the_reference_day(
    client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2026, 1, 1), end=date(2026, 1, 31), status="pending")
    duplicate = make_membership(session, company, start=date(2026, 2, 1), end=date(2026, 2, 28), status="pending")

    monkeypatch.setenv("CRM_AS_OF", "2027-01-01")
    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 200
    assert response.json()["status"] == "expired"
    assert fetch(session, master.id).status == "expired"


def test_one_change_row_per_record_sharing_the_operation_id(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicates = [
        make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28)),
        make_membership(session, company, start=date(2025, 3, 1), end=date(2025, 3, 31)),
    ]

    client.post(MERGE, json=body(master, duplicates), headers=headers(permissions=MERGE_PERM))

    calls = RECORDER.calls
    assert len(calls) == 3
    assert {call.action for call in calls} == {"merge"}
    assert len({call.operation_id for call in calls}) == 1
    assert calls[0].before["start_date"] == "2025-01-01"
    assert calls[0].after["end_date"] == "2025-03-31"


def test_merge_cannot_reach_another_organisation(client: TestClient, session: Session) -> None:
    foreign = make_company(session, org_id=OTHER_ORG_ID)
    mine = make_company(session)
    master = make_membership(session, mine, start=date(2025, 1, 1), end=date(2025, 1, 31))
    other = make_membership(session, foreign, start=date(2025, 2, 1), end=date(2025, 2, 28))

    response = client.post(MERGE, json=body(master, [other]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_MEMBERSHIP_NOT_FOUND"


def test_unknown_master_is_404(client: TestClient, session: Session) -> None:
    company = make_company(session)
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))

    response = client.post(
        MERGE,
        json={"master_id": str(uuid.uuid4()), "duplicate_ids": [str(duplicate.id)], "confirm": True},
        headers=headers(permissions=MERGE_PERM),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_MEMBERSHIP_NOT_FOUND"


def test_the_exclusion_constraint_blocks_a_double_declared_day(session: Session) -> None:
    """The database itself refuses two effective memberships covering the same day."""
    company = make_company(session)
    make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 6, 30))

    overlapping = Membership(
        org_id=company.org_id,
        company_id=company.id,
        tier="gold",
        start_date=date(2025, 6, 1),
        end_date=date(2025, 12, 31),
        seat_count=1,
        annual_fee_fen=0,
        status="active",
    )
    session.add(overlapping)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_the_exclusion_constraint_ignores_terminated_rows(session: Session) -> None:
    company = make_company(session)
    make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 12, 31))
    ghost = make_membership(
        session, company, start=date(2025, 3, 1), end=date(2025, 5, 31), status="terminated"
    )

    session.expire_all()
    assert session.get(Membership, ghost.id) is not None


def test_the_merged_company_still_shows_no_fragment(client: TestClient, session: Session) -> None:
    company = make_company(session)
    rows = twelve_of_a_year(session, company)
    master, duplicates = rows[0], rows[1:]

    client.post(MERGE, json=body(master, duplicates), headers=headers(permissions=MERGE_PERM))

    response = client.get(
        f"/api/crm/companies/{company.id}/memberships/duplicates", headers=headers()
    )
    assert response.status_code == 200
    assert response.json()["fragments"] == []
