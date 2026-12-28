"""Weekly accountability checklists (Feature 3).

A weekly task is a single physical paper the DOER photographs when done, and a
different staffer (the next shift, or the OIC/admin) then photographs again after
writing their verification checks on it. Two accountable photos per occurrence.

Flow (all in the staff group, by photo — no Mini App):
  1. Task posts at its time → status Pending.
  2. DOER sends a photo (reply to the card, or just a photo when it's their only
     open item) → status "Doer Done".
  3. A DIFFERENT staffer (or the OIC/admin) sends a verification photo → status
     "Verified". Done.
If it isn't verified by the cutoff, it's flagged Missing and the OIC is alerted.
"""
from __future__ import annotations

import html as _html
import logging
from datetime import date, datetime, time as _time, timedelta

from app import clock, constants
from app.config import get_settings
from app.repositories import staff_repo, weekly_repo as repo
from app.repositories.base import as_bool
from app.telegram import messages, notify

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- helpers
def _mention(staff_id: str, name: str, tg_id) -> str:
    s = staff_repo.get_by_staff_id(staff_id) if staff_id else None
    uname = str((s or {}).get("Telegram Username") or "").lstrip("@")
    name = name or "staff"
    if uname:
        return f"@{uname}"
    if tg_id:
        return f'<a href="tg://user?id={tg_id}">{_html.escape(str(name))}</a>'
    return _html.escape(str(name))


def _doer_mention(inst: dict) -> str:
    return _mention(str(inst.get("Doer Staff ID") or ""),
                    str(inst.get("Doer Name") or ""),
                    inst.get("Doer Telegram User ID"))


def _assignee_staff_ids(inst: dict) -> list[str]:
    raw = str(inst.get("Assignee Staff IDs") or "")
    return [x.strip() for x in raw.split(",") if x.strip()]


def _assignee_tg_ids(inst: dict) -> list[str]:
    """All Telegram ids that may act on this occurrence (several cleaners can be
    tagged). Prefers the assigned Staff IDs and resolves their CURRENT Telegram id
    live, so a cleaner who links Telegram after being assigned still gets tagged /
    can submit. Falls back to stored Telegram ids, then the single Doer."""
    out = []
    for sid in _assignee_staff_ids(inst):
        s = staff_repo.get_by_staff_id(sid)
        if s and s.get("Telegram User ID"):
            out.append(str(s.get("Telegram User ID")))
    if out:
        return out
    raw = str(inst.get("Assignee Telegram IDs") or "")
    ids = [x.strip() for x in raw.split(",") if x.strip()]
    if not ids and str(inst.get("Doer Telegram User ID") or ""):
        ids = [str(inst.get("Doer Telegram User ID"))]
    return ids


def _assignees_mention(inst: dict) -> str:
    # Mention by Staff ID when present (shows the name even if the staffer hasn't
    # linked Telegram yet); otherwise fall back to the stored Telegram ids.
    sids = _assignee_staff_ids(inst)
    if sids:
        out = []
        for sid in sids:
            s = staff_repo.get_by_staff_id(sid)
            name = str((s or {}).get("Staff Name") or "")
            tg = str((s or {}).get("Telegram User ID") or "")
            uname = str((s or {}).get("Telegram Username") or "").lstrip("@")
            if uname:
                out.append(f"@{uname}")
            elif tg:
                out.append(f'<a href="tg://user?id={tg}">{_html.escape(name or "staff")}</a>')
            else:
                out.append(_html.escape(name or "staff"))
        return ", ".join(out)
    ids = _assignee_tg_ids(inst)
    if not ids:
        return _doer_mention(inst)
    out = []
    for tg in ids:
        s = staff_repo.get_by_telegram_id(tg)
        name = str((s or {}).get("Staff Name") or "")
        uname = str((s or {}).get("Telegram Username") or "").lstrip("@")
        out.append(f"@{uname}" if uname
                   else f'<a href="tg://user?id={tg}">{_html.escape(name or "staff")}</a>')
    return ", ".join(out)


def _cleaning_card(inst: dict, header: str | None = None) -> str:
    """Group card for a general-cleaning occurrence (completed- or verified-sheet).
    Single photo completes it; several cleaners may be tagged and any can submit."""
    status = str(inst.get("Status"))
    title = messages.esc(inst.get("Title"))
    when = _time12(inst.get("Time"))
    who = _assignees_mention(inst)
    is_verify = str(inst.get("Cleaning Role")) == "verified"
    if status == repo.ST_PENDING:
        if is_verify:
            head = header or "🔎 <b>GENERAL CLEANING — verify the sheet</b>"
            return (f"{head}\n\n<b>{title}</b>\n⏰ {messages.esc(when)}\n👤 {who}\n\n"
                    f"📸 {who}, check the cleaning was actually done, then reply to this "
                    f"message with a photo of the <b>verified</b> general cleaning sheet.")
        head = header or "🧹 <b>GENERAL CLEANING — completed sheet</b>"
        return (f"{head}\n\n<b>{title}</b>\n⏰ {messages.esc(when)}\n👤 {who}\n\n"
                f"📸 {who} — reply to this message with a photo of the <b>completed</b> "
                f"general cleaning sheet.")
    if status == repo.ST_VERIFIED:
        return (f"✅ <b>General cleaning — {title}</b>\n"
                f"👤 Submitted by: {messages.esc(inst.get('Doer Name'))}")
    if status == repo.ST_MISSING:
        return (f"🔴 <b>General cleaning MISSING — {title}</b>\n"
                f"Cutoff passed — not submitted.")
    return f"<b>{title}</b>"


