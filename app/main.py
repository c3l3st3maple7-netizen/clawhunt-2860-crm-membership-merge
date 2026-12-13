"""FastAPI surface for S2-CRM-035 (membership fragments and contiguous merge)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import core
from app.core import DomainError
from app.iam import Principal, principal_from_headers
from app.models import Membership
from app.schemas import DuplicatesOut, MembershipOut, MergeOut, MergeRequest
from app.services import memberships as service

app = FastAPI(title="member space · crm membership merge", version="1.0.0")


def get_session() -> Iterator[Session]:
    session = core.get_session_factory()()
    try:
        yield session
    finally:
        session.close()


SessionDep = Annotated[Session, Depends(get_session)]
PrincipalDep = Annotated[Principal, Depends(principal_from_headers)]


@app.exception_handler(DomainError)
def _domain_error(_request: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
    )


@app.exception_handler(RequestValidationError)
def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """A malformed body is answered in the same envelope as every business refusal."""
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "CRM_VALIDATION_ERROR",
                "message": "the request body does not match the API schema",
                "details": {
                    "errors": [
                        {"loc": [str(part) for part in error.get("loc", [])], "msg": error.get("msg", "")}
                        for error in exc.errors()
                    ]
                },
            }
        },
    )


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/crm/companies/{company_id}/memberships/duplicates", response_model=DuplicatesOut)
def duplicates(company_id: uuid.UUID, session: SessionDep, principal: PrincipalDep) -> DuplicatesOut:
    return service.detect_duplicates(session, principal, company_id)


@app.get("/api/crm/memberships/{membership_id}", response_model=MembershipOut)
def get_membership(membership_id: uuid.UUID, session: SessionDep, principal: PrincipalDep) -> MembershipOut:
    row = session.get(Membership, membership_id)
    if row is None or row.org_id != principal.org_id:
        raise DomainError(
            404, "CRM_MEMBERSHIP_NOT_FOUND", "membership not found", {"id": str(membership_id)}
        )
    return MembershipOut.model_validate(row)


@app.post("/api/crm/memberships/merge", response_model=MergeOut)
def merge(payload: MergeRequest, session: SessionDep, principal: PrincipalDep) -> MergeOut:
    return service.merge_memberships(session, principal, payload)
