"""
Mini App JSON API — staff checklist, OIC recovery, and admin pages.

All routes require a valid Telegram initData header (see deps.current_caller).
File uploads are validated for type + size (spec section 45).
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from app import clock, constants
from app.config import get_settings
from app.telegram import messages, notify
from app.repositories import (
    checklist_repo,
    evidence_repo,
    schedule_repo,
    shift_reminder_repo,
    staff_repo,
    task_repo,
    timing_repo,
    weekly_repo,
)
from app.repositories.base import as_bool
from app.repositories.misc_repo import recovery, reviews, settings_store
from app.services import (
    announcement_service,
    evidence_service,
    recovery_service,
    report_service,
    submission_service,
    summary_service,
    task_service,
)
from app.web.deps import Caller, current_caller

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

_MAX_UPLOAD = 12 * 1024 * 1024  # 12 MB
_ALLOWED_MIME_PREFIX = ("image/",)


async def _read_upload(file: UploadFile) -> bytes:
    if not file.content_type or not file.content_type.startswith(_ALLOWED_MIME_PREFIX):
        raise HTTPException(400, "Only image uploads are allowed.")
    data = await file.read()
    if len(data) > _MAX_UPLOAD:
        raise HTTPException(400, "File too large (max 12 MB).")
    if not data:
        raise HTTPException(400, "Empty file.")
    return data


# ============================================================= STAFF: task
@router.get("/task/by-token/{token}")
async def get_task(token: str, caller: Caller = Depends(current_caller)):
    task = submission_service.task_from_token(token)
    try:
        task = submission_service.authorize_open(task, caller.tg_id)
    except submission_service.AuthError as e:
        raise HTTPException(403, e.message)
    await submission_service.mark_started(task)
    return submission_service.build_payload(task, caller.tg_id)


@router.get("/task/{task_id}")
async def get_task_by_id(task_id: str, caller: Caller = Depends(current_caller)):
    """Open a checklist by Task ID (used by the group button + /mytask).

    Authorised purely by validated initData: only the assignee or admin passes.
    """
    task = task_repo.get(task_id)
    try:
        task = submission_service.authorize_open(task, caller.tg_id)
    except submission_service.AuthError as e:
        raise HTTPException(403, e.message)
    await submission_service.mark_started(task)
    return submission_service.build_payload(task, caller.tg_id)


@router.post("/task/{task_id}/text")
async def save_text(task_id: str, payload: dict, caller: Caller = Depends(current_caller)):
    task = task_repo.get(task_id)
    try:
        submission_service.authorize_open(task, caller.tg_id)
    except submission_service.AuthError as e:
        raise HTTPException(403, e.message)
    item = task_repo.get_item(payload["task_item_id"])
    if not item or item["Task ID"] != task_id:
        raise HTTPException(404, "Item not found.")
    response = str(payload.get("response", "")).strip()
    # Number-entry range alert (spec section 33).
    if item.get("Item Type") == constants.ITEM_NUMBER:
        tmpl = checklist_repo.get(str(item.get("Template Item ID"))) or {}
        _check_range(response, tmpl)
    submission_service.save_text_response(item["Task Item ID"], response)
    return {"ok": True}


def _check_range(value: str, tmpl: dict) -> None:
    try:
        num = float(value)
    except ValueError:
        raise HTTPException(400, "Please enter a number.")
    lo, hi = tmpl.get("Minimum Value"), tmpl.get("Maximum Value")
    if lo not in ("", None) and num < float(lo):
        raise HTTPException(400, f"Value below minimum ({lo}).")
    if hi not in ("", None) and num > float(hi):
        raise HTTPException(400, f"Value above maximum ({hi}).")


@router.post("/task/{task_id}/upload")
async def upload_proof(
    task_id: str,
    task_item_id: str = Form(...),
    capture_source: str = Form(constants.CAP_LIVE),
    file: UploadFile = File(...),
    caller: Caller = Depends(current_caller),
):
    task = task_repo.get(task_id)
    try:
        submission_service.authorize_open(task, caller.tg_id)
    except submission_service.AuthError as e:
        raise HTTPException(403, e.message)
    item = task_repo.get_item(task_item_id)
    if not item or item["Task ID"] != task_id:
        raise HTTPException(404, "Item not found.")

    data = await _read_upload(file)
    submitter = caller.staff or {"Telegram User ID": caller.tg_id}
    try:
        ev = evidence_service.process_and_store(
            task=task, task_item=item, data=data,
            filename=file.filename or "upload.jpg",
            mime_type=file.content_type or "image/jpeg",
            capture_source=capture_source,
            submitted_by=submitter,
            submitted_by_role=caller.role,
        )
    except Exception as e:  # surface a readable error instead of an opaque 500
        log.exception("Evidence upload failed for task %s", task_id)
        raise HTTPException(502, f"Could not save the image: {type(e).__name__}. Please try again.")
    task_repo.update_item(task_item_id, {
        "Completed": True, "Completed At": clock.iso(clock.now()),
        "Response": ev["Evidence ID"],
    })
    return {
        "ok": True,
        "evidence_id": ev["Evidence ID"],
        "metadata_result": ev["Metadata Result"],
        "possible_duplicate": as_bool(ev.get("Possible Duplicate")),
        "thumb_url": f"/api/evidence/{ev['Evidence ID']}/image",
    }


@router.post("/task/{task_id}/submit")
async def submit_task(task_id: str, payload: dict, caller: Caller = Depends(current_caller)):
    task = task_repo.get(task_id)
    try:
        result = await submission_service.submit(
            task, caller.tg_id,
            completion_mode=payload.get("completion_mode", "all_complete"),
            issues=payload.get("issues", []),
            skipped_items=payload.get("skipped_items", []),
        )
    except submission_service.AuthError as e:
        raise HTTPException(400, e.message)
    return {"ok": True, "status": result.get("Original Submission Status"),
            "result": result.get("Checklist Result")}


# ========================================================== OIC RECOVERY
@router.get("/recovery/{task_id}")
async def recovery_view(task_id: str, caller: Caller = Depends(current_caller)):
    task = task_repo.get(task_id)
    if not task:
        raise HTTPException(404, "Task not found.")
    ok, msg = recovery_service.can_recover(task, caller.tg_id)
    if not ok:
        raise HTTPException(403, msg)
    return recovery_service.build_recovery_payload(task)


@router.post("/recovery/{task_id}/upload")
async def recovery_upload(
    task_id: str,
    task_item_id: str = Form(...),
    capture_source: str = Form(constants.CAP_GALLERY),
    file: UploadFile = File(...),
    caller: Caller = Depends(current_caller),
):
    task = task_repo.get(task_id)
    ok, msg = recovery_service.can_recover(task, caller.tg_id)
    if not ok:
        raise HTTPException(403, msg)
    item = task_repo.get_item(task_item_id)
    if not item or item["Task ID"] != task_id:
        raise HTTPException(404, "Item not found.")
    data = await _read_upload(file)
    evidence_service.process_and_store(
        task=task, task_item=item, data=data,
        filename=file.filename or "recovery.jpg",
        mime_type=file.content_type or "image/jpeg",
        capture_source=capture_source,
        submitted_by=caller.staff or {"Telegram User ID": caller.tg_id},
        submitted_by_role=caller.role,
        on_behalf_of_staff_id=str(task.get("Assigned Staff ID", "")),
    )
    recovery_service.mark_item_recovered(task_item_id)
    return {"ok": True}


@router.post("/recovery/{task_id}/submit")
async def recovery_submit(task_id: str, payload: dict, caller: Caller = Depends(current_caller)):
    task = task_repo.get(task_id)
    try:
        fresh = await recovery_service.submit_recovery(
            task, caller.tg_id,
            reason=payload.get("reason", ""), notes=payload.get("notes", ""),
        )
    except recovery_service.RecoveryError as e:
        raise HTTPException(400, e.message)
    await summary_service.send_recovery_update(clock.parse_date(str(task["Date"])), fresh)
    return {"ok": True}


# ================================================================= ADMIN
def _admin(caller: Caller) -> Caller:
    if not caller.is_admin:
        raise HTTPException(403, "Admin only.")
    return caller


def _schedule_editor(caller: Caller) -> Caller:
    """Admin OR the Store OIC — so the OIC can reassign the schedule when the
    admin is unavailable. Everything else stays admin-only."""
    if not (caller.is_admin or caller.is_oic):
        raise HTTPException(403, "Only the admin or Store OIC can edit the schedule.")
    return caller


@router.get("/me")
async def whoami(caller: Caller = Depends(current_caller)):
    """Lets the Admin Mini App adapt its tabs to the caller's role."""
    return {
        "role": caller.role,
        "is_admin": caller.is_admin,
        "is_oic": caller.is_oic,
        "name": (caller.staff or {}).get("Staff Name", ""),
    }