def _requires_verify(inst: dict) -> bool:
    """Whether this instance is two-step (doer → a different person verifies).
    Single-step (one photo = done) is the default.

    The LIVE task definition is the source of truth, so switching a task to
    single-photo takes effect for this week's already-created occurrence too —
    not just future ones. Falls back to the value captured on the instance only
    if the definition is gone."""
    wid = str(inst.get("Weekly ID") or "")
    if wid:
        try:
            d = repo.get_def(wid)
        except Exception:
            d = None
        if d is not None:
            return as_bool(d.get("Requires Verification"))
    return as_bool(inst.get("Requires Verification"))


def _time12(t: str) -> str:
    try:
        hh, mm = (str(t).split(":") + ["0"])[:2]
        return _time(int(hh), int(mm)).strftime("%I:%M %p").lstrip("0")
    except Exception:
        return str(t)


def _this_week_occurrence(weekday: str, ref: date) -> date | None:
    """The date of `weekday` (MON..SUN) within the Mon–Sun week containing ref."""
    try:
        idx = constants.WEEKDAYS.index(weekday.upper())
    except ValueError:
        return None
    monday = ref - timedelta(days=ref.weekday())
    return monday + timedelta(days=idx)


def _suppressed(inst) -> bool:
    """Whether this instance must NOT fire today. Accepts an instance dict (so it
    can check the admin's per-day Feed on/off switch) or a bare date string.

    Suppressed when the shop is CLOSED that day (no notifications at all), when
    the day is an optional half-day (Shift B — the General Cleaning / weekly
    checklists aren't scheduled), or the admin turned this exact checklist OFF for
    the day from the Feed."""
    from app.repositories import schedule_repo, skip_repo
    date_iso = inst.get("Date") if isinstance(inst, dict) else inst
    try:
        d = clock.parse_date(str(date_iso))
    except Exception:
        return False
    try:
        if schedule_repo.is_shift_b(d):
            return True
    except Exception:
        pass
    try:
        if str(schedule_repo.resolve(d).get("status")) == constants.DAY_CLOSED:
            return True
    except Exception:
        pass
    if isinstance(inst, dict):
        return skip_repo.is_skipped(d, "weekly", str(inst.get("Instance ID") or ""))
    return False


def _cutoff_at(occ: date, time_str: str, cutoff_str: str) -> str:
    """ISO cutoff datetime. If the cutoff time is at/earlier than the task time,
    it means after midnight (e.g. a 23:00 task with a 01:00 cutoff)."""
    try:
        start = clock.combine(occ, clock.parse_time(time_str or "23:59"))
        cut = clock.combine(occ, clock.parse_time(cutoff_str or "23:59"))
        if cut <= start:
            cut += timedelta(days=1)
        return clock.iso(cut)
    except Exception:
        return clock.iso(clock.combine(occ, _time(23, 59)))


# ---------------------------------------------------------------- generation
def _occurrence_for(d_def: dict, ref: date) -> date | None:
    """The date this week's occurrence of a weekly task falls on. A General
    Cleaning task follows the per-week General Cleaning day override (if set for
    this week); every other task uses its fixed weekday."""
    if as_bool(d_def.get("General Cleaning")):
        try:
            from app.repositories import cleaning_repo
            override = cleaning_repo.get_for_week(ref)
            if override:
                return override
        except Exception:
            pass
    return _this_week_occurrence(str(d_def.get("Weekday") or ""), ref)


def _week_dates(ref: date) -> tuple[date, set]:
    monday = ref - timedelta(days=ref.weekday())
    return monday, {(monday + timedelta(days=i)).isoformat() for i in range(7)}


def _dedupe_cleaning(event_id: str, role: str, week: str) -> dict | None:
    """Collapse duplicate occurrences for (event, role, week) to a single row.
    Keeps the best one — a posted/finished row wins over a bare pending one —
    and deletes the rest. Returns the survivor (or None)."""
    rows = repo.cleaning_instances_for_week(event_id, role, week)
    if not rows:
        return None
    def _score(r):
        posted = 1 if str(r.get("Group Message ID")) else 0
        done = 1 if str(r.get("Status")) != repo.ST_PENDING else 0
        assigned = 1 if str(r.get("Assignee Staff IDs") or r.get("Assignee Telegram IDs") or "") else 0
        return (done, posted, assigned, str(r.get("Updated At") or ""))
    rows.sort(key=_score, reverse=True)
    survivor = rows[0]
    for extra in rows[1:]:
        repo.delete_instance(str(extra.get("Instance ID")))
    # Backfill the week marker on the survivor if it's a legacy row.
    if not str(survivor.get("Cleaning Week") or ""):
        repo.update_instance(str(survivor.get("Instance ID")), {"Cleaning Week": week})
    return survivor


