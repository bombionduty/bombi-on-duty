"""Weekly accountability checklists (Feature 3).

Two layers:
  * Weekly Tasks      — the permanent library (e.g. "General Cleaning", Sat 23:00).
                        Each entry is a single photo-proof item with its own doer
                        default + reminder/cutoff times.
  * Weekly Instances  — one row per week's occurrence of a task, carrying the
                        two-step doer→checker photo state.

Defensive reads: if a tab doesn't exist yet, getters return empty instead of
raising (the auto-header-sync creates the tabs on first write).
"""
from __future__ import annotations

import logging

from app import clock
from app.repositories.base import gen_id
from app.sheets import client, schema

log = logging.getLogger(__name__)

# Instance status values.
ST_PENDING = "Pending"       # posted / awaiting the doer's completion photo
ST_DOER_DONE = "Doer Done"   # doer photo in — awaiting a different staffer to verify
ST_VERIFIED = "Verified"     # checker photo in — fully accountable + done
ST_MISSING = "Missing"       # cutoff passed without full verification

OPEN_STATES = {ST_PENDING, ST_DOER_DONE}


def _now() -> str:
    return clock.iso(clock.now())


# ------------------------------------------------------------- definitions
def _defs():
    return client.table(schema.WEEKLY_TASKS)


def all_defs() -> list[dict]:
    try:
        return _defs().all()
    except Exception as e:
        log.debug("weekly defs read failed (tab missing?): %s", e)
        return []


def active_defs() -> list[dict]:
    from app.repositories.base import as_bool
    return [d for d in all_defs() if as_bool(d.get("Active"))]


def get_def(weekly_id: str) -> dict | None:
    try:
        return _defs().find("Weekly ID", weekly_id)
    except Exception:
        return None


def add_def(*, title: str, instructions: str, weekday: str, time: str,
            reminder_times: str, cutoff_time: str,
            default_doer: dict | None = None, requires_verification: bool = False,
            general_cleaning: bool = False, created_by: str = "") -> dict:
    row = {
        "Weekly ID": gen_id("WK"),
        "Title": title,
        "Instructions": instructions,
        "Weekday": weekday.upper(),
        "Time": time,
        "Reminder Times": reminder_times,
        "Cutoff Time": cutoff_time,
        "Default Doer Staff ID": str((default_doer or {}).get("Staff ID", "")),
        "Default Doer Name": str((default_doer or {}).get("Staff Name", "")),
        "Requires Verification": bool(requires_verification),
        "General Cleaning": bool(general_cleaning),
        "Active": True,
        "Created By": str(created_by or ""),
        "Created At": _now(),
        "Updated At": _now(),
    }
    _defs().append(row)
    return row


def general_cleaning_defs() -> list[dict]:
    """Active weekly tasks flagged as General Cleaning (they follow the per-week
    General Cleaning day instead of a fixed weekday)."""
    from app.repositories.base import as_bool
    return [d for d in active_defs() if as_bool(d.get("General Cleaning"))]


def update_def(weekly_id: str, changes: dict) -> bool:
    return _defs().update("Weekly ID", weekly_id, {**changes, "Updated At": _now()})


# --------------------------------------------------------------- instances
def _inst():
    return client.table(schema.WEEKLY_INSTANCES)


def all_instances() -> list[dict]:
    try:
        return _inst().all()
    except Exception as e:
        log.debug("weekly instances read failed (tab missing?): %s", e)
        return []


def get_instance(instance_id: str) -> dict | None:
    try:
        return _inst().find("Instance ID", instance_id)
    except Exception:
        return None


def instance_for(weekly_id: str, date_iso: str) -> dict | None:
    for r in all_instances():
        if str(r.get("Weekly ID")) == str(weekly_id) and str(r.get("Date")) == date_iso:
            return r
    return None


def instances_for_date(date_iso: str) -> list[dict]:
    return [r for r in all_instances() if str(r.get("Date")) == date_iso]


def open_instances() -> list[dict]:
    return [r for r in all_instances() if str(r.get("Status")) in OPEN_STATES]