@router.get("/admin/today")
async def admin_today(date: Optional[str] = None, caller: Caller = Depends(current_caller)):
    _admin(caller)
    try:
        d = clock.parse_date(date) if date else clock.today()
    except Exception:
        d = clock.today()
    try:
        return _build_today(d)
    except Exception as e:
        # Never 500 the whole tab — surface the reason so the UI can show it.
        log.exception("admin_today failed for %s", date)
        return {"date": d.isoformat(), "day_status": "", "opener": "", "closer": "",
                "tasks": [], "recoveries": [],
                "error": f"{e.__class__.__name__}: {e}"}


def _build_today(d) -> dict:
    try:
        eff = schedule_repo.resolve(d)  # effective (explicit override, else official)
    except Exception:
        log.exception("admin_today: schedule resolve failed for %s", d)
        eff = {}
    try:
        rows = task_repo.for_date(d)
    except Exception:
        log.exception("admin_today: task list failed for %s", d)
        rows = []

    tasks = []
    for t in rows:
        # One bad/corrupted row (or evidence read) must never blank the whole tab.
        try:
            tid = str(t.get("Task ID"))
            try:
                ev = evidence_repo.for_task(tid)
            except Exception:
                ev = []
            try:
                missing = task_service.missing_items(tid)
            except Exception:
                missing = []
            tasks.append({
                "checklist_type": t.get("Checklist Type"),
                "assigned": t.get("Assigned Staff Name"),
                "status": t.get("Original Submission Status"),
                "result": t.get("Checklist Result"),
                "evidence": t.get("Evidence Status"),
                "resolution": t.get("Resolution Status"),
                "missing": missing,
                "task_id": t.get("Task ID"),
                "submitted": bool(t.get("Submitted At")),
                "closed": t.get("Original Submission Status") == constants.SUB_CLOSED,
                # Two-tier verification state + any photo flags, for the status line.
                "oic_verified_by": t.get("OIC Verified By") or "",
                "admin_verified_by": t.get("Admin Verified By") or "",
                "flag_blank": any(as_bool(e.get("Blank Photo")) for e in ev),
                "flag_duplicate": any(as_bool(e.get("Possible Duplicate")) for e in ev),
            })
        except Exception:
            log.exception("admin_today: skipping bad task row on %s", d)
            continue

    try:
        recoveries = recovery.for_date(d)
    except Exception:
        recoveries = []
    return {
        "date": d.isoformat(),
        "day_status": eff.get("status"),
        "opener": eff.get("opener_name"),
        "closer": eff.get("closer_name"),
        "tasks": tasks,
        "recoveries": recoveries,
    }


@router.get("/admin/timeline")
async def admin_timeline(date: Optional[str] = None, caller: Caller = Depends(current_caller)):
    """A single ordered feed of every group notification for the day — checklists,
    weekly tasks, shift reminders, recaps — with time, who's tagged, and whether
    it's already been delivered."""
    _admin(caller)
    from app.services import timeline_service, weekly_service
    try:  # clear stale duplicate cleaning cards so the feed shows one per cleaning
        weekly_service.retire_orphaned_weekly_instances()
        weekly_service.collapse_cleaning_duplicates()
    except Exception:
        pass
    try:
        d = clock.parse_date(date) if date else clock.today()
    except Exception:
        d = clock.today()
    try:
        eff = schedule_repo.resolve(d)
        return {
            "date": d.isoformat(),
            "shift_mode": eff.get("shift_mode"),
            "duty_start": eff.get("duty_start"),
            "day_closed": str(eff.get("status")) == constants.DAY_CLOSED,
            "events": timeline_service.build(d),
        }
    except Exception as e:
        log.exception("admin_timeline failed for %s", date)
        return {"date": d.isoformat(), "shift_mode": "", "duty_start": "",
                "day_closed": False, "events": [], "error": f"{e.__class__.__name__}: {e}"}