def ensure_cleaning_instances(ref: date) -> None:
    """Generate this week's General Cleaning occurrences from the official cleaning
    schedule: a 'completed sheet' occurrence (the cleaners, on the clean weekday)
    and a 'verified sheet' occurrence (the verifier, the next day). Skips creating
    one whose window already closed. Idempotent per (event, role, cleaning week) —
    the week marker is stable even after a date is moved, so no duplicates form."""
    from app.repositories import cleaning_schedule_repo as cs
    now = clock.now()
    monday, week_dates = _week_dates(ref)
    week = monday.isoformat()
    WD = constants.WEEKDAYS

    def _staff_tg(ids):
        # Return (staff, telegram_id) for assignees that have linked Telegram.
        out = []
        for sid in ids:
            s = staff_repo.get_by_staff_id(sid)
            if s and s.get("Telegram User ID"):
                out.append((s, str(s.get("Telegram User ID"))))
        return out

    for ev in cs.active_events():
        eid = str(ev["Event ID"])
        label = str(ev.get("Label") or "General cleaning")
        clean_wd = str(ev.get("Clean Weekday") or "").upper()
        if clean_wd not in WD:
            continue
        clean_date = monday + timedelta(days=WD.index(clean_wd))
        verify_date = clean_date + timedelta(days=1)

        # Completed-sheet occurrence (the cleaners). Persist assignees by Staff ID
        # so assignment sticks even before a cleaner has linked Telegram.
        if not _dedupe_cleaning(eid, "completed", week):
            cleaner_sids = [s for s in cs.cleaner_ids(ev) if s]
            cleaners = _staff_tg(cleaner_sids)
            cutoff_iso = _cutoff_at(clean_date, str(ev.get("Clean Time") or ""),
                                    str(ev.get("Clean Cutoff") or ""))
            cut = clock.from_iso(cutoff_iso)
            if not (cut and cut < now):
                primary = staff_repo.get_by_staff_id(cleaner_sids[0]) if cleaner_sids else None
                repo.add_instance(
                    weekly_id="", title=f"{label} — completed sheet",
                    date_iso=clean_date.isoformat(), weekday=clean_wd, doer=primary,
                    time=str(ev.get("Clean Time") or ""), cutoff_at=cutoff_iso,
                    assignee_tg_ids=[tg for _s, tg in cleaners],
                    assignee_staff_ids=cleaner_sids,
                    reminder_times=str(ev.get("Clean Reminder Times") or ""),
                    cleaning_event_id=eid, cleaning_role="completed", cleaning_week=week)

        # Verified-sheet occurrence (one verifier, the next day).
        if not _dedupe_cleaning(eid, "verified", week):
            vfy_sids = [str(ev.get("Verifier Staff ID"))] if ev.get("Verifier Staff ID") else []
            vfy = _staff_tg(vfy_sids)
            cutoff_iso = _cutoff_at(verify_date, str(ev.get("Verify Time") or ""),
                                    str(ev.get("Verify Cutoff") or ""))
            cut = clock.from_iso(cutoff_iso)
            if not (cut and cut < now):
                primary = staff_repo.get_by_staff_id(vfy_sids[0]) if vfy_sids else None
                repo.add_instance(
                    weekly_id="", title=f"{label} — verified sheet",
                    date_iso=verify_date.isoformat(),
                    weekday=verify_date.strftime("%a").upper(), doer=primary,
                    time=str(ev.get("Verify Time") or ""), cutoff_at=cutoff_iso,
                    assignee_tg_ids=[tg for _s, tg in vfy],
                    assignee_staff_ids=vfy_sids,
                    reminder_times=str(ev.get("Verify Reminder Times") or ""),
                    cleaning_event_id=eid, cleaning_role="verified", cleaning_week=week)


