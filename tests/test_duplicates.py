"""AC4 surface: fragments and shadowed groups as the duplicate endpoint reports them."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Membership
from tests.conftest import (
    ORG_ID,
    OTHER_ORG_ID,
    headers,
    make_company,
    make_contract,
    make_membership,
    monthly_ranges,
)


def url(company_id: uuid.UUID) -> str:
    return f"/api/crm/companies/{company_id}/memberships/duplicates"


def test_contiguous_monthly_records_form_one_fragment(client: TestClient, session: Session) -> None:
    company = make_company(session)
    spans = monthly_ranges(date(2025, 1, 1), 3)
    rows = [make_membership(session, company, start=start, end=end) for start, end in spans]

    response = client.get(url(company.id), headers=headers())

    assert response.status_code == 200
    body = response.json()
    assert body["fragments"] == [
        {
            "tier": "gold",
            "membership_ids": [str(row.id) for row in rows],
            "start_date": "2025-01-01",
            "end_date": "2025-03-31",
            "count": 3,
        }
    ]
    assert body["shadowed"] == []


def test_a_one_day_gap_breaks_the_fragment(client: TestClient, session: Session) -> None:
    company = make_company(session)
    make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    # 2025-02-02 instead of 2025-02-01: one missing day.
    make_membership(session, company, start=date(2025, 2, 2), end=date(2025, 2, 28))

    response = client.get(url(company.id), headers=headers())

    assert response.status_code == 200
    assert response.json()["fragments"] == []


def test_different_contracts_are_not_a_fragment(client: TestClient, session: Session) -> None:
    company = make_company(session)
    first_contract = make_contract(session, company, "HT-2025-001")
    second_contract = make_contract(session, company, "HT-2025-002")
    make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31), contract=first_contract)
    make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28), contract=second_contract)

    response = client.get(url(company.id), headers=headers())

    assert response.status_code == 200
    assert response.json()["fragments"] == []


def test_one_empty_contract_still_joins(client: TestClient, session: Session) -> None:
    company = make_company(session)
    contract = make_contract(session, company, "HT-2025-001")
    first = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31), contract=contract)
    second = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))

    response = client.get(url(company.id), headers=headers())

    assert response.status_code == 200
    fragments = response.json()["fragments"]
    assert len(fragments) == 1
    assert fragments[0]["membership_ids"] == [str(first.id), str(second.id)]


def test_different_tiers_are_never_one_fragment(client: TestClient, session: Session) -> None:
    company = make_company(session)
    make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31), tier="gold")
    make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28), tier="platinum")

    response = client.get(url(company.id), headers=headers())

    assert response.status_code == 200
    assert response.json()["fragments"] == []


def test_terminated_memberships_are_not_fragments(client: TestClient, session: Session) -> None:
    company = make_company(session)
    # Terminated residue is what the shadowed group reports, never a fragment to merge.
    make_membership(session, company, start=date(2024, 1, 1), end=date(2024, 1, 31), status="terminated")
    make_membership(session, company, start=date(2024, 2, 1), end=date(2024, 2, 29), status="terminated")

    response = client.get(url(company.id), headers=headers())

    assert response.status_code == 200
    assert response.json()["fragments"] == []


def test_an_expired_fragment_is_still_worth_merging(client: TestClient, session: Session) -> None:
    company = make_company(session)
    # A past year split into months: expired, but a fragment all the same.
    make_membership(session, company, start=date(2024, 1, 1), end=date(2024, 1, 31), status="expired")
    make_membership(session, company, start=date(2024, 2, 1), end=date(2024, 2, 29), status="expired")

    response = client.get(url(company.id), headers=headers())

    assert response.status_code == 200
    assert len(response.json()["fragments"]) == 1


def test_shadowed_reports_a_terminated_record_covered_by_an_effective_one(
    client: TestClient, session: Session
) -> None:
    """AC4: shadowed 分组能识别出被有效会籍完全覆盖的 terminated 记录（测试断言）."""
    company = make_company(session)
    live = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 12, 31))
    # The exclusion constraint ignores terminated rows, so the duplicate import
    # can exist at all; the endpoint must point at the row that covers it.
    ghost = make_membership(
        session, company, start=date(2025, 3, 1), end=date(2025, 5, 31), status="terminated"
    )

    response = client.get(url(company.id), headers=headers())

    assert response.status_code == 200
    assert response.json()["shadowed"] == [
        {
            "id": str(ghost.id),
            "covered_by_id": str(live.id),
            "tier": "gold",
            "start_date": "2025-03-01",
            "end_date": "2025-05-31",
        }
    ]


def test_shadowed_ignores_a_partial_overlap(client: TestClient, session: Session) -> None:
    company = make_company(session)
    make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 6, 30))
    make_membership(
        session, company, start=date(2025, 6, 1), end=date(2025, 12, 31), status="terminated"
    )

    response = client.get(url(company.id), headers=headers())

    assert response.status_code == 200
    assert response.json()["shadowed"] == []


def test_duplicates_are_tenant_scoped(client: TestClient, session: Session) -> None:
    company = make_company(session, org_id=OTHER_ORG_ID)

    response = client.get(url(company.id), headers=headers(org_id=ORG_ID))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_COMPANY_NOT_FOUND"


def test_duplicates_ignore_soft_deleted_records(client: TestClient, session: Session) -> None:
    company = make_company(session)
    first = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    second = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))
    second.deleted_at = second.updated_at
    session.commit()

    response = client.get(url(company.id), headers=headers())

    assert response.status_code == 200
    assert response.json()["fragments"] == []
    assert session.get(Membership, first.id) is not None


def test_no_rows_at_all_is_an_empty_answer(client: TestClient, session: Session) -> None:
    company = make_company(session)

    response = client.get(url(company.id), headers=headers())

    assert response.status_code == 200
    assert response.json() == {
        "company_id": str(company.id),
        "as_of": "2025-06-15",
        "fragments": [],
        "shadowed": [],
    }