@router.post("/admin/timeline/announce")
async def admin_timeline_announce(payload: dict, caller: Caller = Depends(current_caller)):
    """Re-announce one notification from the feed to the staff group."""
    _admin(caller)
    from app.services import timeline_service
    d = clock.parse_date(payload["date"]) if payload.get("date") else clock.today()
    ok, msg = await timeline_service.announce(
        str(payload.get("kind", "")), str(payload.get("ref", "")), d)
    if not ok:
        raise HTTPException(400, msg)
    return {"ok": True, "message": msg}


@router.post("/admin/timeline/skip")
async def admin_timeline_skip(payload: dict, caller: Caller = Depends(current_caller)):
    """Turn one Feed notification ON/OFF for the viewed date only."""
    _admin(caller)
    from app.repositories import skip_repo
    d = clock.parse_date(payload["date"]) if payload.get("date") else clock.today()
    skip_repo.set_skip(
        d, str(payload.get("kind", "")), str(payload.get("ref", "")),
        bool(payload.get("skip")), by=str(caller.tg_id))
    return {"ok": True, "skipped": bool(payload.get("skip"))}


@router.post("/admin/timeline/reassign")
async def admin_timeline_reassign(payload: dict, caller: Caller = Depends(current_caller)):
    """Reassign one notification's tagged staff for the viewed date only.
    When it has already fired (announce=true), also re-post it to the group."""
    _admin(caller)
    from app.services import timeline_service
    d = clock.parse_date(payload["date"]) if payload.get("date") else clock.today()
    ok, msg = await timeline_service.reassign(
        str(payload.get("kind", "")), str(payload.get("ref", "")), d,
        str(payload.get("staff_id", "")), bool(payload.get("announce")))
    if not ok:
        raise HTTPException(400, msg)
    return {"ok": True, "message": msg}


@router.get("/admin/schedule")
async def admin_schedule(start: Optional[str] = None, caller: Caller = Depends(current_caller)):
    _schedule_editor(caller)  # admin or Store OIC
    s = clock.parse_date(start) if start else clock.today()
    return {"start": s.isoformat(), "rows": schedule_repo.week_rows(s, 7)}


@router.post("/admin/schedule")
async def admin_schedule_set(payload: dict, caller: Caller = Depends(current_caller)):
    _schedule_editor(caller)  # admin or Store OIC
    d = clock.parse_date(payload["date"])

    # Detect assignment changes against the EFFECTIVE assignment (explicit
    # override, else official template) so we only notify on a real change.
    old = schedule_repo.resolve(d)
    old_opener_id = str(old.get("opener_id") or "")
    old_closer_id = str(old.get("closer_id") or "")
    old_peak_id = str(old.get("peak_id") or "")
    new_opener_id = str(payload.get("opener_staff_id") or "")
    new_closer_id = str(payload.get("closer_staff_id") or "")
    new_peak_id = str(payload.get("closing_peak_staff_id") or "")

    # Upsert the schedule (this date only — never touches the official template).
    schedule_repo.upsert(
        d, status=payload.get("status"),
        opener_staff_id=payload.get("opener_staff_id"),
        closer_staff_id=payload.get("closer_staff_id"),
        closing_peak_staff_id=payload.get("closing_peak_staff_id"),
        shift_mode=payload.get("shift_mode"),
        duty_start=payload.get("duty_start"),
        notes=payload.get("notes"),
    )

    # Notify group if opener or closer changed.
    from app.services import task_service
    if old_opener_id != new_opener_id:
        await task_service.notify_assignment_change(
            d, "Opening", old_opener_id, new_opener_id)
    if old_closer_id != new_closer_id:
        await task_service.notify_assignment_change(
            d, "Closing", old_closer_id, new_closer_id)
    # Peak support change alone: repost the closing card so its peak line + who
    # can complete it update (no separate "reassignment" banner needed).
    elif old_peak_id != new_peak_id:
        await task_service.repost_checklist(d, constants.CHECK_CLOSING)

    return {"ok": True}


@router.get("/admin/official-schedule")
async def admin_official_schedule(caller: Caller = Depends(current_caller)):
    """The permanent weekday template (MON..SUN) that's followed automatically
    every week unless a specific date is overridden."""
    _admin(caller)  # admin only — the OIC changes specific dates, never the template
    official = schedule_repo.get_official()
    rows = []
    for wd in constants.WEEKDAYS:
        r = official.get(wd, {})
        rows.append({
            "weekday": wd,
            "opener_staff_id": str(r.get("Opener Staff ID") or ""),
            "opener_name": str(r.get("Opener Name") or ""),
            "closer_staff_id": str(r.get("Closer Staff ID") or ""),
            "closer_name": str(r.get("Closer Name") or ""),
            "closing_peak_staff_id": str(r.get("Closing Peak Staff ID") or ""),
            "closing_peak_name": str(r.get("Closing Peak Name") or ""),
        })
    return {"rows": rows}


@router.post("/admin/official-schedule")
async def admin_official_schedule_set(payload: dict, caller: Caller = Depends(current_caller)):
    """Save one weekday of the official template. Does NOT touch any dated row —
    future weeks follow it automatically; existing per-date overrides stand."""
    _admin(caller)  # admin only — the OIC must not change the standing template
    weekday = str(payload.get("weekday") or "").upper()
    if weekday not in constants.WEEKDAYS:
        raise HTTPException(400, "Invalid weekday.")
    schedule_repo.set_official(
        weekday,
        opener_staff_id=str(payload.get("opener_staff_id") or ""),
        closer_staff_id=str(payload.get("closer_staff_id") or ""),
        closing_peak_staff_id=str(payload.get("closing_peak_staff_id") or ""),
    )
    return {"ok": True}