async def set_cleaning_occurrence(instance_id: str, new_date: date | None = None,
                                  staff_ids: list | None = None,
                                  time: str | None = None,
                                  cutoff: str | None = None) -> None:
    """Per-week override for a cleaning occurrence: change its date, the assigned
    staff, the post time and/or the deadline (cutoff). Moving the COMPLETED
    occurrence also moves its linked VERIFIED occurrence to the next day. The
    cutoff follows a date move, or is recomputed when time/cutoff is set; a
    posted-but-pending card is refreshed."""
    inst = repo.get_instance(instance_id)
    if not inst:
        return
    changes: dict = {}
    # Pin the cleaning week (from the CURRENT date) before any move, so a legacy
    # row without one doesn't drift to a new week and get regenerated.
    if str(inst.get("Cleaning Event ID")) and not str(inst.get("Cleaning Week") or ""):
        try:
            d0 = clock.parse_date(str(inst.get("Date")))
            changes["Cleaning Week"] = (d0 - timedelta(days=d0.weekday())).isoformat()
        except Exception:
            pass
    if staff_ids is not None:
        staffs = [staff_repo.get_by_staff_id(s) for s in staff_ids]
        staffs = [s for s in staffs if s]
        tg = [str(s.get("Telegram User ID")) for s in staffs if s.get("Telegram User ID")]
        primary = staffs[0] if staffs else None
        changes.update({
            "Assignee Staff IDs": ",".join(str(s.get("Staff ID", "")) for s in staffs),
            "Assignee Telegram IDs": ",".join(tg),
            "Doer Staff ID": str((primary or {}).get("Staff ID", "")),
            "Doer Name": str((primary or {}).get("Staff Name", "")),
            "Doer Telegram User ID": str((primary or {}).get("Telegram User ID", "")),
        })
    if time is not None:
        changes["Time"] = time
    if new_date is not None:
        try:
            old_date = clock.parse_date(str(inst.get("Date")))
            delta = (new_date - old_date).days
        except Exception:
            delta = 0
        changes["Date"] = new_date.isoformat()
        changes["Weekday"] = new_date.strftime("%a").upper()
        old_cut = clock.from_iso(str(inst.get("Cutoff At") or ""))
        if old_cut and delta:
            changes["Cutoff At"] = clock.iso(old_cut + timedelta(days=delta))
    # Recompute the cutoff from the effective date/time whenever time or deadline
    # is set (overrides the date-shift above).
    if time is not None or cutoff is not None:
        try:
            eff_date = new_date or clock.parse_date(str(inst.get("Date")))
            eff_time = time if time is not None else str(inst.get("Time") or "")
            if cutoff is not None:
                cut_tod = cutoff
            else:
                old_cut = clock.from_iso(str(inst.get("Cutoff At") or ""))
                cut_tod = old_cut.strftime("%H:%M") if old_cut else ""
            if cut_tod:
                changes["Cutoff At"] = _cutoff_at(eff_date, eff_time, cut_tod)
        except Exception:
            pass
    if new_date is not None:
        # Moving the completed step drags its verified step to the next day. Keep
        # the pair in the SAME cleaning week: on older rows the two can carry
        # different (or missing) week stamps, which splits the set across weeks —
        # so the move looks like it reverted and the scheduler spawns a blank
        # duplicate. Match the verified by the completed's week, and stamp it.
        if str(inst.get("Cleaning Role")) == "completed":
            eid = str(inst.get("Cleaning Event ID"))
            wk_c = str(changes.get("Cleaning Week") or inst.get("Cleaning Week") or "")
            if not wk_c:
                try:
                    d0 = clock.parse_date(str(inst.get("Date")))
                    wk_c = (d0 - timedelta(days=d0.weekday())).isoformat()
                except Exception:
                    wk_c = ""

            def _pending_verified(r):
                return (str(r.get("Cleaning Event ID")) == eid
                        and str(r.get("Cleaning Role")) == "verified"
                        and str(r.get("Status")) == repo.ST_PENDING
                        and not str(r.get("Group Message ID") or ""))

            vrow = None
            if wk_c:
                vrow = next((r for r in repo.cleaning_instances_for_week(eid, "verified", wk_c)
                             if _pending_verified(r)), None)
            if vrow is None:  # legacy: no week match — take any pending verified
                vrow = next((r for r in repo.all_instances() if _pending_verified(r)), None)
            if vrow is not None:
                vnew = new_date + timedelta(days=1)
                vchanges = {"Date": vnew.isoformat(),
                            "Weekday": vnew.strftime("%a").upper()}
                if wk_c:
                    vchanges["Cleaning Week"] = wk_c  # keep the pair together
                try:
                    vdelta = (vnew - clock.parse_date(str(vrow.get("Date")))).days
                    vcut = clock.from_iso(str(vrow.get("Cutoff At") or ""))
                    if vcut and vdelta:
                        vchanges["Cutoff At"] = clock.iso(vcut + timedelta(days=vdelta))
                except Exception:
                    pass
                repo.update_instance(str(vrow["Instance ID"]), vchanges)
    repo.update_instance(instance_id, changes)
    # Make this just-saved occurrence the single canonical row for its slot. A stray
    # UNPOSTED duplicate (same event + role + cleaning week, left behind by an older
    # generation) would otherwise survive the next dedupe pass and overwrite the
    # card the admin sees — making the edit look like it reverted. Delete those
    # here; never touch a row already posted to Telegram.
    eid = str(inst.get("Cleaning Event ID") or "")
    role = str(inst.get("Cleaning Role") or "")
    if eid and role:
        wk = str(changes.get("Cleaning Week") or inst.get("Cleaning Week") or "")
        if not wk:
            try:
                d0 = clock.parse_date(str(changes.get("Date") or inst.get("Date")))
                wk = (d0 - timedelta(days=d0.weekday())).isoformat()
            except Exception:
                wk = ""
        if wk:
            for r in repo.cleaning_instances_for_week(eid, role, wk):
                rid = str(r.get("Instance ID") or "")
                if rid and rid != str(instance_id) and not str(r.get("Group Message ID")):
                    repo.delete_instance(rid)
    if str(inst.get("Group Message ID")) and str(inst.get("Status")) == repo.ST_PENDING:
        await _refresh_card(instance_id)


