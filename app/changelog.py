"""Stub of the enterprise change-history ticket (crm_change_log / record_change).

The history ticket is a separate work order; until it is merged this module keeps
the exact signature the merge path calls, and records the calls in memory so the
integration test can prove *what* would be written (one row per absorbed record,
all sharing one operation_id). Swapping in the real writer means replacing
:func:`record_change` with an insert into ``crm_change_log`` — no caller changes.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session


@dataclass(frozen=True)
class ChangeCall:
    object_type: str
    object_id: uuid.UUID
    action: str
    before: dict[str, Any]
    after: dict[str, Any]
    actor: str
    reason: str | None = None
    operation_id: uuid.UUID | None = None


@dataclass
class _Recorder:
    calls: list[ChangeCall] = field(default_factory=list)

    def reset(self) -> None:
        self.calls.clear()


RECORDER = _Recorder()


def record_change(
    session: Session,
    object_type: str,
    object_id: uuid.UUID,
    action: str,
    before: dict[str, Any],
    after: dict[str, Any],
    actor: str,
    reason: str | None = None,
    operation_id: uuid.UUID | None = None,
) -> None:
    """Signature fixed by the history ticket; this body is the stub."""
    del session  # the real writer shares the caller's transaction
    RECORDER.calls.append(
        ChangeCall(
            object_type=object_type,
            object_id=object_id,
            action=action,
            before=before,
            after=after,
            actor=actor,
            reason=reason,
            operation_id=operation_id,
        )
    )