@router.post("/admin/notify-assignment")
async def admin_notify_assignment(payload: dict, caller: Caller = Depends(current_caller)):
    """Manually send an assignment notification to the staff group.

    Useful if the admin changes the schedule and wants to notify staff
    immediately without waiting for the next automated message.
    """
    _schedule_editor(caller)  # admin or Store OIC
    d = clock.parse_date(payload["date"])

    from app.services import task_service
    # Use the EFFECTIVE schedule (dated override else official template) so this
    # works even on a day that just follows the template.
    eff = schedule_repo.resolve(d)
    shift_b = str(eff.get("shift_mode")) == constants.SHIFT_B
    opener_name = eff.get("opener_name") or "Unassigned"
    # On a Shift B half-day the opener also closes unless an explicit closer is set.
    if shift_b:
        closer_name = (eff.get("closer_name") if eff.get("explicit_closer_id")
                       else eff.get("opener_name")) or "Unassigned"
        peak_name = eff.get("peak_name") if eff.get("explicit_peak_id") else ""
    else:
        closer_name = eff.get("closer_name") or "Unassigned"
        peak_name = eff.get("peak_name") or ""

    # Send a schedule summary.
    msg = f"📋 <b>Schedule for {messages.esc(d.strftime('%b %d, %A'))}</b>\n\n"
    if shift_b:
        msg += f"🌓 <b>Shift B (half day)</b> — opens {messages.esc(eff.get('duty_start') or '16:00')}\n\n"
    msg += f"🌅 <b>Opening</b>: {messages.esc(opener_name)}\n"
    msg += f"🌙 <b>Closing</b>: {messages.esc(closer_name)}"
    if peak_name:
        msg += f"\n🤝 <b>Peak support</b> (tentative): {messages.esc(peak_name)} — may also complete the closing checklist"
    await notify.send_message(get_settings().staff_group_chat_id, msg)

    # Repost any already-released checklist for the current assignee, so the new
    # person gets a card with a working Open Checklist button.
    reposted = 0
    for ct in constants.CHECKLIST_TYPES:
        if await task_service.repost_checklist(d, ct):
            reposted += 1

    return {"ok": True, "notified": True, "checklists_reposted": reposted}


@router.get("/admin/reminders")
async def admin_reminders(caller: Caller = Depends(current_caller)):
    """Shift reminders (pure nudges) the admin manages."""
    _admin(caller)
    out = []
    for r in shift_reminder_repo.all_rows():
        out.append({
            "reminder_id": r.get("Reminder ID"),
            "title": r.get("Title"), "message": r.get("Message"),
            "days": shift_reminder_repo.parse_days(r.get("Days")),
            "slots": shift_reminder_repo.parse_slots(r.get("Slots")),
            "active": as_bool(r.get("Active")),
        })
    return {"reminders": out, "roles": list(shift_reminder_repo.ROLES),
            "weekdays": list(constants.WEEKDAYS)}


@router.post("/admin/reminders")
async def admin_reminders_save(payload: dict, caller: Caller = Depends(current_caller)):
    """Add / update / delete / toggle a shift reminder."""
    _admin(caller)
    action = payload.get("action", "add")
    rid = payload.get("reminder_id")
    if action == "delete":
        shift_reminder_repo.delete(rid)
        return {"ok": True}
    if action == "toggle":
        shift_reminder_repo.update(rid, {"Active": bool(payload.get("active"))})
        return {"ok": True}

    days = ",".join(payload.get("days") or [])
    slots = shift_reminder_repo.encode_slots(payload.get("slots") or [])
    if action == "update":
        changes = {
            "Title": payload.get("title", ""), "Message": payload.get("message", ""),
            "Days": days, "Slots": slots,
        }
        if "active" in payload:  # only change on/off when explicitly sent
            changes["Active"] = bool(payload["active"])
        shift_reminder_repo.update(rid, changes)
        return {"ok": True}
    shift_reminder_repo.add(
        title=payload.get("title", ""), message=payload.get("message", ""),
        days=days, slots=slots, active=bool(payload.get("active", True)),
        created_by=(caller.staff or {}).get("Staff Name", ""))
    return {"ok": True}


@router.post("/admin/task/{task_id}/reannounce")
async def admin_reannounce(task_id: str, caller: Caller = Depends(current_caller)):
    """Re-post a submitted checklist's completion message to the staff group."""
    _admin(caller)
    ok, msg = await submission_service.reannounce(task_id)
    if not ok:
        raise HTTPException(400, msg)
    return {"ok": True, "message": msg}


@router.post("/admin/task/{task_id}/nudge")
async def admin_nudge(task_id: str, caller: Caller = Depends(current_caller)):
    """Manually nudge the group about a still-pending checklist (before/after cutoff)."""
    _admin(caller)
    from app.services import ops_service
    ok, msg = await ops_service.nudge_group(task_id)
    if not ok:
        raise HTTPException(400, msg)
    return {"ok": True, "message": msg}


@router.post("/admin/task/{task_id}/review")
async def admin_task_review(task_id: str, caller: Caller = Depends(current_caller)):
    """Re-send a task's evidence + decision buttons to the admin (works for any
    past day), so the admin can approve / ask for re-upload / mark not done."""
    _admin(caller)
    task = task_repo.get(task_id)
    if not task or not task.get("Submitted At"):
        raise HTTPException(400, "That checklist hasn't been submitted yet.")
    await summary_service.send_admin_decision(task)
    return {"ok": True, "message": "Sent the evidence + decisions to your chat. ✅"}


@router.post("/admin/task/{task_id}/request-reupload")
async def admin_task_request_reupload(task_id: str, caller: Caller = Depends(current_caller)):
    """Post a tagged request to the group asking the assignee to re-post a clear
    photo (for a flagged/invalid submission on any day)."""
    _admin(caller)
    task = task_repo.get(task_id)
    if not task:
        raise HTTPException(404, "That checklist no longer exists.")
    await task_service.request_reupload_in_group(task)
    return {"ok": True, "message": "Asked the assignee in the group. 📸"}


