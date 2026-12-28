"""General Cleaning subsystem: recurring clean→verify schedule generates weekly
occurrences with the right dates/assignees, multi-cleaner tagging + submission,
and per-week date/staff overrides (verify follows the clean day)."""
from datetime import date

import pytest

from app.services import weekly_service as ws


def _staff(sid, tg, name, uname=""):
    return {"Staff ID": sid, "Telegram User ID": tg, "Staff Name": name,
            "Telegram Username": uname}


def test_ensure_cleaning_generates_completed_and_verified(monkeypatch):
    from app.repositories import cleaning_schedule_repo as cs
    ev = {"Event ID": "E1", "Label": "Thursday cleaning", "Clean Weekday": "THU",
          "Clean Time": "14:00", "Clean Reminder Times": "14:30", "Clean Cutoff": "16:00",
          "Cleaner Staff IDs": "S1,S2", "Verify Weekday": "FRI", "Verify Time": "14:00",
          "Verify Reminder Times": "14:30", "Verify Cutoff": "16:00", "Verifier Staff ID": "S3"}
    monkeypatch.setattr(cs, "active_events", lambda: [ev])
    monkeypatch.setattr(cs, "cleaner_ids", lambda e: ["S1", "S2"])
    staff = {"S1": _staff("S1", 101, "Carol"), "S2": _staff("S2", 102, "Angel"),
             "S3": _staff("S3", 103, "Allyssa")}
    monkeypatch.setattr(ws.staff_repo, "get_by_staff_id", lambda s: staff.get(s))
    monkeypatch.setattr(ws.repo, "cleaning_instances_for_week", lambda eid, role, wk: [])
    created = []
    monkeypatch.setattr(ws.repo, "add_instance", lambda **kw: created.append(kw))
    monkeypatch.setattr(ws.clock, "now", lambda: ws.clock.from_iso("2026-12-21T06:00:00+08:00"))

    ws.ensure_cleaning_instances(date(2026, 12, 21))  # Monday; Thu=24, Fri=25
    roles = {c["cleaning_role"]: c for c in created}
    assert set(roles) == {"completed", "verified"}
    assert roles["completed"]["date_iso"] == "2026-12-24"
    assert roles["completed"]["assignee_tg_ids"] == ["101", "102"]   # both cleaners tagged
    assert roles["completed"]["assignee_staff_ids"] == ["S1", "S2"]  # persisted by staff id
    assert roles["completed"]["cleaning_week"] == "2026-12-21"       # stable week marker
    assert roles["verified"]["date_iso"] == "2026-12-25"             # next day
    assert roles["verified"]["assignee_tg_ids"] == ["103"]           # the verifier
    assert roles["verified"]["cleaning_week"] == "2026-12-21"        # same cleaning week


def test_dedupe_collapses_duplicate_occurrences(monkeypatch):
    """Duplicate occurrences for the same event+role+week collapse to one; a posted
    row wins over bare pending ones, and the extras are deleted."""
    posted = {"Instance ID": "I-posted", "Group Message ID": "9",
              "Status": ws.repo.ST_PENDING, "Assignee Staff IDs": "S1",
              "Cleaning Week": "2026-12-21", "Updated At": "2026-12-21T01:00:00+08:00"}
    bare1 = {"Instance ID": "I-b1", "Group Message ID": "", "Status": ws.repo.ST_PENDING,
             "Assignee Staff IDs": "", "Cleaning Week": "2026-12-21"}
    bare2 = {"Instance ID": "I-b2", "Group Message ID": "", "Status": ws.repo.ST_PENDING,
             "Assignee Staff IDs": "", "Cleaning Week": "2026-12-21"}
    monkeypatch.setattr(ws.repo, "cleaning_instances_for_week",
                        lambda eid, role, wk: [posted, bare1, bare2])
    deleted = []
    monkeypatch.setattr(ws.repo, "delete_instance", lambda iid: deleted.append(iid) or True)
    monkeypatch.setattr(ws.repo, "update_instance", lambda iid, ch: True)

    survivor = ws._dedupe_cleaning("E1", "completed", "2026-12-21")
    assert survivor["Instance ID"] == "I-posted"       # posted row kept
    assert set(deleted) == {"I-b1", "I-b2"}            # duplicates removed


def test_migrate_default_labels(monkeypatch):
    """Old day-named default events are renamed day-neutral."""
    from app.repositories import cleaning_schedule_repo as cs
    events = [{"Event ID": "E1", "Label": "Thursday cleaning"},
              {"Event ID": "E2", "Label": "Saturday cleaning"},
              {"Event ID": "E3", "Label": "Custom deep clean"}]
    monkeypatch.setattr(cs, "all_events", lambda: events)
    renamed = {}
    monkeypatch.setattr(cs, "update_event",
                        lambda eid, **kw: renamed.setdefault(eid, kw) or True)
    n = cs.migrate_default_labels()
    assert n == 2
    assert renamed["E1"]["label"] == "General Cleaning (Opening)"
    assert renamed["E2"]["label"] == "General Cleaning (Closing)"
    assert "E3" not in renamed   # custom labels untouched


