"""Identity stub for S2-IAM.

The real IAM ticket issues a token, resolves the operator and answers "may this
operator do X in this organisation". Until it is merged the workbench gateway
forwards the resolved facts as headers, so this module is the single replacement
point: swap :func:`principal_from_headers` for the IAM client and every permission
check below keeps working unchanged.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Header

from app.core import DomainError


@dataclass(frozen=True)
class Principal:
    user_id: str
    org_id: uuid.UUID
    permissions: frozenset[str]

    def can(self, permission: str) -> bool:
        return permission in self.permissions


def principal_from_headers(
    x_user_id: Annotated[str | None, Header(alias="X-User-Id")] = None,
    x_org_id: Annotated[str | None, Header(alias="X-Org-Id")] = None,
    x_permissions: Annotated[str | None, Header(alias="X-Permissions")] = None,
) -> Principal:
    """Resolve the caller, refusing to guess a tenant."""
    if not x_user_id or not x_user_id.strip():
        raise DomainError(401, "UNAUTHENTICATED", "X-User-Id header is required")
    if not x_org_id or not x_org_id.strip():
        raise DomainError(400, "ORG_REQUIRED", "X-Org-Id header is required")
    try:
        org_id = uuid.UUID(x_org_id.strip())
    except ValueError as exc:
        raise DomainError(400, "ORG_INVALID", "X-Org-Id is not a valid organisation id") from exc
    granted = frozenset(part.strip() for part in (x_permissions or "").split(",") if part.strip())
    return Principal(user_id=x_user_id.strip(), org_id=org_id, permissions=granted)


def require(principal: Principal, permission: str) -> None:
    """403 with the permission code the caller is missing (never a silent pass)."""
    if not principal.can(permission):
        raise DomainError(
            403,
            "PERMISSION_DENIED",
            f"permission {permission} is required",
            {"required_permission": permission},
        )