@router.post("/admin/task/{task_id}/clear")
async def admin_clear_task(task_id: str, caller: Caller = Depends(current_caller)):
    """Force-close a checklist as 'Not Submitted' without opening the form.

    Writes clean values straight to the row, which also HEALS a damaged/mis-stored
    row (the aligned write overwrites any corrupted cells) and moves it to a
    terminal state so it stops erroring and leaves the scheduler's open set.
    """
    _admin(caller)
    task = task_repo.get(task_id)
    if not task:
        raise HTTPException(404, "That checklist no longer exists.")
    task_repo.update(task_id, {
        "Original Submission Status": constants.SUB_NOT_SUBMITTED,
        "Not Submitted At": clock.iso(clock.now()),
        "Submitted At": "",
        "Submitted By Name": "",
        "Checklist Result": "",
        "Evidence Status": constants.EV_MISSING,
        "Resolution Status": constants.RES_CLOSED_NO_RECOVERY,
    })
    return {"ok": True, "message": "Marked as Not Submitted and cleared. ✅"}


@router.get("/admin/weekly")
async def admin_weekly(caller: Caller = Depends(current_caller)):
    """Weekly accountability library + this week's occurrences (Feature 3)."""
    _admin(caller)
    defs = []
    for d in weekly_repo.all_defs():
        defs.append({
            "weekly_id": d.get("Weekly ID"),
            "title": d.get("Title"), "instructions": d.get("Instructions"),
            "weekday": d.get("Weekday"), "time": d.get("Time"),
            "reminder_times": d.get("Reminder Times"), "cutoff_time": d.get("Cutoff Time"),
            "default_doer_staff_id": str(d.get("Default Doer Staff ID") or ""),
            "default_doer_name": d.get("Default Doer Name"),
            "requires_verification": as_bool(d.get("Requires Verification")),
            "general_cleaning": as_bool(d.get("General Cleaning")),
            "active": as_bool(d.get("Active")),
        })
    # Clear out occurrences whose task was deleted, so they don't show (or post).
    try:
        from app.services import weekly_service
        weekly_service.retire_orphaned_weekly_instances()
    except Exception:
        pass
    # This week's instances (Mon–Sun), so the admin can override a week's doer.
    from datetime import timedelta
    today = clock.today()
    monday = today - timedelta(days=today.weekday())
    week_dates = {(monday + timedelta(days=i)).isoformat() for i in range(7)}
    insts = []
    for r in weekly_repo.all_instances():
        if str(r.get("Date")) not in week_dates:
            continue
        if weekly_repo.is_cleaning_occurrence(r):  # lives in the Cleaning tab
            continue
        insts.append({
            "instance_id": r.get("Instance ID"), "weekly_id": r.get("Weekly ID"),
            "title": r.get("Title"), "date": r.get("Date"), "weekday": r.get("Weekday"),
            "doer_staff_id": str(r.get("Doer Staff ID") or ""),
            "doer_name": r.get("Doer Name"), "status": r.get("Status"),
            "checker_name": r.get("Checker Name"),
        })
    insts.sort(key=lambda x: (str(x["date"]), str(x.get("title"))))
    return {"defs": defs, "instances": insts}


@router.post("/admin/weekly")
async def admin_weekly_save(payload: dict, caller: Caller = Depends(current_caller)):
    """Add / update / delete a weekly task definition."""
    _admin(caller)
    action = payload.get("action", "add")
    if action == "delete":
        weekly_repo.update_def(payload["weekly_id"], {"Active": False})
        return {"ok": True}

    doer = None
    did = str(payload.get("default_doer_staff_id") or "")
    if did:
        doer = staff_repo.get_by_staff_id(did)

    if action == "update":
        changes = {
            "Title": payload.get("title", ""),
            "Instructions": payload.get("instructions", ""),
            "Weekday": str(payload.get("weekday") or "").upper(),
            "Time": payload.get("time", ""),
            "Reminder Times": payload.get("reminder_times", ""),
            "Cutoff Time": payload.get("cutoff_time", ""),
            "Default Doer Staff ID": did,
            "Default Doer Name": (doer or {}).get("Staff Name", "") if doer else "",
            "Requires Verification": bool(payload.get("requires_verification")),
            "General Cleaning": bool(payload.get("general_cleaning")),
            "Active": True,
        }
        weekly_repo.update_def(payload["weekly_id"], changes)
        return {"ok": True}

    weekly_repo.add_def(
        title=payload.get("title", ""), instructions=payload.get("instructions", ""),
        weekday=str(payload.get("weekday") or "").upper(), time=payload.get("time", ""),
        reminder_times=payload.get("reminder_times", ""),
        cutoff_time=payload.get("cutoff_time", ""),
        default_doer=doer, requires_verification=bool(payload.get("requires_verification")),
        general_cleaning=bool(payload.get("general_cleaning")),
        created_by=(caller.staff or {}).get("Staff Name", ""))
    return {"ok": True}


@router.get("/admin/cleaning-day")
async def admin_cleaning_day(caller: Caller = Depends(current_caller)):
    """This week's General Cleaning day: the per-week override (if set) and the
    default(s) from the flagged weekly task(s)."""
    _admin(caller)
    from app.repositories import cleaning_repo
    from datetime import timedelta
    today = clock.today()
    monday = cleaning_repo.week_start(today)
    override = cleaning_repo.get_for_week(today)
    WD = list(constants.WEEKDAYS)
    defaults = []
    for d in weekly_repo.general_cleaning_defs():
        wd = str(d.get("Weekday") or "").upper()
        try:
            default_date = (monday + timedelta(days=WD.index(wd))).isoformat() if wd in WD else ""
        except Exception:
            default_date = ""
        defaults.append({"title": d.get("Title"), "weekday": wd, "default_date": default_date})
    return {
        "week_start": monday.isoformat(),
        "override_date": override.isoformat() if override else "",
        "tasks": defaults,
    }


