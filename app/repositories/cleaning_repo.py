"""Per-week General Cleaning day override.

The General Cleaning checklist normally runs on its weekly task's default
weekday. On a holiday week the admin can move it: one row per week (keyed by the
week's Monday) holds the chosen cleaning date. Everything general-cleaning — the
checklist and its own reminders — then follows that date for that week only.

Rows are upserted, never deleted; clearing an override sets the Date blank.
"""
from __future__ import annotations

from datetime import date, timedelta

from app.repositories.base import now_iso
from app.sheets import client, schema


def _t():
    return client.table(schema.GENERAL_CLEANING_DAYS)


def week_start(d: date) -> date:
    """The Monday of the Mon–Sun week containing `d`."""
    return d - timedelta(days=d.weekday())


def get_for_week(ref: date) -> date | None:
    """The overridden cleaning date for ref's week, or None if not set.
    Any read error defaults to None (fall back to the task's normal weekday)."""
    try:
        from app import clock
        row = _t().find("Week Start", week_start(ref).isoformat())
        raw = str((row or {}).get("Date") or "").strip()
        return clock.parse_date(raw) if raw else None
    except Exception:
        return None


def set_for_week(ref: date, cleaning_date: date | None, by: str = "") -> None:
    key = week_start(ref).isoformat()
    changes = {
        "Date": cleaning_date.isoformat() if cleaning_date else "",
        "Updated At": now_iso(), "Updated By": by,
    }
    t = _t()
    if t.find("Week Start", key):
        t.update("Week Start", key, changes)
    else:
        t.append({"Week Start": key, **changes})