def add_instance(*, weekly_id: str, title: str, date_iso: str, weekday: str,
                 doer: dict | None, time: str, cutoff_at: str,
                 requires_verification: bool = False,
                 assignee_tg_ids: list | None = None,
                 assignee_staff_ids: list | None = None, reminder_times: str = "",
                 cleaning_event_id: str = "", cleaning_role: str = "",
                 cleaning_week: str = "") -> dict:
    row = {
        "Instance ID": gen_id("WKI"),
        "Weekly ID": weekly_id,
        "Title": title,
        "Date": date_iso,
        "Weekday": weekday.upper(),
        "Requires Verification": bool(requires_verification),
        "Doer Staff ID": str((doer or {}).get("Staff ID", "")),
        "Doer Name": str((doer or {}).get("Staff Name", "")),
        "Doer Telegram User ID": str((doer or {}).get("Telegram User ID", "")),
        "Status": ST_PENDING,
        "Doer Photo File ID": "",
        "Doer Submitted At": "",
        "Checker Staff ID": "",
        "Checker Name": "",
        "Checker Telegram User ID": "",
        "Checker Photo File ID": "",
        "Checker Verified At": "",
        "Group Message ID": "",
        "Time": time,
        "Cutoff At": cutoff_at,
        "Missing At Cutoff": False,
        "Assignee Telegram IDs": ",".join(str(x) for x in (assignee_tg_ids or []) if str(x)),
        "Assignee Staff IDs": ",".join(str(x) for x in (assignee_staff_ids or []) if str(x)),
        "Reminder Times": reminder_times or "",
        "Cleaning Event ID": cleaning_event_id or "",
        "Cleaning Role": cleaning_role or "",
        "Cleaning Week": cleaning_week or "",
        "Created At": _now(),
        "Updated At": _now(),
    }
    _inst().append(row)
    return row


def cleaning_instances_for_week(event_id: str, role: str, week: str) -> list[dict]:
    """All cleaning occurrences for an event + role (completed|verified) in a given
    cleaning week (the Monday ISO of the clean week). Legacy rows without a
    Cleaning Week are matched by falling back to their date's Monday."""
    from datetime import date as _date, timedelta as _td
    out = []
    for r in all_instances():
        if (str(r.get("Cleaning Event ID")) != str(event_id)
                or str(r.get("Cleaning Role")) != role):
            continue
        wk = str(r.get("Cleaning Week") or "")
        if not wk:
            try:
                d = _date.fromisoformat(str(r.get("Date")))
                wk = (d - _td(days=d.weekday())).isoformat()
            except Exception:
                wk = ""
        if wk == str(week):
            out.append(r)
    return out


def cleaning_instance_for(event_id: str, role: str, week: str) -> dict | None:
    """First cleaning occurrence for an event + role in a cleaning week, or None."""
    rows = cleaning_instances_for_week(event_id, role, week)
    return rows[0] if rows else None


def is_cleaning_occurrence(r: dict) -> bool:
    """True if this weekly instance is a General Cleaning schedule occurrence —
    managed in the dedicated Cleaning tab, so it must be hidden from the Weekly
    tab. Catches current event-linked rows (Cleaning Role / Event ID set) and
    legacy '— completed/verified sheet' rows made before those columns existed."""
    if str(r.get("Cleaning Role") or "") or str(r.get("Cleaning Event ID") or ""):
        return True
    t = str(r.get("Title") or "").strip()
    return t.endswith("— completed sheet") or t.endswith("— verified sheet")


def backfill_cleaning_weeks() -> int:
    """Stamp a stable Cleaning Week (Monday of the current date) on any cleaning
    occurrence missing one — legacy rows created before the column existed. Without
    this, moving such a row's date recomputes its week and the scheduler would
    regenerate the original, looking like the edit reverted. Returns count fixed."""
    from datetime import date as _date, timedelta as _td
    changes: dict = {}
    for r in all_instances():
        if not str(r.get("Cleaning Event ID")) or str(r.get("Cleaning Week") or ""):
            continue
        try:
            d = _date.fromisoformat(str(r.get("Date")))
            wk = (d - _td(days=d.weekday())).isoformat()
        except Exception:
            continue
        changes[str(r.get("Instance ID"))] = {"Cleaning Week": wk}
    if changes:
        try:
            _inst().update_many("Instance ID", changes)
        except Exception as e:
            log.debug("cleaning-week backfill failed: %s", e)
            return 0
    return len(changes)


def delete_instance(instance_id: str) -> bool:
    try:
        return _inst().delete("Instance ID", instance_id) > 0
    except Exception as e:
        log.debug("instance delete failed: %s", e)
        return False


def instances_in_week(week_dates: set[str]) -> list[dict]:
    return [r for r in all_instances() if str(r.get("Date")) in week_dates]


def update_instance(instance_id: str, changes: dict) -> bool:
    return _inst().update("Instance ID", instance_id, {**changes, "Updated At": _now()})