@router.post("/admin/cleaning-day")
async def admin_cleaning_day_set(payload: dict, caller: Caller = Depends(current_caller)):
    """Set (or clear) this week's General Cleaning day and relocate this week's
    general-cleaning occurrence(s) to it."""
    _admin(caller)
    from app.repositories import cleaning_repo
    from app.services import weekly_service
    raw = str(payload.get("date") or "").strip()
    new_date = clock.parse_date(raw) if raw else None
    ref = new_date or clock.today()
    cleaning_repo.set_for_week(ref, new_date, by=str(caller.tg_id))
    result = {"moved": [], "created": [], "locked": []}
    if new_date:
        result = await weekly_service.apply_cleaning_day(ref, new_date)
    return {"ok": True, **result}


# ===================================================== GENERAL CLEANING (tab)
_CLEAN_STATUS = {"Verified": "✅ Done", "Pending": "🟡 Pending", "Missing": "🔴 Missing",
                 "Doer Done": "🟠 In progress"}


@router.get("/admin/cleaning")
async def admin_cleaning(caller: Caller = Depends(current_caller)):
    """Official recurring cleaning schedule + this week's occurrences."""
    _admin(caller)
    from datetime import date, timedelta
    from app.repositories import cleaning_schedule_repo as cs
    cs.seed_defaults()  # one-time: create the two standard events if none exist
    cs.migrate_default_labels()  # rename the old day-named defaults, day-neutral
    events = []
    for e in cs.active_events():
        events.append({
            "event_id": e.get("Event ID"), "label": e.get("Label"),
            "clean_weekday": e.get("Clean Weekday"), "clean_time": e.get("Clean Time"),
            "clean_reminder_times": e.get("Clean Reminder Times"),
            "clean_cutoff": e.get("Clean Cutoff"),
            "cleaner_staff_ids": cs.cleaner_ids(e),
            "verify_weekday": e.get("Verify Weekday"), "verify_time": e.get("Verify Time"),
            "verify_reminder_times": e.get("Verify Reminder Times"),
            "verify_cutoff": e.get("Verify Cutoff"),
            "verifier_staff_id": str(e.get("Verifier Staff ID") or ""),
        })
    event_labels = {str(e["event_id"]): str(e.get("label") or "") for e in events}

    from app.services import weekly_service
    # Pin a stable Cleaning Week on legacy rows so moving their date doesn't make
    # the scheduler regenerate the original (which looked like the edit reverted).
    try:
        weekly_repo.backfill_cleaning_weeks()
    except Exception:
        pass
    try:  # drop stale duplicate cleaning occurrences before showing the sets
        weekly_service.retire_orphaned_weekly_instances()
        weekly_service.collapse_cleaning_duplicates()
    except Exception:
        pass
    today = clock.today()
    monday = today - timedelta(days=today.weekday())

    def _week_of(r):
        wk = str(r.get("Cleaning Week") or "")
        if wk:
            return wk
        try:
            d = date.fromisoformat(str(r.get("Date")))
            return (d - timedelta(days=d.weekday())).isoformat()
        except Exception:
            return ""

    def _set_date(parts):
        """Clean date of a set (the completed occurrence's date, else the earliest)."""
        best = None
        for p in parts.values():
            try:
                d = date.fromisoformat(str(p.get("Date")))
            except Exception:
                continue
            if best is None or d < best:
                best = d
        return best

    def _upcoming_sets():
        """Cleaning sets grouped by (week, event); kept if any part is today or
        later. Returns the 2 soonest, by clean date."""
        groups: dict = {}
        for r in weekly_repo.all_instances():
            eid = str(r.get("Cleaning Event ID") or "")
            if not eid:
                continue
            key = (_week_of(r), eid)
            groups.setdefault(key, {})[str(r.get("Cleaning Role"))] = r
        upcoming = []
        for (wk, eid), parts in groups.items():
            latest = None
            for p in parts.values():
                try:
                    d = date.fromisoformat(str(p.get("Date")))
                except Exception:
                    continue
                if latest is None or d > latest:
                    latest = d
            if latest is not None and latest >= today:
                upcoming.append(((wk, eid), parts))
        upcoming.sort(key=lambda kp: (_set_date(kp[1]) or date.max,
                                      str(kp[0][0]), str(kp[0][1])))
        return upcoming[:2]

    # Generate forward until the next 2 cleaning sets exist (cap the look-ahead).
    try:
        weekly_service.ensure_cleaning_instances(monday)
    except Exception:
        pass
    w = 1
    while len(_upcoming_sets()) < 2 and w <= 6:
        try:
            weekly_service.ensure_cleaning_instances(monday + timedelta(days=7 * w))
        except Exception:
            pass
        w += 1

    def _occ(r, wk):
        sids = [x.strip() for x in str(r.get("Assignee Staff IDs") or "").split(",") if x.strip()]
        if not sids:  # legacy rows stored only Telegram ids
            for tg in [x.strip() for x in str(r.get("Assignee Telegram IDs") or "").split(",") if x.strip()]:
                s = staff_repo.get_by_telegram_id(tg)
                if s:
                    sids.append(str(s.get("Staff ID") or ""))
        names = []
        for sid in sids:
            s = staff_repo.get_by_staff_id(sid)
            if s:
                names.append(str(s.get("Staff Name") or ""))
        cut_dt = clock.from_iso(str(r.get("Cutoff At") or ""))
        return {
            "instance_id": r.get("Instance ID"), "role": r.get("Cleaning Role"),
            "event_id": str(r.get("Cleaning Event ID") or ""),
            "event_label": event_labels.get(str(r.get("Cleaning Event ID") or ""), ""),
            "title": r.get("Title"), "date": r.get("Date"), "weekday": r.get("Weekday"),
            "status": _CLEAN_STATUS.get(str(r.get("Status")), str(r.get("Status"))),
            "assignee_names": names, "assignee_staff_ids": sids,
            "time": str(r.get("Time") or ""),
            "cutoff_time": cut_dt.strftime("%H:%M") if cut_dt else "",
            "cleaning_week": wk,
        }

    occ = []
    for (wk, _eid), parts in _upcoming_sets():
        for role in ("completed", "verified"):  # completed first, verify below
            r = parts.get(role)
            if r:
                occ.append(_occ(r, wk))
    return {"events": events, "instances": occ,
            "staff": staff_repo.active_staff(), "weekdays": list(constants.WEEKDAYS)}


