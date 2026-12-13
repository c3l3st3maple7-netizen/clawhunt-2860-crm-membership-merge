"""One clock for the business date used by fragment detection and status derivation.

``CRM_AS_OF`` pins the reference day so a dry run and the tests are reproducible;
without it the current date is used.
"""

from __future__ import annotations

from datetime import date, timedelta

from app.core import env_str, utcnow


def business_date() -> date:
    raw = env_str("CRM_AS_OF")
    if raw:
        try:
            return date.fromisoformat(raw)
        except ValueError as exc:
            raise RuntimeError(f"CRM_AS_OF must be YYYY-MM-DD, got {raw!r}") from exc
    return utcnow().date()


def derives_status(row_start: date, row_end: date, as_of: date) -> str:
    """pending / active / expired from the date range alone (""terminated"" is manual)."""
    if row_start > as_of:
        return "pending"
    if row_end < as_of:
        return "expired"
    return "active"


def next_day(value: date) -> date:
    return value + timedelta(days=1)
