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
        d = defs.get(str(inst.get("Weekly ID")), {})
        times = [t.strip() for t in str(d.get("Reminder Times") or "").split(",") if t.strip()]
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
        if status == repo.ST_PENDING and str(inst.get("Doer Telegram User ID")) == tg:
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
        # Only the assigned doer (or admin) provides the completion photo.
        if not is_admin and str(inst.get("Doer Telegram User ID")) != str(by_tg_id):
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
        # Single-step: one photo completes it outright.
        repo.update_instance(instance_id, {
            "Doer Photo File ID": file_id,
            "Doer Submitted At": clock.iso(clock.now()),
            "Status": repo.ST_VERIFIED,
        })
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