@router.post("/admin/cleaning")
async def admin_cleaning_save(payload: dict, caller: Caller = Depends(current_caller)):
    """Add / update / remove a recurring cleaning event (the official schedule)."""
    _admin(caller)
    from app.repositories import cleaning_schedule_repo as cs
    action = payload.get("action", "update")
    if action == "delete":
        cs.update_event(str(payload["event_id"]), active=False)
        return {"ok": True}
    fields = dict(
        label=payload.get("label", ""),
        clean_weekday=payload.get("clean_weekday", ""), clean_time=payload.get("clean_time", ""),
        clean_reminder_times=payload.get("clean_reminder_times", ""),
        clean_cutoff=payload.get("clean_cutoff", ""),
        cleaner_staff_ids=[str(s) for s in (payload.get("cleaner_staff_ids") or []) if str(s)],
        verify_weekday=payload.get("verify_weekday", ""), verify_time=payload.get("verify_time", ""),
        verify_reminder_times=payload.get("verify_reminder_times", ""),
        verify_cutoff=payload.get("verify_cutoff", ""),
        verifier_staff_id=str(payload.get("verifier_staff_id") or ""),
    )
    if action == "add":
        cs.add_event(**fields)
    else:
        cs.update_event(str(payload["event_id"]), **fields)
    return {"ok": True}


@router.post("/admin/cleaning/occurrence")
async def admin_cleaning_occurrence(payload: dict, caller: Caller = Depends(current_caller)):
    """Per-week override: change a cleaning occurrence's date and/or staff."""
    _admin(caller)
    from app.services import weekly_service
    raw = str(payload.get("date") or "").strip()
    new_date = clock.parse_date(raw) if raw else None
    staff_ids = payload.get("staff_ids")
    if staff_ids is not None:
        staff_ids = [str(s) for s in staff_ids if str(s)]
    time = payload.get("time")
    time = str(time).strip() if time is not None else None
    cutoff = payload.get("cutoff")
    cutoff = str(cutoff).strip() if cutoff is not None else None
    await weekly_service.set_cleaning_occurrence(
        str(payload["instance_id"]), new_date=new_date, staff_ids=staff_ids,
        time=time or None, cutoff=cutoff or None)
    return {"ok": True}


@router.post("/admin/weekly/override")
async def admin_weekly_override(payload: dict, caller: Caller = Depends(current_caller)):
    """Override the doer for a single week's occurrence (doesn't change the
    default). Re-syncs an already-posted card to the new doer."""
    _admin(caller)
    inst = weekly_repo.get_instance(payload["instance_id"])
    if not inst:
        raise HTTPException(404, "Instance not found.")
    doer = staff_repo.get_by_staff_id(str(payload.get("doer_staff_id") or "")) \
        if payload.get("doer_staff_id") else None
    weekly_repo.update_instance(payload["instance_id"], {
        "Doer Staff ID": (doer or {}).get("Staff ID", "") if doer else "",
        "Doer Name": (doer or {}).get("Staff Name", "") if doer else "",
        "Doer Telegram User ID": str((doer or {}).get("Telegram User ID", "")) if doer else "",
    })
    # If the card is already posted and still pending, refresh it for the new doer.
    if inst.get("Group Message ID") and str(inst.get("Status")) == weekly_repo.ST_PENDING:
        from app.services import weekly_service
        await weekly_service._refresh_card(payload["instance_id"])
    return {"ok": True}


@router.get("/admin/assignments")
async def admin_assignments(caller: Caller = Depends(current_caller)):
    _admin(caller)
    from app.repositories import assignment_repo
    rows = [a for a in assignment_repo.all_rows()
            if str(a.get("Status")) != assignment_repo.ST_CANCELLED]
    rows.sort(key=lambda a: (str(a.get("Status")) != assignment_repo.ST_OPEN,
                             str(a.get("Due Date") or "9999")))
    return {"assignments": rows, "staff": staff_repo.active_staff()}


@router.post("/admin/assignments")
async def admin_assignments_save(payload: dict, caller: Caller = Depends(current_caller)):
    _admin(caller)
    from app.repositories import assignment_repo
    from app.services import assignment_service
    action = payload.get("action")

    if action == "add":
        staff = staff_repo.get_by_staff_id(str(payload.get("staff_id", "")))
        if not staff:
            raise HTTPException(400, "Pick a staff member.")
        title = str(payload.get("title", "")).strip()
        if not title:
            raise HTTPException(400, "Task title is required.")
        a = await assignment_service.create(
            title=title, staff=staff,
            due_date=str(payload.get("due_date", "")),
            due_time=str(payload.get("due_time", "")),
            recurrence_rule=str(payload.get("recurrence_rule", "")),
            created_by=str(caller.tg_id))
        return {"ok": True, "assignment_id": a["Assignment ID"]}

    if action == "cancel":
        assignment_repo.update(str(payload["assignment_id"]),
                               {"Status": assignment_repo.ST_CANCELLED})
        return {"ok": True}

    raise HTTPException(400, "Unknown action.")


@router.post("/admin/copyweek")
async def admin_copyweek(payload: dict, caller: Caller = Depends(current_caller)):
    _admin(caller)
    res = schedule_repo.copy_week(
        clock.parse_date(payload["source_start"]),
        clock.parse_date(payload["target_start"]),
        overwrite=bool(payload.get("overwrite")),
    )
    return res


@router.get("/admin/staff")
async def admin_staff(caller: Caller = Depends(current_caller)):
    _schedule_editor(caller)  # OIC needs the staff names for the schedule dropdowns
    return {"staff": staff_repo.all_staff(),
            "duplicates": staff_repo.duplicate_active_telegram_ids()}


@router.post("/admin/staff")
async def admin_staff_save(payload: dict, caller: Caller = Depends(current_caller)):
    _admin(caller)
    action = payload.get("action")
    if action == "add":
        staff_repo.add_staff(payload["name"], payload["telegram_user_id"],
                             role=payload.get("role", constants.ROLE_STAFF),
                             username=payload.get("username", ""))
    elif action == "update":
        staff_repo.update_staff(payload["staff_id"], payload.get("changes", {}))
    elif action == "deactivate":
        staff_repo.deactivate(payload["staff_id"])
    elif action == "assign_oic":
        staff_repo.assign_oic(payload["staff_id"])
    else:
        raise HTTPException(400, "Unknown action.")
    return {"ok": True}