def retire_orphaned_weekly_instances() -> int:
    """Delete pending, un-posted weekly occurrences whose task has been deleted
    (its definition is no longer active). Deleting a weekly task only stops future
    generation, so without this the occurrences it already created linger in the
    admin view AND still post to staff. Already-posted or finished rows, and
    General Cleaning occurrences (no Weekly ID), are left alone. Returns count."""
    active = {str(d.get("Weekly ID")) for d in repo.active_defs()}
    deleted = 0
    for r in repo.all_instances():
        wid = str(r.get("Weekly ID") or "")
        if not wid or wid in active:
            continue  # a General Cleaning occurrence, or a live task's occurrence
        if str(r.get("Group Message ID")):
            continue  # already posted to the group — leave it as a record
        if str(r.get("Status")) != repo.ST_PENDING:
            continue  # already finished/missed — a record
        try:
            repo.delete_instance(str(r.get("Instance ID")))
            deleted += 1
        except Exception:
            pass
    return deleted


def _is_cleaning_row(r: dict) -> bool:
    role = str(r.get("Cleaning Role") or "")
    if role in ("completed", "verified"):
        return True
    t = str(r.get("Title") or "").strip()
    return t.endswith("— completed sheet") or t.endswith("— verified sheet")


def collapse_cleaning_duplicates() -> int:
    """Keep a single cleaning card per (role, calendar date). Earlier versions
    generated General Cleaning occurrences under changing labels, times and week
    stamps, so several rows can describe the SAME real cleaning — they pile up as
    repeated Feed reminders. Collapse the UNPOSTED, still-pending ones to the best
    row per (role, date); anything already posted to the group, or finished/missed,
    is never touched. Returns how many rows were deleted."""
    from app.repositories import cleaning_schedule_repo as cs
    active = {str(e.get("Event ID")) for e in cs.active_events()}
    groups: dict = {}
    for r in repo.all_instances():
        if not _is_cleaning_row(r):
            continue
        if str(r.get("Group Message ID")):
            continue  # posted to the group — a live card, leave it
        if str(r.get("Status")) != repo.ST_PENDING:
            continue  # finished or missed — a record
        role = str(r.get("Cleaning Role") or "")
        if role not in ("completed", "verified"):
            role = "verified" if str(r.get("Title") or "").endswith("— verified sheet") else "completed"
        groups.setdefault((role, str(r.get("Date") or "")), []).append(r)

    def _score(r):
        ev_active = 1 if str(r.get("Cleaning Event ID") or "") in active else 0
        assigned = 1 if str(r.get("Assignee Staff IDs") or r.get("Assignee Telegram IDs") or "") else 0
        has_evt = 1 if str(r.get("Cleaning Event ID") or "") else 0
        return (ev_active, assigned, has_evt, str(r.get("Updated At") or ""))

    deleted = 0
    for rows in groups.values():
        if len(rows) < 2:
            continue
        rows.sort(key=_score, reverse=True)
        for extra in rows[1:]:
            try:
                repo.delete_instance(str(extra.get("Instance ID")))
                deleted += 1
            except Exception:
                pass
    return deleted


def ensure_instances(ref: date) -> None:
    """Make sure this week's occurrence row exists for every active weekly task,
    so the admin can override its doer any time during the week before it posts."""
    now = clock.now()
    for d in repo.active_defs():
        occ = _occurrence_for(d, ref)
        if not occ:
            continue
        if repo.instance_for(str(d["Weekly ID"]), occ.isoformat()):
            continue
        cutoff_iso = _cutoff_at(occ, str(d.get("Time") or ""), str(d.get("Cutoff Time") or ""))
        # Don't backfill an occurrence whose window ALREADY closed before this task
        # existed (e.g. a task created mid-week for an earlier weekday) — otherwise
        # it would be created and instantly flagged "missed".
        cut = clock.from_iso(cutoff_iso)
        if cut and cut < now:
            continue
        doer = None
        did = str(d.get("Default Doer Staff ID") or "")
        if did:
            doer = staff_repo.get_by_staff_id(did)
        repo.add_instance(
            weekly_id=str(d["Weekly ID"]), title=str(d.get("Title") or ""),
            date_iso=occ.isoformat(), weekday=occ.strftime("%a").upper(),
            doer=doer, time=str(d.get("Time") or ""), cutoff_at=cutoff_iso,
            requires_verification=as_bool(d.get("Requires Verification")),
        )


