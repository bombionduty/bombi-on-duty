"""General Cleaning day: a flagged weekly task follows the per-week cleaning-day
override (holidays move it) instead of its fixed weekday — checklist + its own
reminders together."""
from datetime import date, time as _time

import pytest

from app.services import weekly_service as ws
from app.repositories import cleaning_repo


def test_week_start_is_monday():
    assert cleaning_repo.week_start(date(2026, 12, 27)) == date(2026, 12, 21)  # Sun -> Mon
    assert cleaning_repo.week_start(date(2026, 12, 21)) == date(2026, 12, 21)  # Mon -> Mon


def test_occurrence_follows_override_only_for_cleaning(monkeypatch):
    ref = date(2026, 12, 27)  # Sunday; its week is Dec 21–27
    monkeypatch.setattr(cleaning_repo, "get_for_week", lambda r: date(2026, 12, 22))  # Tue
    gc = {"General Cleaning": True, "Weekday": "SAT"}
    normal = {"General Cleaning": False, "Weekday": "SAT"}
    assert ws._occurrence_for(gc, ref) == date(2026, 12, 22)           # follows override
    assert ws._occurrence_for(normal, ref).strftime("%a").upper() == "SAT"  # ignores it


def test_occurrence_falls_back_to_weekday_when_no_override(monkeypatch):
    monkeypatch.setattr(cleaning_repo, "get_for_week", lambda r: None)
    gc = {"General Cleaning": True, "Weekday": "SAT"}
    assert ws._occurrence_for(gc, date(2026, 12, 27)).strftime("%a").upper() == "SAT"


def _gc_def():
    return {"Weekly ID": "WK1", "Title": "General Cleaning", "Weekday": "SAT",
            "Time": "23:00", "Cutoff Time": "01:00", "Default Doer Staff ID": "",
            "Requires Verification": False}


@pytest.mark.asyncio
async def test_apply_cleaning_day_moves_pending_unposted(monkeypatch):
    monkeypatch.setattr(ws.repo, "general_cleaning_defs", lambda: [_gc_def()])
    inst = {"Instance ID": "WKI1", "Weekly ID": "WK1", "Date": "2026-12-26",
            "Status": ws.repo.ST_PENDING, "Group Message ID": ""}
    monkeypatch.setattr(ws.repo, "all_instances", lambda: [inst])
    updates = {}
    monkeypatch.setattr(ws.repo, "update_instance", lambda iid, ch: updates.setdefault(iid, ch))
    monkeypatch.setattr(ws.repo, "add_instance",
                        lambda **kw: pytest.fail("should move, not create"))
    res = await ws.apply_cleaning_day(date(2026, 12, 22), date(2026, 12, 22))
    assert res["moved"] == ["General Cleaning"]
    assert updates["WKI1"]["Date"] == "2026-12-22"
    assert updates["WKI1"]["Weekday"] == "TUE"


@pytest.mark.asyncio
async def test_apply_cleaning_day_leaves_posted_instance(monkeypatch):
    monkeypatch.setattr(ws.repo, "general_cleaning_defs", lambda: [_gc_def()])
    inst = {"Instance ID": "WKI1", "Weekly ID": "WK1", "Date": "2026-12-26",
            "Status": ws.repo.ST_PENDING, "Group Message ID": "999"}  # already posted
    monkeypatch.setattr(ws.repo, "all_instances", lambda: [inst])
    monkeypatch.setattr(ws.repo, "update_instance",
                        lambda iid, ch: pytest.fail("must not move a posted card"))
    monkeypatch.setattr(ws.repo, "add_instance", lambda **kw: pytest.fail("must not create"))
    res = await ws.apply_cleaning_day(date(2026, 12, 22), date(2026, 12, 22))
    assert res["locked"] == ["General Cleaning"]


@pytest.mark.asyncio
async def test_apply_cleaning_day_creates_when_missing(monkeypatch):
    monkeypatch.setattr(ws.repo, "general_cleaning_defs", lambda: [_gc_def()])
    monkeypatch.setattr(ws.repo, "all_instances", lambda: [])
    monkeypatch.setattr(ws.staff_repo, "get_by_staff_id", lambda sid: None)
    created = []
    monkeypatch.setattr(ws.repo, "add_instance", lambda **kw: created.append(kw))
    # Freeze "now" before the new cutoff so the window is still open.
    monkeypatch.setattr(ws.clock, "now",
                        lambda: ws.clock.from_iso("2026-12-22T10:00:00+08:00"))
    res = await ws.apply_cleaning_day(date(2026, 12, 22), date(2026, 12, 22))
    assert res["created"] == ["General Cleaning"]
    assert created[0]["date_iso"] == "2026-12-22"
    assert created[0]["weekday"] == "TUE"
