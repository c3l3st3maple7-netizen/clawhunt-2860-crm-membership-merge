"""Request and response bodies for membership duplicate detection and merge."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field


class FragmentOut(BaseModel):
    tier: str
    membership_ids: list[uuid.UUID]
    start_date: date
    end_date: date
    count: int


class ShadowedOut(BaseModel):
    id: uuid.UUID
    covered_by_id: uuid.UUID
    tier: str
    start_date: date
    end_date: date


class DuplicatesOut(BaseModel):
    company_id: uuid.UUID
    as_of: date
    fragments: list[FragmentOut]
    shadowed: list[ShadowedOut]


class MergeRequest(BaseModel):
    master_id: uuid.UUID
    duplicate_ids: list[uuid.UUID] = Field(default_factory=list)
    confirm: bool = False


class MembershipOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    company_id: uuid.UUID
    tier: str
    start_date: date
    end_date: date
    contract_id: uuid.UUID | None
    seat_count: int
    annual_fee_fen: int
    renewal_of_id: uuid.UUID | None
    status: str
    merged_into_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class RepointedOut(BaseModel):
    renewals: int


class MergeOut(BaseModel):
    master: MembershipOut
    merged_ids: list[uuid.UUID]
    status: str
    operation_id: uuid.UUID
    repointed: RepointedOut