@router.get("/admin/checklists")
async def admin_checklists(type: Optional[str] = None, caller: Caller = Depends(current_caller)):
    _admin(caller)
    return {"items": checklist_repo.all_items(type)}


@router.post("/admin/checklists")
async def admin_checklists_save(payload: dict, caller: Caller = Depends(current_caller)):
    _admin(caller)
    action = payload.get("action")
    if action == "add":
        checklist_repo.add_item(
            payload["checklist_type"], payload["item_name"], payload["item_type"],
            required=bool(payload.get("required", True)),
            instructions=payload.get("instructions", ""),
            effective_from=payload.get("effective_from", clock.today().isoformat()),
            effective_until=payload.get("effective_until", ""),
            days_of_week=payload.get("days_of_week", ""),
            minimum_value=str(payload.get("minimum_value", "")),
            maximum_value=str(payload.get("maximum_value", "")),
            unit=payload.get("unit", ""),
            created_by=str(caller.tg_id),
        )
    elif action == "update":
        checklist_repo.update_item(payload["item_id"], payload.get("changes", {}))
    elif action == "archive":
        checklist_repo.archive_item(payload["item_id"])
    elif action == "delete":
        checklist_repo.delete_item(payload["item_id"])
    else:
        raise HTTPException(400, "Unknown action.")
    return {"ok": True}


@router.get("/admin/timing")
async def admin_timing(caller: Caller = Depends(current_caller)):
    _admin(caller)
    from app.sheets import client, schema
    return {"timing": client.table(schema.CHECKLIST_TIMING).all()}


@router.post("/admin/timing")
async def admin_timing_save(payload: dict, caller: Caller = Depends(current_caller)):
    _admin(caller)
    timing_repo.upsert_default(
        payload["checklist_type"], payload.get("day_type", "Default"),
        payload["release"], payload["reminders"], payload["escalation"], payload["cutoff"],
    )
    return {"ok": True}


@router.get("/admin/evidence")
async def admin_evidence(date: str, caller: Caller = Depends(current_caller)):
    _admin(caller)
    d = clock.parse_date(date)
    out = []
    for e in evidence_repo.for_date(d):
        task = task_repo.get(str(e.get("Task ID"))) or {}
        uploader = staff_repo.get_by_staff_id(str(e.get("Submitted By Staff ID")))
        out.append({
            "evidence_id": e.get("Evidence ID"),
            "image_url": f"/api/evidence/{e.get('Evidence ID')}/image",
            "checklist_type": task.get("Checklist Type"),
            "original_assignee": task.get("Assigned Staff Name"),
            "uploader": uploader.get("Staff Name") if uploader else e.get("Submitted By Telegram User ID"),
            "uploader_role": e.get("Submitted By Role"),
            "capture_source": e.get("Capture Source"),
            "uploaded_at": e.get("Uploaded At"),
            "metadata_result": e.get("Metadata Result"),
            "review_status": e.get("Review Status"),
            "possible_duplicate": as_bool(e.get("Possible Duplicate")),
            "blank_photo": as_bool(e.get("Blank Photo")),
            "is_recovery": bool(e.get("Submitted On Behalf Of Staff ID")),
        })
    return {"date": d.isoformat(), "evidence": out}


@router.post("/admin/send-evidence")
async def admin_send_evidence(payload: dict, caller: Caller = Depends(current_caller)):
    _admin(caller)
    from app.services import evidence_delivery
    n = await evidence_delivery.send_evidence(payload["date"], payload.get("checklist_type"))
    return {"ok": True, "sent": n}


@router.get("/admin/recoveries")
async def admin_recoveries(date: Optional[str] = None, caller: Caller = Depends(current_caller)):
    _admin(caller)
    d = clock.parse_date(date) if date else clock.today()
    return {"recoveries": recovery.for_date(d)}


@router.get("/admin/reviews")
async def admin_reviews(caller: Caller = Depends(current_caller)):
    _admin(caller)
    from app.sheets import client, schema
    rows = client.table(schema.OIC_REVIEWS).all()
    return {"reviews": [r for r in rows if r.get("Review Status") == "Pending"]}


@router.post("/admin/announce")
async def admin_announce(payload: dict, caller: Caller = Depends(current_caller)):
    _admin(caller)
    ann = await announcement_service.post_announcement(payload["message"], str(caller.tg_id))
    return {"ok": True, "announcement_id": ann["Announcement ID"]}


@router.get("/admin/announcements/{announcement_id}/acks")
async def admin_acks(announcement_id: str, caller: Caller = Depends(current_caller)):
    _admin(caller)
    return announcement_service.ack_status(announcement_id)


@router.get("/admin/report")
async def admin_report(caller: Caller = Depends(current_caller)):
    _admin(caller)
    return {"text": report_service.build_text()}


@router.get("/admin/settings")
async def admin_settings(caller: Caller = Depends(current_caller)):
    _admin(caller)
    return {"settings": {k: settings_store.get(k) for k in constants.SETTING_DEFAULTS}}


@router.post("/admin/settings")
async def admin_settings_save(payload: dict, caller: Caller = Depends(current_caller)):
    _admin(caller)
    for k, v in payload.get("settings", {}).items():
        settings_store.set(k, str(v), updated_by=str(caller.tg_id))
    return {"ok": True}


@router.post("/admin/test/{what}")
async def admin_test(what: str, caller: Caller = Depends(current_caller)):
    _admin(caller)
    from datetime import timedelta
    if what == "summary":
        await summary_service.send_daily_summary(clock.today())
    elif what == "release":
        await task_service.release_due_tasks(clock.today())
    elif what == "weekly":
        await report_service.send_weekly_report()
    elif what == "goodmorning":
        # Post the "Good Morning" group recap of YESTERDAY, on demand.
        await summary_service.send_good_morning(clock.today() - timedelta(days=1))
    else:
        raise HTTPException(400, "Unknown test action.")
    return {"ok": True}