async def apply_cleaning_day(ref: date, new_date: date) -> dict:
    """Relocate this week's General Cleaning occurrence(s) to new_date after the
    admin sets the week's cleaning day. A pending, un-posted instance is moved;
    if none exists yet one is created; an already-posted/acted one is left alone
    (it can't be silently un-sent). Returns {moved, created, locked} titles."""
    monday = new_date - timedelta(days=new_date.weekday())
    week_dates = {(monday + timedelta(days=i)).isoformat() for i in range(7)}
    target = new_date.isoformat()
    now = clock.now()
    moved: list[str] = []
    created: list[str] = []
    locked: list[str] = []
    for d in repo.general_cleaning_defs():
        wid = str(d["Weekly ID"])
        existing = [r for r in repo.all_instances()
                    if str(r.get("Weekly ID")) == wid and str(r.get("Date")) in week_dates]
        if any(str(r.get("Date")) == target for r in existing):
            continue  # already on the chosen day
        cutoff_iso = _cutoff_at(new_date, str(d.get("Time") or ""), str(d.get("Cutoff Time") or ""))
        movable = next((r for r in existing
                        if str(r.get("Status")) == repo.ST_PENDING
                        and not str(r.get("Group Message ID"))), None)
        if movable:
            repo.update_instance(str(movable["Instance ID"]), {
                "Date": target, "Weekday": new_date.strftime("%a").upper(),
                "Cutoff At": cutoff_iso})
            moved.append(str(d.get("Title") or ""))
            continue
        if existing:
            locked.append(str(d.get("Title") or ""))  # posted/acted — leave it
            continue
        cut = clock.from_iso(cutoff_iso)
        if cut and cut < now:
            continue  # window already closed — don't create a would-be-missed row
        doer = None
        did = str(d.get("Default Doer Staff ID") or "")
        if did:
            doer = staff_repo.get_by_staff_id(did)
        repo.add_instance(
            weekly_id=wid, title=str(d.get("Title") or ""), date_iso=target,
            weekday=new_date.strftime("%a").upper(), doer=doer,
            time=str(d.get("Time") or ""), cutoff_at=cutoff_iso,
            requires_verification=as_bool(d.get("Requires Verification")))
        created.append(str(d.get("Title") or ""))
    return {"moved": moved, "created": created, "locked": locked}


# ------------------------------------------------------------------- card
def card(inst: dict, header: str | None = None) -> str:
    if str(inst.get("Cleaning Role")):
        return _cleaning_card(inst, header)
    status = str(inst.get("Status"))
    title = messages.esc(inst.get("Title"))
    when = _time12(inst.get("Time"))
    doer = _doer_mention(inst)
    two_step = _requires_verify(inst)
    if status == repo.ST_PENDING:
        head = header or "🧾 <b>WEEKLY CHECKLIST — due today</b>"
        if two_step:
            return (f"{head}\n\n<b>{title}</b>\n⏰ {messages.esc(when)}\n"
                    f"👤 Doer: {doer}\n\n"
                    f"📸 <b>Step 1 of 2:</b> {doer}, reply to this message with a photo of "
                    f"the completed paper checklist.")
        return (f"{head}\n\n<b>{title}</b>\n⏰ {messages.esc(when)}\n"
                f"👤 {doer}\n\n"
                f"📸 {doer}, reply to this message with a photo to complete it.")
    if status == repo.ST_DOER_DONE:
        return (f"🧾 <b>WEEKLY CHECKLIST — needs verifying</b>\n\n<b>{title}</b>\n"
                f"✅ Done by: {messages.esc(inst.get('Doer Name'))}\n\n"
                f"📸 <b>Step 2 of 2:</b> a <b>different</b> staffer (next shift) or the "
                f"OIC — write your checks on the paper, then reply here with a photo to "
                f"verify it.")
    if status == repo.ST_VERIFIED:
        if inst.get("Checker Name"):
            return (f"✅ <b>Weekly checklist verified — {title}</b>\n"
                    f"👤 Done by: {messages.esc(inst.get('Doer Name'))}\n"
                    f"🔎 Verified by: {messages.esc(inst.get('Checker Name'))}")
        return (f"✅ <b>Weekly checklist done — {title}</b>\n"
                f"👤 Submitted by: {messages.esc(inst.get('Doer Name'))}")
    if status == repo.ST_MISSING:
        done = inst.get("Doer Name")
        state = (f"done by {messages.esc(done)}, not yet verified" if done
                 else "not done")
        return (f"🔴 <b>Weekly checklist MISSING — {title}</b>\n"
                f"Cutoff passed — {state}.")
    return f"<b>{title}</b>"


async def post_card(inst: dict, header: str | None = None) -> None:
    sent = await notify.send_message(get_settings().staff_group_chat_id,
                                     card(inst, header))
    if sent:
        repo.update_instance(inst["Instance ID"], {"Group Message ID": str(sent.message_id)})


async def _refresh_card(instance_id: str) -> None:
    inst = repo.get_instance(instance_id)
    gid = inst and inst.get("Group Message ID")
    if not gid:
        return
    try:
        await notify.edit_message(get_settings().staff_group_chat_id, int(gid), card(inst))
    except Exception:
        pass


# ------------------------------------------------------------- scheduling
def due_to_post(now: datetime) -> list[dict]:
    """Pending instances whose window is OPEN (start time reached, cutoff not yet)
    and that haven't been posted. Window-based so a task that runs past midnight
    (start Sat 23:00, cutoff Sun 01:30) still posts after midnight."""
    out = []
    for inst in repo.open_instances():
        if str(inst.get("Status")) != repo.ST_PENDING:
            continue
        if str(inst.get("Group Message ID")):
            continue
        if _suppressed(inst):
            continue  # Shift B half-day — no weekly checklists
        try:
            start = clock.combine(clock.parse_date(str(inst.get("Date"))),
                                  clock.parse_time(str(inst.get("Time") or "00:00")))
        except Exception:
            continue
        cutoff = clock.from_iso(str(inst.get("Cutoff At") or ""))
        if now >= start and (cutoff is None or now < cutoff):
            out.append(inst)
    return out


