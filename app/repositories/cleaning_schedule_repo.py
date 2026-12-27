"""Official recurring General Cleaning schedule.

Each row is a cleaning EVENT with two steps:
  * clean step  — the cleaners submit the COMPLETED sheet on the clean weekday.
  * verify step — a named verifier submits the VERIFIED sheet the next day.

Staff ids are stored comma-separated (cleaners can be several; verifier is one).
The weekly generator turns each active event into two occurrences per week.
"""
from __future__ import annotations

from app.repositories.base import as_bool, gen_id, now_iso
from app.sheets import client, schema


def _t():
    return client.table(schema.CLEANING_SCHEDULE)


def _ids(raw) -> list[str]:
    return [x.strip() for x in str(raw or "").split(",") if x.strip()]


def all_events() -> list[dict]:
    try:
        return _t().all()
    except Exception:
        return []


def active_events() -> list[dict]:
    return [e for e in all_events() if as_bool(e.get("Active", True))]


def get_event(event_id: str) -> dict | None:
    try:
        return _t().find("Event ID", event_id)
    except Exception:
        return None


def add_event(**fields) -> dict:
    row = {
        "Event ID": gen_id("GCE"),
        "Label": fields.get("label", ""),
        "Active": True,
        "Clean Weekday": str(fields.get("clean_weekday") or "").upper(),
        "Clean Time": fields.get("clean_time", ""),
        "Clean Reminder Times": fields.get("clean_reminder_times", ""),
        "Clean Cutoff": fields.get("clean_cutoff", ""),
        "Cleaner Staff IDs": ",".join(fields.get("cleaner_staff_ids", []) or []),
        "Verify Weekday": str(fields.get("verify_weekday") or "").upper(),
        "Verify Time": fields.get("verify_time", ""),
        "Verify Reminder Times": fields.get("verify_reminder_times", ""),
        "Verify Cutoff": fields.get("verify_cutoff", ""),
        "Verifier Staff ID": str(fields.get("verifier_staff_id") or ""),
        "Created At": now_iso(),
        "Updated At": now_iso(),
    }
    _t().append(row)
    return row


def update_event(event_id: str, **fields) -> bool:
    changes = {"Updated At": now_iso()}
    mapping = {
        "label": "Label", "active": "Active",
        "clean_weekday": "Clean Weekday", "clean_time": "Clean Time",
        "clean_reminder_times": "Clean Reminder Times", "clean_cutoff": "Clean Cutoff",
        "verify_weekday": "Verify Weekday", "verify_time": "Verify Time",
        "verify_reminder_times": "Verify Reminder Times", "verify_cutoff": "Verify Cutoff",
        "verifier_staff_id": "Verifier Staff ID",
    }
    for k, col in mapping.items():
        if k in fields:
            v = fields[k]
            if k in ("clean_weekday", "verify_weekday"):
                v = str(v or "").upper()
            if k == "active":
                v = bool(v)
            changes[col] = v
    if "cleaner_staff_ids" in fields:
        changes["Cleaner Staff IDs"] = ",".join(fields["cleaner_staff_ids"] or [])
    return _t().update("Event ID", event_id, changes)


def cleaner_ids(event: dict) -> list[str]:
    return _ids(event.get("Cleaner Staff IDs"))


def seed_defaults() -> int:
    """Create the two standard events (Thursday + Saturday) once, with days/times
    pre-filled and staff left blank for the admin to assign. Returns how many were
    created (0 if the schedule already has events)."""
    if all_events():
        return 0
    # Opening cleaning: done at opening, completed sheet in by early afternoon.
    add_event(label="General Cleaning (Opening)",
              clean_weekday="THU", clean_time="14:00",
              clean_reminder_times="14:30", clean_cutoff="16:00",
              cleaner_staff_ids=[],
              verify_weekday="FRI", verify_time="14:00",
              verify_reminder_times="14:30", verify_cutoff="16:00",
              verifier_staff_id="")
    # Closing cleaning runs 11 PM–1 AM: the card posts at 23:00 and the completed
    # sheet is due by ~01:30 (cutoff rolls past midnight automatically).
    add_event(label="General Cleaning (Closing)",
              clean_weekday="SAT", clean_time="23:00",
              clean_reminder_times="00:30", clean_cutoff="01:30",
              cleaner_staff_ids=[],
              verify_weekday="SUN", verify_time="14:00",
              verify_reminder_times="14:30", verify_cutoff="16:00",
              verifier_staff_id="")
    return 2


# Rename the original seeded labels (named after their default day) to day-neutral
# names, since the actual cleaning day can change week to week.
_LABEL_MIGRATION = {
    "Thursday cleaning": "General Cleaning (Opening)",
    "Saturday cleaning": "General Cleaning (Closing)",
}


def migrate_default_labels() -> int:
    """One-time rename of the old day-named default events. Returns count renamed."""
    n = 0
    for e in all_events():
        old = str(e.get("Label") or "")
        if old in _LABEL_MIGRATION:
            update_event(str(e.get("Event ID")), label=_LABEL_MIGRATION[old])
            n += 1
    return n