def test_is_cleaning_occurrence_hides_cleaning_rows_from_weekly():
    """The Weekly tab filter recognises every kind of cleaning occurrence so none
    of them clutter it (they live in the dedicated Cleaning tab)."""
    from app.repositories import weekly_repo as wr
    # Current event-linked rows.
    assert wr.is_cleaning_occurrence({"Cleaning Role": "completed"})
    assert wr.is_cleaning_occurrence({"Cleaning Event ID": "GCE1"})
    # Legacy rows with neither column, identified by their title suffix.
    assert wr.is_cleaning_occurrence({"Title": "Thursday cleaning — completed sheet"})
    assert wr.is_cleaning_occurrence({"Title": "General Cleaning (Closing) — verified sheet"})
    # A genuine weekly accountability task is NOT a cleaning occurrence.
    assert not wr.is_cleaning_occurrence({"Title": "Photo of General Cleaning Sheet",
                                          "Weekly ID": "W1"})
    assert not wr.is_cleaning_occurrence({"Title": "Count the till"})


def test_retire_orphaned_weekly_instances(monkeypatch):
    """Occurrences of a deleted task are removed (if pending + un-posted); live
    tasks, posted rows, finished rows and cleaning occurrences are kept."""
    live = {"Instance ID": "L1", "Weekly ID": "W-live",
            "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    orphan = {"Instance ID": "O1", "Weekly ID": "W-gone",
              "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    orphan_posted = {"Instance ID": "O2", "Weekly ID": "W-gone",
                     "Group Message ID": "42", "Status": ws.repo.ST_PENDING}
    cleaning = {"Instance ID": "C1", "Weekly ID": "",
                "Cleaning Event ID": "E1", "Cleaning Role": "completed",
                "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    monkeypatch.setattr(ws.repo, "active_defs", lambda: [{"Weekly ID": "W-live"}])
    monkeypatch.setattr(ws.repo, "all_instances",
                        lambda: [live, orphan, orphan_posted, cleaning])
    deleted = []
    monkeypatch.setattr(ws.repo, "delete_instance", lambda iid: deleted.append(iid) or True)

    n = ws.retire_orphaned_weekly_instances()
    assert deleted == ["O1"]   # only the pending, un-posted orphan
    assert n == 1


def test_cleaning_card_tags_all_cleaners(monkeypatch):
    inst = {"Cleaning Role": "completed", "Status": ws.repo.ST_PENDING,
            "Title": "Thursday cleaning — completed sheet", "Time": "14:00",
            "Assignee Telegram IDs": "101,102", "Doer Telegram User ID": "101"}
    lookup = {"101": {"Staff Name": "Carol", "Telegram Username": "carol_u"},
              "102": {"Staff Name": "Angel", "Telegram Username": ""}}
    monkeypatch.setattr(ws.staff_repo, "get_by_telegram_id", lambda tg: lookup.get(str(tg)))
    c = ws.card(inst)
    assert "@carol_u" in c and "Angel" in c and "completed" in c.lower()


def test_pending_for_staff_accepts_any_cleaner(monkeypatch):
    inst = {"Instance ID": "I1", "Group Message ID": "5", "Status": ws.repo.ST_PENDING,
            "Assignee Telegram IDs": "101,102", "Doer Telegram User ID": "101"}
    monkeypatch.setattr(ws.repo, "open_instances", lambda: [inst])
    assert ws.pending_for_staff(102)      # the non-primary cleaner can still submit
    assert ws.pending_for_staff(999) == []  # an unrelated staffer cannot


@pytest.mark.asyncio
async def test_override_moves_clean_and_verify(monkeypatch):
    comp = {"Instance ID": "C1", "Cleaning Event ID": "E1", "Cleaning Role": "completed",
            "Date": "2026-12-24", "Cutoff At": "2026-12-24T16:00:00+08:00",
            "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    ver = {"Instance ID": "V1", "Cleaning Event ID": "E1", "Cleaning Role": "verified",
           "Date": "2026-12-25", "Cutoff At": "2026-12-25T16:00:00+08:00",
           "Status": ws.repo.ST_PENDING}
    insts = {"C1": comp, "V1": ver}
    monkeypatch.setattr(ws.repo, "get_instance", lambda iid: insts.get(iid))
    monkeypatch.setattr(ws.repo, "all_instances", lambda: [comp, ver])
    updates = {}
    monkeypatch.setattr(ws.repo, "update_instance",
                        lambda iid, ch: updates.setdefault(iid, {}).update(ch))

    await ws.set_cleaning_occurrence("C1", new_date=date(2026, 12, 23))  # Thu -> Wed
    assert updates["C1"]["Date"] == "2026-12-23"
    assert updates["V1"]["Date"] == "2026-12-24"   # verify follows the clean day +1


@pytest.mark.asyncio
async def test_verify_moves_independently(monkeypatch):
    """Moving only the verify occurrence (e.g. shop closed on the next day, so it's
    verified on the next open day) must NOT drag the clean day."""
    comp = {"Instance ID": "C1", "Cleaning Event ID": "E1", "Cleaning Role": "completed",
            "Date": "2026-12-31", "Cutoff At": "2026-12-31T16:00:00+08:00",
            "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    ver = {"Instance ID": "V1", "Cleaning Event ID": "E1", "Cleaning Role": "verified",
           "Date": "2027-01-01", "Cutoff At": "2027-01-01T16:00:00+08:00",
           "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    insts = {"C1": comp, "V1": ver}
    monkeypatch.setattr(ws.repo, "get_instance", lambda iid: insts.get(iid))
    monkeypatch.setattr(ws.repo, "all_instances", lambda: [comp, ver])
    updates = {}
    monkeypatch.setattr(ws.repo, "update_instance",
                        lambda iid, ch: updates.setdefault(iid, {}).update(ch))

    await ws.set_cleaning_occurrence("V1", new_date=date(2027, 1, 2))  # closed -> Jan 2
    assert updates["V1"]["Date"] == "2027-01-02"
    assert "C1" not in updates   # clean day untouched


@pytest.mark.asyncio
async def test_move_pins_cleaning_week_on_legacy_row(monkeypatch):
    """A legacy occurrence (no Cleaning Week) gets its week pinned from the OLD date
    when moved, so the scheduler won't regenerate the original."""
    comp = {"Instance ID": "C1", "Cleaning Event ID": "E1", "Cleaning Role": "completed",
            "Date": "2027-01-02", "Cleaning Week": "",  # legacy: blank
            "Cutoff At": "2027-01-02T16:00:00+08:00",
            "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    monkeypatch.setattr(ws.repo, "get_instance", lambda iid: comp)
    monkeypatch.setattr(ws.repo, "all_instances", lambda: [comp])
    updates = {}
    monkeypatch.setattr(ws.repo, "update_instance",
                        lambda iid, ch: updates.setdefault(iid, {}).update(ch))

    await ws.set_cleaning_occurrence("C1", new_date=date(2027, 1, 7))  # move Jan2 -> Jan7
    assert updates["C1"]["Date"] == "2027-01-07"
    assert updates["C1"]["Cleaning Week"] == "2026-12-28"  # pinned from OLD date (Jan 2)


def test_collapse_cleaning_duplicates_keeps_best_per_role_date(monkeypatch):
    """Several unposted pending cleaning rows for the same role+date collapse to one
    (the event-linked, assigned one wins). Posted/finished rows, and rows on other
    dates, are kept."""
    from app.repositories import cleaning_schedule_repo as cs
    monkeypatch.setattr(cs, "active_events", lambda: [{"Event ID": "E-open"}])
    best = {"Instance ID": "keep", "Cleaning Role": "completed", "Date": "2026-12-31",
            "Cleaning Event ID": "E-open", "Assignee Staff IDs": "S1",
            "Group Message ID": "", "Status": ws.repo.ST_PENDING, "Updated At": "2026-12-28"}
    legacy1 = {"Instance ID": "d1", "Title": "Thursday cleaning — completed sheet",
               "Date": "2026-12-31", "Cleaning Event ID": "",
               "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    legacy2 = {"Instance ID": "d2", "Title": "Thursday cleaning — completed sheet",
               "Date": "2026-12-31", "Cleaning Event ID": "",
               "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    posted = {"Instance ID": "p1", "Cleaning Role": "completed", "Date": "2026-12-31",
              "Group Message ID": "77", "Status": ws.repo.ST_PENDING}
    other_day = {"Instance ID": "o1", "Cleaning Role": "completed", "Date": "2027-01-07",
                 "Cleaning Event ID": "E-open",
                 "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    verify = {"Instance ID": "v1", "Cleaning Role": "verified", "Date": "2026-12-31",
              "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    monkeypatch.setattr(ws.repo, "all_instances",
                        lambda: [best, legacy1, legacy2, posted, other_day, verify])
    deleted = []
    monkeypatch.setattr(ws.repo, "delete_instance", lambda iid: deleted.append(iid) or True)

    n = ws.collapse_cleaning_duplicates()
    assert set(deleted) == {"d1", "d2"}   # only the unposted legacy duplicates
    assert n == 2
    # kept: best (survivor), posted (live card), other_day (different date), verify (different role)


@pytest.mark.asyncio
async def test_move_keeps_verified_in_same_week(monkeypatch):
    """Moving the completed step drags the verified step AND stamps it with the
    completed's cleaning week, so a legacy row with a mismatched/blank week can't
    split the set across weeks (which made the move look like it reverted)."""
    comp = {"Instance ID": "C1", "Cleaning Event ID": "E1", "Cleaning Role": "completed",
            "Date": "2027-01-02", "Cleaning Week": "2026-12-28",
            "Cutoff At": "2027-01-03T01:30:00+08:00",
            "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    ver = {"Instance ID": "V1", "Cleaning Event ID": "E1", "Cleaning Role": "verified",
           "Date": "2027-01-03", "Cleaning Week": "",   # legacy: blank/mismatched
           "Cutoff At": "2027-01-03T16:00:00+08:00",
           "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    insts = {"C1": comp, "V1": ver}
    monkeypatch.setattr(ws.repo, "get_instance", lambda iid: insts.get(iid))
    monkeypatch.setattr(ws.repo, "all_instances", lambda: [comp, ver])
    updates = {}
    monkeypatch.setattr(ws.repo, "update_instance",
                        lambda iid, ch: updates.setdefault(iid, {}).update(ch))
    monkeypatch.setattr(ws.repo, "delete_instance", lambda iid: True)

    await ws.set_cleaning_occurrence("C1", new_date=date(2027, 1, 7))  # Sat -> Thu next
    assert updates["C1"]["Date"] == "2027-01-07"
    assert updates["V1"]["Date"] == "2027-01-08"             # verify follows +1
    assert updates["V1"]["Cleaning Week"] == "2026-12-28"    # re-synced to the pair


@pytest.mark.asyncio
async def test_save_collapses_unposted_duplicate_so_edit_sticks(monkeypatch):
    """Saving an occurrence deletes a stray UNPOSTED duplicate of the same slot, so
    the admin's edit can't be reverted by the duplicate on the next reload. A posted
    duplicate is left untouched."""
    edited = {"Instance ID": "C1", "Cleaning Event ID": "E1", "Cleaning Role": "completed",
              "Date": "2027-01-02", "Cleaning Week": "2026-12-28",
              "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    dup = {"Instance ID": "C1-dup", "Cleaning Event ID": "E1", "Cleaning Role": "completed",
           "Date": "2027-01-02", "Cleaning Week": "2026-12-28",
           "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    posted = {"Instance ID": "C1-posted", "Cleaning Event ID": "E1", "Cleaning Role": "completed",
              "Date": "2027-01-02", "Cleaning Week": "2026-12-28",
              "Group Message ID": "555", "Status": ws.repo.ST_PENDING}
    insts = {"C1": edited}
    monkeypatch.setattr(ws.repo, "get_instance", lambda iid: insts.get(iid))
    monkeypatch.setattr(ws.repo, "all_instances", lambda: [edited, dup, posted])
    monkeypatch.setattr(ws.repo, "update_instance", lambda iid, ch: True)
    monkeypatch.setattr(ws.staff_repo, "get_by_staff_id",
                        lambda s: _staff(s, 200, "Carol"))
    deleted = []
    monkeypatch.setattr(ws.repo, "delete_instance", lambda iid: deleted.append(iid) or True)

    await ws.set_cleaning_occurrence("C1", staff_ids=["S1"])
    assert deleted == ["C1-dup"]        # unposted duplicate removed
    assert "C1" not in deleted          # the edited row is kept
    assert "C1-posted" not in deleted   # a live posted card is never deleted


@pytest.mark.asyncio
async def test_occurrence_time_and_deadline(monkeypatch):
    """Per-week occurrence can set the post time and deadline; cutoff is recomputed
    on the occurrence's date."""
    comp = {"Instance ID": "C1", "Cleaning Event ID": "E1", "Cleaning Role": "completed",
            "Date": "2026-12-31", "Time": "11:00",
            "Cutoff At": "2026-12-31T13:00:00+08:00",
            "Group Message ID": "", "Status": ws.repo.ST_PENDING}
    monkeypatch.setattr(ws.repo, "get_instance", lambda iid: comp)
    monkeypatch.setattr(ws.repo, "all_instances", lambda: [comp])
    updates = {}
    monkeypatch.setattr(ws.repo, "update_instance",
                        lambda iid, ch: updates.setdefault(iid, {}).update(ch))

    await ws.set_cleaning_occurrence("C1", time="14:00", cutoff="16:00")
    assert updates["C1"]["Time"] == "14:00"
    assert updates["C1"]["Cutoff At"].startswith("2026-12-31T16:00")

    # A deadline earlier than the post time means after midnight (closing cleaning).
    updates.clear()
    await ws.set_cleaning_occurrence("C1", time="23:00", cutoff="01:30")
    assert updates["C1"]["Cutoff At"].startswith("2027-01-01T01:30")