def reminders_due(now: datetime) -> list[dict]:
    """Reminder events for posted-but-unfinished instances, one marker key each."""
    out: list[dict] = []
    defs = {str(d["Weekly ID"]): d for d in repo.all_defs()}
    for inst in repo.open_instances():
        if not str(inst.get("Group Message ID")):
            continue  # not posted yet
        if _suppressed(inst):
            continue  # Shift B half-day — no weekly reminders
        # Cleaning occurrences carry their own reminder times on the instance;
        # classic weekly tasks read them from their definition.
        raw_times = str(inst.get("Reminder Times") or "") \
            or str(defs.get(str(inst.get("Weekly ID")), {}).get("Reminder Times") or "")
        times = [t.strip() for t in raw_times.split(",") if t.strip()]
        iid = str(inst.get("Instance ID"))
        for t in times:
            try:
                target = clock.combine(now.date(), clock.parse_time(t))
            except Exception:
                continue
            if target <= now < target + timedelta(minutes=2):
                out.append({"inst": inst, "key": f"wk_rem::{iid}::{now.date().isoformat()}::{t}"})
    return out


async def reconcile_single_step() -> None:
    """Heal any instance stuck at 'needs verifying' whose task is now SINGLE-step
    (one photo = done) — e.g. an in-flight two-step card left over when the task
    was switched to single-photo. Marks it done and refreshes the group card, so
    the already-posted 'Step 2: reply to verify' message updates itself."""
    for inst in repo.open_instances():
        if str(inst.get("Status")) == repo.ST_DOER_DONE and not _requires_verify(inst):
            repo.update_instance(inst["Instance ID"], {"Status": repo.ST_VERIFIED})
            await _refresh_card(inst["Instance ID"])


async def cutoff_if_due(now: datetime) -> list[dict]:
    """Flag any open instance whose cutoff has passed as Missing + alert the OIC."""
    flagged = []
    for inst in repo.open_instances():
        cut = clock.from_iso(str(inst.get("Cutoff At") or ""))
        if not cut or now < cut:
            continue
        if _suppressed(inst):
            continue  # Shift B half-day — never posted, so never "missed"
        # Safety net: a SINGLE-photo task whose doer already submitted is DONE —
        # never flag it "not verified" (verification isn't required anymore).
        if str(inst.get("Status")) == repo.ST_DOER_DONE and not _requires_verify(inst):
            repo.update_instance(inst["Instance ID"], {"Status": repo.ST_VERIFIED})
            await _refresh_card(inst["Instance ID"])
            continue
        repo.update_instance(inst["Instance ID"],
                             {"Status": repo.ST_MISSING, "Missing At Cutoff": True})
        await _refresh_card(inst["Instance ID"])
        # State of the miss (done-but-unverified vs not done at all).
        done = inst.get("Doer Name")
        state = (f"done by {messages.esc(done)} but NOT verified" if done
                 else "not done")
        # Announce to the staff GROUP so everyone sees it.
        await notify.send_message(
            get_settings().staff_group_chat_id,
            f"🔴 <b>Weekly checklist missed</b>\n\n<b>{messages.esc(inst.get('Title'))}</b> "
            f"({messages.esc(inst.get('Date'))}) was {state} by cutoff.")
        # Also alert the OIC/admin privately.
        target, _, _ = staff_repo.oversight_target(inst.get("Doer Telegram User ID"))
        await notify.send_message(
            target,
            f"🔴 <b>Weekly checklist missed</b>\n\n<b>{messages.esc(inst.get('Title'))}</b> "
            f"({messages.esc(inst.get('Date'))}) was {state} by cutoff.")
        flagged.append(inst)
    return flagged


# ------------------------------------------------------ photo matching + flow
def pending_for_staff(tg_id: int | str) -> list[dict]:
    """Posted instances this staffer can act on right now:
      * Pending   — they are the assigned doer.
      * Doer Done — they are NOT the doer (so they can verify)."""
    tg = str(tg_id)
    out = []
    for inst in repo.open_instances():
        if not str(inst.get("Group Message ID")):
            continue
        status = str(inst.get("Status"))
        if status == repo.ST_PENDING and tg in _assignee_tg_ids(inst):
            out.append(inst)
        elif status == repo.ST_DOER_DONE and str(inst.get("Doer Telegram User ID")) != tg:
            out.append(inst)
    return out


def find_by_message(message_id: int | str) -> dict | None:
    """Match a replied-to message to an open instance — its card or a reminder."""
    mid = str(message_id)
    for inst in repo.open_instances():
        if str(inst.get("Group Message ID")) == mid:
            return inst
    from app.repositories import reminder_repo
    iid = reminder_repo.task_for_message(message_id)
    if iid:
        inst = repo.get_instance(iid)
        if inst and str(inst.get("Status")) in repo.OPEN_STATES:
            return inst
    return None


