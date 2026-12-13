"""Third-party adversarial pass: the edges a happy-path suite never reaches.

Every case here was a real gap found while reading the ticket against the code:
a status code the ticket fixes at 422, a self-referential renewal pointer, a
fragment the endpoint offered but the merge endpoint would then refuse, a
cross-tier "shadowed" that is really a tier upgrade, the 1..12 boundary, and a
refused merge that must leave the database untouched.
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.changelog import RECORDER
from app.main import app
from app.models import Membership
from tests.conftest import (
    fetch,
    headers,
    make_company,
    make_contract,
    make_membership,
    monthly_ranges,
)

MERGE = "/api/crm/memberships/merge"
DUPLICATES = "/api/crm/companies/{company_id}/memberships/duplicates"
MERGE_PERM = ("crm.membership.merge",)


def body(master: Membership, duplicates: list[Membership], **overrides):  # noqa: ANN202
    payload = {
        "master_id": str(master.id),
        "duplicate_ids": [str(row.id) for row in duplicates],
        "confirm": True,
    }
    payload.update(overrides)
    return payload


# --- 1. the ticket's status codes ------------------------------------------------


def test_two_companies_is_422_because_the_ticket_says_so(client: TestClient, session: Session) -> None:
    """前置校验: 全部记录属于同一企业、同一 tier，否则 422 — both halves are 422."""
    first = make_company(session)
    second = make_company(session, name="虚构会员企业乙")
    master = make_membership(session, first, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, second, start=date(2025, 2, 1), end=date(2025, 2, 28))

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_MERGE_NOT_SAME_COMPANY"


# --- 2. the 1..12 boundary -------------------------------------------------------


def test_twelve_duplicates_is_allowed_and_thirteen_is_not(client: TestClient, session: Session) -> None:
    company = make_company(session)
    spans = monthly_ranges(date(2025, 1, 1), 14)
    rows = [make_membership(session, company, start=start, end=end) for start, end in spans]

    thirteen = client.post(
        MERGE, json=body(rows[0], rows[1:]), headers=headers(permissions=MERGE_PERM)
    )
    assert thirteen.status_code == 422
    assert thirteen.json()["error"]["code"] == "CRM_MERGE_DUPLICATE_COUNT_INVALID"
    assert fetch(session, rows[0].id).end_date == spans[0][1]

    twelve = client.post(
        MERGE, json=body(rows[0], rows[1:13]), headers=headers(permissions=MERGE_PERM)
    )
    assert twelve.status_code == 200, twelve.text
    assert len(twelve.json()["merged_ids"]) == 12
    stored = fetch(session, rows[0].id)
    assert stored.start_date == date(2025, 1, 1)
    assert stored.end_date == spans[12][1]
    # The widest legal merge must not trip the exclusion constraint; the month
    # beyond the ceiling stays where it is.
    assert session.query(Membership).filter(Membership.deleted_at.is_(None)).count() == 2


def test_zero_duplicates_is_refused(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))

    response = client.post(MERGE, json=body(master, []), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_MERGE_DUPLICATE_COUNT_INVALID"


# --- 3. the master is not necessarily the first row -------------------------------


def test_the_master_can_sit_in_the_middle_of_the_span(client: TestClient, session: Session) -> None:
    company = make_company(session)
    january = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    master = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))
    march = make_membership(session, company, start=date(2025, 3, 1), end=date(2025, 3, 31))

    response = client.post(
        MERGE, json=body(master, [january, march]), headers=headers(permissions=MERGE_PERM)
    )

    assert response.status_code == 200, response.text
    stored = fetch(session, master.id)
    assert (stored.start_date, stored.end_date) == (date(2025, 1, 1), date(2025, 3, 31))


# --- 4. renewal pointers ----------------------------------------------------------


def test_a_master_that_renews_an_absorbed_row_never_points_at_itself(
    client: TestClient, session: Session
) -> None:
    """The repoint UPDATE must exclude the master, or it would write a self-loop."""
    company = make_company(session)
    duplicate = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    master = make_membership(
        session, company, start=date(2025, 2, 1), end=date(2025, 2, 28), renewal_of=duplicate
    )

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 200, response.text
    stored = fetch(session, master.id)
    assert stored.renewal_of_id != master.id
    assert stored.renewal_of_id == duplicate.id
    assert response.json()["repointed"] == {"renewals": 0}


def test_a_renewal_that_was_already_soft_deleted_is_not_repointed(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))
    gone = make_membership(
        session, company, start=date(2025, 3, 1), end=date(2025, 3, 31), renewal_of=duplicate
    )
    gone.deleted_at = gone.updated_at
    session.commit()

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 200
    assert response.json()["repointed"] == {"renewals": 0}
    assert fetch(session, gone.id).renewal_of_id == duplicate.id


# --- 5. detection must only offer merges that the merge endpoint accepts ----------


def test_an_empty_contract_between_two_contracts_does_not_bridge_them(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    first = make_contract(session, company, "HT-2025-001")
    second = make_contract(session, company, "HT-2025-002")
    january = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31), contract=first)
    february = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))
    make_membership(session, company, start=date(2025, 3, 1), end=date(2025, 3, 31), contract=second)

    fragments = client.get(
        DUPLICATES.format(company_id=company.id), headers=headers()
    ).json()["fragments"]

    assert [fragment["membership_ids"] for fragment in fragments] == [
        [str(january.id), str(february.id)]
    ]
    # And the pair the endpoint did offer is indeed mergeable.
    merged = client.post(
        MERGE, json=body(january, [february]), headers=headers(permissions=MERGE_PERM)
    )
    assert merged.status_code == 200, merged.text


def test_a_master_with_no_contract_can_join_a_contracted_row(client: TestClient, session: Session) -> None:
    company = make_company(session)
    contract = make_contract(session, company, "HT-2025-001")
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(
        session, company, start=date(2025, 2, 1), end=date(2025, 2, 28), contract=contract
    )

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 200, response.text
    assert fetch(session, master.id).contract_id is None  # the master keeps its own terms


# --- 6. shadowed ----------------------------------------------------------------


def test_a_different_tier_cover_is_an_upgrade_not_a_shadowed_duplicate(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    make_membership(
        session, company, start=date(2025, 1, 1), end=date(2025, 12, 31), tier="platinum"
    )
    make_membership(
        session,
        company,
        start=date(2025, 3, 1),
        end=date(2025, 5, 31),
        tier="gold",
        status="terminated",
    )

    response = client.get(DUPLICATES.format(company_id=company.id), headers=headers())

    assert response.status_code == 200
    assert response.json()["shadowed"] == []


def test_an_exactly_equal_effective_row_shadows_the_terminated_one(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    live = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 6, 30))
    ghost = make_membership(
        session, company, start=date(2025, 1, 1), end=date(2025, 6, 30), status="terminated"
    )

    response = client.get(DUPLICATES.format(company_id=company.id), headers=headers())

    assert response.json()["shadowed"] == [
        {
            "id": str(ghost.id),
            "covered_by_id": str(live.id),
            "tier": "gold",
            "start_date": "2025-01-01",
            "end_date": "2025-06-30",
        }
    ]


def test_shadowed_residue_is_never_a_fragment(client: TestClient, session: Session) -> None:
    company = make_company(session)
    live = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 12, 31))
    make_membership(
        session, company, start=date(2025, 3, 1), end=date(2025, 5, 31), status="terminated"
    )

    body_json = client.get(DUPLICATES.format(company_id=company.id), headers=headers()).json()

    assert body_json["fragments"] == []
    assert [item["covered_by_id"] for item in body_json["shadowed"]] == [str(live.id)]


# --- 7. status derivation at the exact boundary -----------------------------------


def test_the_status_boundaries_are_inclusive(
    client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CRM_AS_OF", "2025-06-15")
    company = make_company(session)
    # Ends exactly on the reference day: still active.
    active_master = make_membership(session, company, start=date(2025, 4, 1), end=date(2025, 5, 31))
    active_tail = make_membership(session, company, start=date(2025, 6, 1), end=date(2025, 6, 15))
    # Starts the day after the reference day: pending.
    pending_head = make_membership(session, company, start=date(2025, 6, 16), end=date(2025, 6, 30))
    pending_tail = make_membership(session, company, start=date(2025, 7, 1), end=date(2025, 7, 31))

    first = client.post(
        MERGE, json=body(active_master, [active_tail]), headers=headers(permissions=MERGE_PERM)
    )
    second = client.post(
        MERGE, json=body(pending_head, [pending_tail]), headers=headers(permissions=MERGE_PERM)
    )

    assert first.json()["status"] == "active"
    assert second.json()["status"] == "pending"


def test_a_fully_past_merge_becomes_expired(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2024, 1, 1), end=date(2024, 1, 31))
    duplicate = make_membership(session, company, start=date(2024, 2, 1), end=date(2024, 2, 29))

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 200
    assert fetch(session, master.id).status == "expired"


# --- 8. refusals must not write anything -----------------------------------------


def test_a_refused_merge_leaves_every_row_untouched(client: TestClient, session: Session) -> None:
    company = make_company(session)
    first = make_contract(session, company, "HT-2025-001")
    second = make_contract(session, company, "HT-2025-002")
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31), contract=first)
    duplicate = make_membership(
        session, company, start=date(2025, 2, 1), end=date(2025, 2, 28), contract=second
    )

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 409
    session.expire_all()
    stored_master = fetch(session, master.id)
    stored_duplicate = fetch(session, duplicate.id)
    assert (stored_master.start_date, stored_master.end_date) == (date(2025, 1, 1), date(2025, 1, 31))
    assert stored_duplicate.deleted_at is None
    assert stored_duplicate.merged_into_id is None
    assert RECORDER.calls == []


def test_the_same_duplicate_cannot_be_merged_twice(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))
    first = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))
    assert first.status_code == 200

    again = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert again.status_code == 404
    assert again.json()["error"]["code"] == "CRM_MEMBERSHIP_NOT_FOUND"


def test_a_soft_deleted_master_is_a_404(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))
    master.deleted_at = master.updated_at
    session.commit()

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 404


# --- 9. other tiers stay out of the way ------------------------------------------


def test_merging_one_tier_leaves_the_other_tier_alone(client: TestClient, session: Session) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31), tier="gold")
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28), tier="gold")
    platinum = make_membership(
        session, company, start=date(2025, 1, 1), end=date(2025, 3, 31), tier="platinum"
    )

    response = client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 200
    stored = fetch(session, platinum.id)
    assert (stored.start_date, stored.end_date, stored.deleted_at) == (
        date(2025, 1, 1),
        date(2025, 3, 31),
        None,
    )


# --- 10. the change log records the soft delete -----------------------------------


def test_the_change_log_shows_the_soft_delete_and_the_new_home(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    master = make_membership(session, company, start=date(2025, 1, 1), end=date(2025, 1, 31))
    duplicate = make_membership(session, company, start=date(2025, 2, 1), end=date(2025, 2, 28))

    client.post(MERGE, json=body(master, [duplicate]), headers=headers(permissions=MERGE_PERM))

    absorbed = next(call for call in RECORDER.calls if call.object_id == duplicate.id)
    assert absorbed.before["deleted_at"] is None
    assert absorbed.after["deleted_at"] is not None
    assert absorbed.after["merged_into_id"] == str(master.id)
    assert absorbed.action == "merge"


# --- 11. malformed input gets the same envelope -----------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {"master_id": "not-a-uuid", "duplicate_ids": ["x"], "confirm": True},
        {"master_id": str(uuid.uuid4()), "duplicate_ids": "abc", "confirm": True},
        {"duplicate_ids": [], "confirm": True},
        {"master_id": str(uuid.uuid4()), "duplicate_ids": [str(uuid.uuid4())], "confirm": "maybe"},
    ],
)
def test_a_malformed_body_uses_the_error_envelope(
    client: TestClient, session: Session, payload: dict
) -> None:
    response = client.post(MERGE, json=payload, headers=headers(permissions=MERGE_PERM))

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "CRM_VALIDATION_ERROR"
    assert error["details"]["errors"]


def test_a_caller_without_the_merge_permission_is_refused(client: TestClient, session: Session) -> None:
    response = client.post(
        MERGE,
        json={"master_id": str(uuid.uuid4()), "duplicate_ids": [str(uuid.uuid4())], "confirm": True},
        headers=headers(),
    )

    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "crm.membership.merge"


def test_an_unauthenticated_caller_gets_401_not_422(session: Session) -> None:
    bare = TestClient(app)
    response = bare.post(
        MERGE,
        json={"master_id": str(uuid.uuid4()), "duplicate_ids": [str(uuid.uuid4())], "confirm": True},
        headers={"X-Org-Id": str(uuid.uuid4())},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"


# --- 12. the duplicates endpoint stays consistent after a merge -------------------


def test_detection_after_the_widest_merge_reports_only_the_untouched_tail(
    client: TestClient, session: Session
) -> None:
    company = make_company(session)
    spans = monthly_ranges(date(2025, 1, 1), 14)
    rows = [make_membership(session, company, start=start, end=end) for start, end in spans]

    before = client.get(DUPLICATES.format(company_id=company.id), headers=headers()).json()
    assert len(before["fragments"]) == 1
    assert before["fragments"][0]["count"] == 14

    client.post(MERGE, json=body(rows[0], rows[1:13]), headers=headers(permissions=MERGE_PERM))

    after = client.get(DUPLICATES.format(company_id=company.id), headers=headers()).json()
    # Twelve merges are the ceiling, so the fourteenth month is still a fragment
    # next to the widened master — reported, never silently absorbed.
    assert after["fragments"] == [
        {
            "tier": "gold",
            "membership_ids": [str(rows[0].id), str(rows[13].id)],
            "start_date": "2025-01-01",
            "end_date": spans[13][1].isoformat(),
            "count": 2,
        }
    ]
    remaining = session.execute(
        select(Membership).where(Membership.deleted_at.is_(None))
    ).scalars().all()
    assert len(remaining) == 2