async def attach_photo(instance_id: str, by_tg_id: int, file_id: str) -> tuple[bool, str]:
    """Advance the two-step flow with a group photo. Returns (handled, reply)."""
    inst = repo.get_instance(instance_id)
    if not inst or str(inst.get("Status")) not in repo.OPEN_STATES:
        return False, ""
    is_admin = staff_repo.is_admin(by_tg_id)
    sender = staff_repo.get_by_telegram_id(by_tg_id)
    sender_name = str((sender or {}).get("Staff Name") or "")
    status = str(inst.get("Status"))

    if status == repo.ST_PENDING:
        # Any tagged assignee (or admin) can provide the completion photo. For a
        # classic single-doer task this is just the doer; for general cleaning it's
        # any of the cleaners.
        if not is_admin and str(by_tg_id) not in _assignee_tg_ids(inst):
            return False, ""
        if _requires_verify(inst):
            # Two-step: doer done, now awaits a different person's verification.
            repo.update_instance(instance_id, {
                "Doer Photo File ID": file_id,
                "Doer Submitted At": clock.iso(clock.now()),
                "Status": repo.ST_DOER_DONE,
            })
            await _refresh_card(instance_id)
            # Actively notify the OIC/admin that it needs verifying (the group card
            # edit alone is silent).
            try:
                target, _, _ = staff_repo.oversight_target(inst.get("Doer Telegram User ID"))
                await notify.send_message(
                    target,
                    f"📸 <b>{messages.esc(inst.get('Doer Name'))}</b> submitted the weekly "
                    f"checklist <b>{messages.esc(inst.get('Title'))}</b> and it needs "
                    f"verifying.\n\n👉 Check the paper, then reply to the group card with a "
                    f"photo of your checks (or have the next shift do it).")
            except Exception:
                log.exception("verify-needed notice failed for %s", instance_id)
            return True, ("📸 Step 1 done — logged as completed. Now a <b>different</b> staffer "
                          "(or the OIC) must verify it with a photo of their checks.")
        # Single-step: one photo completes it outright. Record WHO actually
        # submitted (for multi-cleaner tasks it may not be the primary doer).
        done = {"Doer Photo File ID": file_id,
                "Doer Submitted At": clock.iso(clock.now()),
                "Status": repo.ST_VERIFIED}
        if sender and str(by_tg_id) != str(inst.get("Doer Telegram User ID") or ""):
            done.update({"Doer Staff ID": str(sender.get("Staff ID", "")),
                         "Doer Name": sender_name,
                         "Doer Telegram User ID": str(by_tg_id)})
        repo.update_instance(instance_id, done)
        await _refresh_card(instance_id)
        return True, "✅ Done — logged as completed. Thank you!"

    # status == ST_DOER_DONE → verification step.
    # The verifier must be someone OTHER than the doer (that's the accountability).
    if str(inst.get("Doer Telegram User ID")) == str(by_tg_id) and not is_admin:
        return True, ("🙅 You completed this one — someone else (the next shift or the OIC) "
                      "needs to verify it.")
    repo.update_instance(instance_id, {
        "Checker Staff ID": str((sender or {}).get("Staff ID", "")),
        "Checker Name": sender_name or "OIC/Admin",
        "Checker Telegram User ID": str(by_tg_id),
        "Checker Photo File ID": file_id,
        "Checker Verified At": clock.iso(clock.now()),
        "Status": repo.ST_VERIFIED,
    })
    await _refresh_card(instance_id)
    return True, "✅ Verified — this weekly checklist is now fully accountable. Thank you!"


# --------------------------------------------------------- weekly report
def week_summary_lines(start: date, end: date) -> list[str]:
    """Accountability lines for the weekly report, covering start..end inclusive."""
    e = messages.esc
    rows = []
    d = start
    while d <= end:
        rows += repo.instances_for_date(d.isoformat())
        d += timedelta(days=1)
    lines = ["<b>Weekly Checklists</b>"]
    if not rows:
        lines.append("No weekly checklists scheduled this week.")
        return lines
    for r in sorted(rows, key=lambda r: (str(r.get("Date")), str(r.get("Time")))):
        status = str(r.get("Status"))
        icon = {"Verified": "✅", "Doer Done": "🟠", "Pending": "🟡",
                "Missing": "🔴"}.get(status, "•")
        when = clock.fmt_date(clock.parse_date(str(r.get("Date"))))
        detail = ""
        if status == repo.ST_VERIFIED:
            detail = f" — done by {e(r.get('Doer Name'))}, verified by {e(r.get('Checker Name'))}"
        elif status == repo.ST_DOER_DONE:
            detail = f" — done by {e(r.get('Doer Name'))}, NOT verified"
        elif status == repo.ST_MISSING:
            detail = (f" — done by {e(r.get('Doer Name'))}, not verified"
                      if r.get("Doer Name") else " — not done")
        lines.append(f"{icon} {e(r.get('Title'))} ({e(when)}){detail}")
    return lines
