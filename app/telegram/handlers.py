"""
Telegram command + callback handlers (spec sections 36, 37, 38).

Admin commands mirror the Admin Mini App for power users. Staff get /note,
/issue and announcement acknowledgement. Everything that changes data checks the
caller's role first.
"""
from __future__ import annotations

import logging

from telegram import ForceReply, Update
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from app import clock, constants
from app.config import get_settings
from app.repositories import schedule_repo, staff_repo, task_repo
from app.repositories.misc_repo import audit, notes, reviews
from app.services import (
    announcement_service,
    evidence_delivery,
    report_service,
    summary_service,
    task_service,
)
from app.telegram import keyboards, messages, notify

log = logging.getLogger(__name__)

# Staff callbacks use these 4 prefixes; the pattern leaves 'own:' for Owner Mode.
STAFF_CALLBACK_PATTERN = r"^(ack|sendev|rev|oic|asgn):"

# When an OIC taps "Mark Incomplete", we wait for their next message (the issue
# details). Maps their Telegram user id -> the review id being flagged.
_pending_issue: dict[int, str] = {}


def _uid(update: Update) -> int:
    return update.effective_user.id


def esc_name(s) -> str:
    import html
    return html.escape(str(s)) if s is not None else ""


def _is_admin(update: Update) -> bool:
    return staff_repo.is_admin(_uid(update))


async def _deny(update: Update) -> None:
    await update.effective_message.reply_text("This command is for the admin only.")


async def capture_user(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Runs on every update: keep a known staff's @username fresh from any
    interaction (button tap, command, group message) — no extra step needed."""
    u = update.effective_user
    if not u or not u.username or staff_repo.is_admin(u.id):
        return
    s = staff_repo.get_by_telegram_id(u.id)
    if s and str(s.get("Telegram Username") or "") != u.username:
        try:
            staff_repo.update_staff(str(s["Staff ID"]), {"Telegram Username": u.username})
        except Exception:
            pass


# ============================================================ basic commands
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uid = _uid(update)
    user = update.effective_user
    username = user.username or ""
    full_name = user.full_name or ""
    staff_repo.mark_private_started(uid)

    if staff_repo.is_admin(uid):
        await update.message.reply_html(
            "👋 Welcome, Admin! Tap below to open Admin Controls.\n\n"
            f"🆔 Your Telegram ID: <code>{uid}</code>",
            reply_markup=keyboards.admin_controls_button(),
        )
        return

    who = staff_repo.get_by_telegram_id(uid)
    uname_line = f"\n🔗 Username: @{username}" if username else ""

    if who:
        # Auto-save their username (the admin usually can't see it otherwise).
        if username and str(who.get("Telegram Username") or "") != username:
            staff_repo.update_staff(who["Staff ID"], {"Telegram Username": username})
        await update.message.reply_html(
            f"👋 Hi {esc_name(who.get('Staff Name'))}! You're connected to "
            "Berry Bomb Daily Ops. 📋\n\nYou'll get your checklists in the "
            "staff group. Tap <b>/mytask</b> anytime to reopen your current "
            "checklist, <b>/note</b> to add a note, or <b>/issue</b> to flag a problem.\n\n"
            f"🆔 Your Telegram ID: <code>{uid}</code>"
        )
    else:
        await update.message.reply_html(
            "👋 Hi! To be added to Berry Bomb Daily Ops, your admin will register "
            "you. I've already sent them your details. 🙌\n\n"
            f"🆔 <code>{uid}</code>{uname_line}"
        )

    # Always notify the admin with the person's ID + username automatically.
    settings = get_settings()
    if who:
        note = (
            f"✅ <b>{esc_name(who.get('Staff Name'))}</b> activated the bot.\n"
            f"🆔 ID: <code>{uid}</code>\n"
            f"🔗 Username: {('@'+username) if username else '—'} (saved automatically)"
        )
    else:
        note = (
            "👤 <b>Someone activated the bot</b> (not yet in your staff list):\n"
            f"📛 Name: {esc_name(full_name)}\n"
            f"🆔 ID: <code>{uid}</code>\n"
            f"🔗 Username: {('@'+username) if username else '—'}\n\n"
            "Add them in <b>Admin → Staff → Add staff</b> (paste the ID + username above)."
        )
    await notify.send_message(settings.admin_telegram_user_id, note)


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if _is_admin(update):
        await update.message.reply_text(
            "Admin commands:\n"
            "/review — submissions awaiting your sign-off,\n"
            "/reviewweek — this week's pending sign-offs,\n"
            "/schedule, /opener <name> <today|tomorrow|YYYY-MM-DD>,\n"
            "/closer <name> <when>, /closed <when>, /open <when>, /copyweek,\n"
            "/staff, /addstaff <name> <tgid>, /removestaff <name>,\n"
            "/summary <today|YYYY-MM-DD>, /announce <msg>,\n"
            "/additem <opening|handover|closing> <name>, /checklist <type>,\n"
            "/test <opening|handover|closing|summary>"
        )
    else:
        await update.message.reply_text("Use /note <msg> or /issue <msg>.")


# ================================================================ staff notes
async def cmd_note(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    text = update.message.text.partition(" ")[2].strip()
    if not text:
        await update.message.reply_text("Usage: /note <your message>")
        return
    sender = staff_repo.get_by_telegram_id(_uid(update)) or {
        "Staff Name": update.effective_user.full_name,
        "Telegram User ID": _uid(update),
    }
    notes.add(sender, text)
    await update.message.reply_text("Noted. Added to today's ops notes.")


async def cmd_mytask(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Re-open the staff member's current checklist(s) if they closed the app."""
    uid = _uid(update)
    found = False
    for t in task_repo.for_date(clock.today()):
        # The assignee OR the closing peak-support staffer can open it.
        is_assignee = str(t.get("Assigned Telegram User ID")) == str(uid)
        is_peak = str(t.get("Peak Telegram User ID") or "") == str(uid)
        if not (is_assignee or is_peak):
            continue
        if not task_service.is_openable(t):
            continue
        found = True
        await update.effective_message.reply_text(
            f"{t['Checklist Type']} — tap to open:",
            reply_markup=keyboards.open_checklist_button(t["Task ID"]),
        )
    if not found:
        await update.effective_message.reply_text(
            "You have no open checklists right now."
        )


# ============================================================== admin: schedule
def _parse_when(token: str):
    token = token.lower()
    if token == "today":
        return clock.today()
    if token == "tomorrow":
        return clock.today().fromordinal(clock.today().toordinal() + 1)
    return clock.parse_date(token)


async def _assign(update, role: str) -> None:
    if not _is_admin(update):
        return await _deny(update)
    parts = update.message.text.split()
    if len(parts) < 3:
        return await update.message.reply_text(f"Usage: /{role} <name> <today|tomorrow|YYYY-MM-DD>")
    name, when = parts[1], parts[2]
    staff = staff_repo.find_active_by_name(name)
    if not staff:
        return await update.message.reply_text(f"No active staff named '{name}'.")
    d = _parse_when(when)
    if role == "opener":
        schedule_repo.upsert(d, opener_staff_id=staff["Staff ID"])
    else:
        schedule_repo.upsert(d, closer_staff_id=staff["Staff ID"])
    audit.log(_uid(update), "Admin", constants.ROLE_ADMIN, f"set_{role}",
              "Schedule", d.isoformat(), new_value=staff["Staff ID"])
    await update.message.reply_text(f"{role.title()} for {d.isoformat()} set to {staff['Staff Name']}.")


async def cmd_opener(update, ctx): await _assign(update, "opener")
async def cmd_closer(update, ctx): await _assign(update, "closer")


async def cmd_closed(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    parts = update.message.text.split()
    d = _parse_when(parts[1]) if len(parts) > 1 else clock.today()
    schedule_repo.set_closed(d, True)
    await update.message.reply_text(f"{d.isoformat()} marked CLOSED.")


async def cmd_open(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    parts = update.message.text.split()
    d = _parse_when(parts[1]) if len(parts) > 1 else clock.today()
    schedule_repo.set_closed(d, False)
    await update.message.reply_text(f"{d.isoformat()} marked OPEN.")


async def cmd_schedule(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    rows = schedule_repo.week_rows(clock.today(), 7)
    lines = ["<b>This week</b>"]
    for r in rows:
        lines.append(f"{r['Date']} ({r.get('Day')}): {r.get('Status') or '—'} | "
                     f"O: {r.get('Opener Name') or '—'} | C: {r.get('Closer Name') or '—'}")
    await update.message.reply_html("\n".join(lines))


async def cmd_review(update, ctx):
    """Pull up every submission still awaiting the admin's final sign-off, each with
    its evidence + approve/re-upload/not-done buttons. DM-only (evidence is private)."""
    if not _is_admin(update):
        return await _deny(update)
    if update.effective_chat.type != "private":
        return await update.effective_message.reply_text(
            "🧾 Please DM me /review — I'll send the pending submissions here privately.")
    await update.effective_message.reply_text("Checking for pending sign-offs…")
    await summary_service.push_pending_signoffs(to_chat_id=_uid(update))


async def cmd_reviewweek(update, ctx):
    """Pull up THIS WEEK's submissions still awaiting the admin's sign-off."""
    if not _is_admin(update):
        return await _deny(update)
    if update.effective_chat.type != "private":
        return await update.effective_message.reply_text(
            "🧾 Please DM me /reviewweek — I'll send this week's pending submissions here.")
    await update.effective_message.reply_text("Checking this week's sign-offs…")
    await summary_service.push_week_signoffs(to_chat_id=_uid(update))


async def cmd_diskspace(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    from app.services import system_service
    await update.effective_message.reply_html(
        system_service.format_report(system_service.disk_report()))


async def cmd_reassign(update, ctx):
    """Open the Schedule editor. Available to the admin AND the Store OIC, so the
    OIC can reassign staff when the admin is unavailable."""
    uid = _uid(update)
    role = staff_repo.role_of(uid)
    if not (staff_repo.is_admin(uid) or role == constants.ROLE_OIC):
        return await update.effective_message.reply_text(
            "Only the admin or the Store OIC can edit the schedule.")
    if update.effective_chat.type != "private":
        return await update.effective_message.reply_text(
            "📅 Please DM me <b>/reassign</b> to open the schedule editor "
            "(mini-app buttons only work in a private chat).", parse_mode="HTML")
    await update.effective_message.reply_text(
        "📅 Tap below to open the schedule and reassign the opener/closer. "
        "You can change only the schedule.", reply_markup=keyboards.schedule_editor_button())


async def cmd_copyweek(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    today = clock.today()
    res = schedule_repo.copy_week(today, today.fromordinal(today.toordinal() + 7))
    await update.message.reply_text(
        f"Copied: {len(res['copied'])} day(s). Skipped (already had data): "
        f"{len(res['skipped'])}.\nUse the Admin Mini App to overwrite specific days."
    )


# =============================================================== admin: staff
async def cmd_staff(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    from app.repositories.base import as_bool
    lines = ["👥 <b>Staff directory</b>\n"]
    for s in staff_repo.all_staff():
        active = "✅" if as_bool(s.get("Active")) else "💤"
        uname = s.get("Telegram Username")
        uname_str = f"@{uname}" if uname else "—"
        started = "✅" if as_bool(s.get("Private Bot Started")) else "⚠️ not started"
        lines.append(
            f"{active} <b>{esc_name(s.get('Staff Name'))}</b> · {esc_name(s.get('Role'))}\n"
            f"   🆔 <code>{s.get('Telegram User ID') or '—'}</code>\n"
            f"   🔗 {uname_str}   ·   bot: {started}"
        )
    dupes = staff_repo.duplicate_active_telegram_ids()
    if dupes and not get_settings().test_mode:
        lines.append(f"\n⚠️ Duplicate active Telegram IDs: {', '.join(dupes)}")
    lines.append("\n<i>Staff get their own ID/username by tapping Start in the bot.</i>")
    await update.message.reply_html("\n".join(lines))


async def cmd_syncusernames(update, ctx):
    """Retroactively pull real @usernames for staff who are in the group.

    Uses getChatMember (allowed for a group the bot is in) to resolve a username
    from each stored ID — works even for staff who messaged before auto-capture.
    """
    if not _is_admin(update):
        return await _deny(update)
    from app.repositories.base import as_bool
    settings = get_settings()
    results = []
    for st in staff_repo.all_staff():
        if not as_bool(st.get("Active")):
            continue
        tg = str(st.get("Telegram User ID") or "").strip()
        if not tg:
            results.append(f"• {st.get('Staff Name')}: ⚠️ no ID stored")
            continue
        try:
            member = await ctx.bot.get_chat_member(settings.staff_group_chat_id, int(tg))
            uname = member.user.username or ""
        except Exception:
            results.append(f"• {st.get('Staff Name')}: ❌ not found in the group")
            continue
        if uname:
            if str(st.get("Telegram Username") or "") != uname:
                staff_repo.update_staff(str(st["Staff ID"]), {"Telegram Username": uname})
            results.append(f"• {st.get('Staff Name')}: @{uname} ✅")
        else:
            results.append(f"• {st.get('Staff Name')}: (no username set on their account)")
    await update.message.reply_html(
        "🔄 <b>Synced usernames from the group</b>\n\n" + "\n".join(results)
        + "\n\n<i>Run this anytime after adding new staff (they must be in the group).</i>"
    )


async def cmd_addstaff(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    parts = update.message.text.split()
    if len(parts) < 3:
        return await update.message.reply_text("Usage: /addstaff <name> <telegram_user_id>")
    name, tgid = parts[1], parts[2]
    staff_repo.add_staff(name, tgid)
    await update.message.reply_text(f"Added staff {name} ({tgid}).")


async def cmd_removestaff(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    name = update.message.text.partition(" ")[2].strip()
    s = staff_repo.find_active_by_name(name)
    if not s:
        return await update.message.reply_text(f"No active staff named '{name}'.")
    staff_repo.deactivate(s["Staff ID"])
    await update.message.reply_text(f"{name} set inactive (record preserved).")


# ============================================================= admin: content
async def cmd_summary(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    parts = update.message.text.split()
    d = clock.today() if (len(parts) < 2 or parts[1] == "today") else clock.parse_date(parts[1])
    await summary_service.send_daily_summary(d)


async def cmd_announce(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    msg = update.message.text.partition(" ")[2].strip()
    if not msg:
        return await update.message.reply_text("Usage: /announce <message>")
    await announcement_service.post_announcement(msg, posted_by=str(_uid(update)))
    await update.message.reply_text("Announcement posted to the staff group.")


async def cmd_additem(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    parts = update.message.text.split(maxsplit=2)
    if len(parts) < 3:
        return await update.message.reply_text("Usage: /additem <opening|handover|closing> <item name>")
    mapping = {"opening": constants.CHECK_OPENING, "handover": constants.CHECK_HANDOVER,
               "closing": constants.CHECK_CLOSING}
    ct = mapping.get(parts[1].lower())
    if not ct:
        return await update.message.reply_text("Type must be opening, handover, or closing.")
    from app.repositories import checklist_repo
    checklist_repo.add_item(ct, parts[2], constants.ITEM_ATTESTATION,
                            effective_from=clock.today().isoformat(), created_by=str(_uid(update)))
    await update.message.reply_text(
        f"Added attestation item to {ct} (effective today). "
        "Use the Admin Mini App to set a proof type/required flag."
    )


async def cmd_checklist(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    parts = update.message.text.split()
    mapping = {"opening": constants.CHECK_OPENING, "handover": constants.CHECK_HANDOVER,
               "closing": constants.CHECK_CLOSING}
    ct = mapping.get(parts[1].lower()) if len(parts) > 1 else None
    if not ct:
        return await update.message.reply_text("Usage: /checklist <opening|handover|closing>")
    from app.repositories import checklist_repo
    items = checklist_repo.all_items(ct)
    lines = [f"<b>{ct}</b>"]
    for it in items:
        flag = "" if str(it.get("Active")).lower() in ("true", "1", "yes") else " (inactive)"
        lines.append(f"• {it.get('Item Name')} [{it.get('Item Type')}]{flag}")
    await update.message.reply_html("\n".join(lines))


# ================================================================ admin: test
async def cmd_test(update, ctx):
    if not _is_admin(update):
        return await _deny(update)
    parts = update.message.text.split()
    what = parts[1].lower() if len(parts) > 1 else ""
    if what == "summary":
        await summary_service.send_daily_summary(clock.today())
        return await update.message.reply_text("Test summary sent.")
    if what in ("opening", "handover", "closing"):
        # Force-release today's tasks (timing permitting) and report.
        released = await task_service.release_due_tasks(clock.today())
        await update.message.reply_text(
            f"Released {len(released)} task(s) for today. "
            "If nothing released, the release time has not arrived or staff are unassigned."
        )
        return
    await update.message.reply_text("Usage: /test <opening|handover|closing|summary>")


# ============================================================ callback queries
async def _safe_edit(chat_id, message_id, text, reply_markup=None) -> bool:
    """Best-effort card edit. A review card may be too old to edit, or the edit may
    blip during a deploy — that must NOT abort the sign-off (task already recorded)
    or swallow the follow-up group notice. Returns True if the edit succeeded."""
    try:
        await notify.edit_message(chat_id, message_id, text, reply_markup=reply_markup)
        return True
    except Exception:
        log.debug("review card edit failed (old/transient); continuing")
        return False


async def _stamp_evidence(task: dict, chat_id, caption: str) -> None:
    """Best-effort: edit the admin's evidence ALBUM caption (e.g. to show the ✅
    sign-off right on the photos). No-op if we never recorded the album id."""
    mid = str(task.get("Admin Evidence Msg ID") or "")
    if not mid:
        return
    try:
        await notify.edit_caption(chat_id, int(mid), caption)
    except Exception:
        log.debug("evidence caption edit failed (old/transient); continuing")


async def _clear_admin_card(task: dict, chat_id, text: str, except_msg_id=None) -> None:
    """Best-effort: stamp the admin's OFFICIAL review card (Admin Review Msg ID) with
    the final text and drop its buttons. The admin may have signed off from a DIFFERENT
    card — e.g. the small one spawned by 'Resend Evidence', or a duplicate handoff card —
    so the one they tapped (except_msg_id) isn't always the stored card. Clearing the
    stored card here stops stale buttons from lingering after sign-off."""
    mid = str(task.get("Admin Review Msg ID") or "")
    if not mid or (except_msg_id is not None and str(except_msg_id) == mid):
        return
    try:
        await notify.edit_message(chat_id, int(mid), text, reply_markup=None)
    except Exception:
        log.debug("admin review card clear failed (old/transient); continuing")


async def on_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    data = q.data or ""
    uid = q.from_user.id

    if data.startswith("ack:"):
        ann_id = data.split(":", 1)[1]
        from app.repositories.misc_repo import announcements
        staff = staff_repo.get_by_telegram_id(uid) or {
            "Staff Name": q.from_user.full_name, "Telegram User ID": uid}
        announcements.acknowledge(ann_id, staff)
        return await q.answer("Noted ✅")

    if data.startswith("asgn:"):
        _, action, assignment_id = data.split(":", 2)
        if action == "done":
            from app.services import assignment_service
            ok, msg = await assignment_service.mark_done(assignment_id, uid)
            return await q.answer(msg, show_alert=not ok)
        return await q.answer()

    if data.startswith("sendev:"):
        if not staff_repo.is_admin(uid):
            return await q.answer("Admin only.", show_alert=True)
        _, scope, date_iso = data.split(":", 2)
        await q.answer("Sending evidence…")
        ct = None if scope == "all" else scope
        n = await evidence_delivery.send_evidence(date_iso, ct)
        return await notify.send_message(uid, f"Sent {n} evidence file(s).")

    if data.startswith("rev:"):
        _, action, review_id = data.split(":", 2)
        rv = reviews.get(review_id)
        if not rv:
            return await q.answer("Review not found.", show_alert=True)
        task = task_repo.get(str(rv.get("Task ID"))) or {}
        is_admin = staff_repo.is_admin(uid)
        me = staff_repo.get_by_telegram_id(uid)
        reviewer_name = "Admin" if is_admin else (me.get("Staff Name") if me else "Reviewer")
        role_word = "Admin" if is_admin else "Store OIC"
        group_chat = task.get("Staff Group Chat ID") or get_settings().staff_group_chat_id
        admin_id = get_settings().admin_telegram_user_id

        if action == "view":
            # Send the evidence to WHOEVER tapped (the OIC, not the admin)…
            await q.answer("Sending the evidence to you…")
            await evidence_delivery.send_evidence(
                str(task.get("Date")), task.get("Checklist Type"), to_chat_id=uid)
            # …then put the review buttons right under it so she can act.
            if is_admin:
                # The admin's decision card must stay unique: resending the photos
                # moves the ONE official card down under them instead of spawning a
                # duplicate (which would otherwise dangle with live buttons after
                # the admin signs off from a different copy).
                old_mid = str(task.get("Admin Review Msg ID") or "")
                sent = await notify.send_message(
                    uid, "👇 After checking the photos above:",
                    reply_markup=keyboards.admin_review_buttons(review_id))
                if sent:
                    task_repo.update(str(rv["Task ID"]),
                                     {"Admin Review Msg ID": str(sent.message_id)})
                    if old_mid and old_mid != str(sent.message_id):
                        await notify.delete_message(uid, int(old_mid))
            else:
                await notify.send_message(uid, "👇 After checking the photos above:",
                                          reply_markup=keyboards.review_buttons(review_id))
                # Let the admin know the OIC is reviewing (only when OIC != admin).
                await notify.send_message(admin_id,
                    f"👁 Store OIC <b>{reviewer_name}</b> is reviewing the "
                    f"{task.get('Checklist Type')} evidence "
                    f"({task.get('Assigned Staff Name')}).")
            return

        if action == "ok":
            ct = task.get("Checklist Type")
            assignee = task.get("Assigned Staff Name") or "staff"
            oic = staff_repo.current_oic()
            signed_text = (f"✅ <b>Final sign-off by Admin</b> — "
                           f"{messages.esc(ct)} ({messages.esc(assignee)})")
            if is_admin:
                # Final sign-off (and the override path when the OIC hasn't acted).
                if task.get("Admin Verified At"):
                    # Already recorded — repair the card AND stamp the album in case
                    # the first edit didn't land, then acknowledge.
                    await _safe_edit(q.message.chat_id, q.message.message_id, signed_text)
                    await _clear_admin_card(task, q.message.chat_id, signed_text,
                                            except_msg_id=q.message.message_id)
                    await _stamp_evidence(task, q.message.chat_id, signed_text)
                    return await q.answer("Already signed off ✅")
                override = not task.get("OIC Verified At")
                task_repo.update(str(rv["Task ID"]), {
                    "Admin Verified By": reviewer_name, "Admin Verified At": clock.iso(clock.now()),
                    "Evidence Status": constants.EV_COMPLETE, "Review Required": False})
                reviews.resolve(review_id, uid, "Admin Verified")
                await _safe_edit(q.message.chat_id, q.message.message_id, signed_text)
                # Also clear the OFFICIAL review card's buttons — the admin may have
                # signed off from a different card (e.g. the one 'Resend Evidence' spawns).
                await _clear_admin_card(task, q.message.chat_id, signed_text,
                                        except_msg_id=q.message.message_id)
                # Stamp the ✅ right onto the evidence album (what the admin asked for).
                await _stamp_evidence(task, q.message.chat_id, signed_text)
                await notify.send_message(group_chat,
                    f"✅ {messages.esc(ct)} evidence — <b>final sign-off by Admin</b> "
                    f"({messages.esc(assignee)}).")
                # If the admin went first, the OIC needn't verify.
                if override and oic and str(oic.get("Telegram User ID")) \
                        and str(oic.get("Telegram User ID")) != str(uid):
                    await notify.send_message(oic["Telegram User ID"],
                        f"✅ Admin already gave the final sign-off on {messages.esc(ct)} "
                        f"({messages.esc(assignee)}) — no need to verify.")
                return await q.answer("Final sign-off ✅")

            # OIC tier-1 verification → hand the final sign-off to the admin.
            task_repo.update(str(rv["Task ID"]), {
                "OIC Verified By": reviewer_name, "OIC Verified At": clock.iso(clock.now()),
                "Evidence Status": constants.EV_COMPLETE, "Review Required": False})
            reviews.resolve(review_id, uid, "OIC Verified")
            await _safe_edit(q.message.chat_id, q.message.message_id,
                f"✅ <b>Verified by {messages.esc(reviewer_name)}</b> (Store OIC) — "
                f"sent to Admin for final sign-off")
            await notify.send_message(group_chat,
                f"👁 {messages.esc(ct)} evidence verified by "
                f"<b>{messages.esc(reviewer_name)}</b> (Store OIC).")
            if not task.get("Admin Verified At"):
                admin_text = (
                    f"👁 Store OIC <b>{messages.esc(reviewer_name)}</b> verified the "
                    f"{messages.esc(ct)} evidence ({messages.esc(assignee)}).\n\n"
                    f"👇 Your <b>final sign-off</b> (tap Resend Evidence to see the photos):")
                # Edit the admin's EXISTING review card in place (no duplicate
                # button message), so the admin only ever sees one card per task.
                msg_id = str(task.get("Admin Review Msg ID") or "")
                edited = False
                if msg_id:
                    try:
                        await notify.edit_message(admin_id, int(msg_id), admin_text,
                            reply_markup=keyboards.admin_review_buttons(review_id))
                        edited = True
                    except Exception:
                        edited = False
                if not edited:
                    sent = await notify.send_message(admin_id, admin_text,
                        reply_markup=keyboards.admin_review_buttons(review_id))
                    if sent:
                        task_repo.update(str(rv["Task ID"]),
                                         {"Admin Review Msg ID": str(sent.message_id)})
            return await q.answer("Verified ✅ — sent to Admin")

        if action == "reup":
            # Admin asks the assignee to re-post the photo in the group. The admin
            # then places it into the checklist via "Complete as admin" and verifies
            # it — so a re-upload never silently counts as original on-time proof.
            if not is_admin:
                return await q.answer("Admin only.", show_alert=True)
            await task_service.request_reupload_in_group(task)
            await _safe_edit(q.message.chat_id, q.message.message_id,
                f"📸 <b>Re-upload requested in the group</b> — {messages.esc(task.get('Checklist Type'))} "
                f"({messages.esc(assignee)}). Once they post it, use <b>Complete as admin</b> on the "
                f"Today tab to add it and verify.")
            await _stamp_evidence(task, q.message.chat_id,
                f"📸 <b>Re-upload requested</b> — {messages.esc(task.get('Checklist Type'))} "
                f"({messages.esc(assignee)})")
            return await q.answer("Asked in the group 📸")

        if action == "notdone":
            # Reject the submission: the evidence is invalid/missing and can't be
            # recovered (e.g. a blank closing photo).
            if not is_admin:
                return await q.answer("Admin only.", show_alert=True)
            task_repo.update(str(rv["Task ID"]), {
                "Original Submission Status": constants.SUB_NOT_SUBMITTED,
                "Not Submitted At": clock.iso(clock.now()),
                "Evidence Status": constants.EV_MISSING,
                "Checklist Result": "",
                "Review Required": False,
                "Resolution Status": constants.RES_CLOSED_NO_RECOVERY,
                "Admin Verified By": reviewer_name, "Admin Verified At": clock.iso(clock.now()),
            })
            reviews.resolve(review_id, uid, "Marked Not Done")
            await _safe_edit(q.message.chat_id, q.message.message_id,
                f"🔴 <b>Marked Not Done by Admin</b> — {messages.esc(task.get('Checklist Type'))} "
                f"({messages.esc(assignee)}).")
            await _stamp_evidence(task, q.message.chat_id,
                f"🔴 <b>Marked Not Done by Admin</b> — {messages.esc(task.get('Checklist Type'))} "
                f"({messages.esc(assignee)})")
            await notify.send_message(group_chat,
                f"🔴 {messages.esc(task.get('Checklist Type'))} ({messages.esc(assignee)}) was "
                f"marked <b>Not Done</b> by Admin — the evidence was invalid or missing.")
            return await q.answer("Marked not done 🔴")

        if action == "follow":
            # Ask the reviewer to describe the issue; capture their next message.
            _pending_issue[uid] = review_id
            await q.answer()
            await ctx.bot.send_message(
                chat_id=uid,
                text=("⚠️ <b>What's incomplete or wrong?</b>\n"
                      "Reply with a short description and I'll send it to the admin."),
                parse_mode="HTML",
                reply_markup=ForceReply(input_field_placeholder="Describe the issue…"),
            )
            return

    if data.startswith("oic:"):
        _, action, task_id = data.split(":", 2)
        task = task_repo.get(task_id)
        if not task:
            return await q.answer("Task not found.", show_alert=True)
        if action == "view":
            return await q.answer(
                f"{task['Checklist Type']} — {task.get('Assigned Staff Name')} — "
                f"{task.get('Original Submission Status')}", show_alert=True)
        if action == "msg":
            await notify.send_message(
                task.get("Assigned Telegram User ID"),
                f"Reminder from the Store OIC: please complete your "
                f"{task['Checklist Type']}.")
            return await q.answer("Message sent to staff.")
    await q.answer()


async def on_issue_reply(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Captures the OIC's typed issue after they tapped 'Mark Incomplete',
    then sends the admin a summary of the decision + the issue details."""
    uid = _uid(update)
    review_id = _pending_issue.get(uid)
    if not review_id:
        return  # not in a flag flow — ignore normal messages
    _pending_issue.pop(uid, None)
    text = (update.message.text or "").strip()
    rv = reviews.get(review_id)
    if not rv:
        return await update.message.reply_text("That review is no longer available.")
    task = task_repo.get(str(rv.get("Task ID"))) or {}
    is_admin = staff_repo.is_admin(uid)
    me = staff_repo.get_by_telegram_id(uid)
    name = "Admin" if is_admin else (me.get("Staff Name") if me else "Reviewer")
    role_word = "Admin" if is_admin else "Store OIC"

    reviews.resolve(review_id, uid, "Follow-Up Needed", notes=text)
    task_repo.update(str(rv["Task ID"]), {"Evidence Status": constants.EV_REVIEW, "Review Required": True})

    group_chat = task.get("Staff Group Chat ID") or get_settings().staff_group_chat_id
    await notify.send_message(group_chat,
        f"⚠️ {task.get('Checklist Type')} evidence marked <b>Incomplete</b> by "
        f"<b>{name}</b> ({role_word}).")
    if not is_admin:
        await notify.send_message(get_settings().admin_telegram_user_id,
            f"⚠️ <b>OIC Review: Marked Incomplete</b>\n\n"
            f"{task.get('Checklist Type')} — {task.get('Assigned Staff Name')}\n"
            f"Reviewer: {name} (Store OIC)\n"
            f"🛠 Issue: {text}")
    await update.message.reply_text("✅ Logged — the admin has been notified with your note.")


async def on_group_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Staff posts photo proof in the group to complete an assigned task.

    Matches the photo to an open assignment either by replying to the task card
    or — if the sender has exactly one open task — automatically. Stays silent
    when it can't confidently match, so ordinary group photos are untouched.
    """
    msg = update.message
    if not msg or not msg.photo:
        return
    if msg.chat_id != get_settings().staff_group_chat_id:
        return  # only the staff group; never elsewhere
    uid = msg.from_user.id if msg.from_user else 0
    file_id = msg.photo[-1].file_id

    from app.services import assignment_service, weekly_service

    # 1) If they replied to a specific card/reminder, match that first — try
    #    ad-hoc staff tasks, then weekly accountability checklists.
    if msg.reply_to_message:
        rmid = msg.reply_to_message.message_id
        asg = assignment_service.find_by_message(rmid)
        if asg:
            ok, note = await assignment_service.attach_proof(asg["Assignment ID"], uid, file_id)
            if ok:
                await msg.reply_text(
                    f"{note}\n<b>{messages.esc(asg.get('Title'))}</b>", parse_mode="HTML")
            return
        wk = weekly_service.find_by_message(rmid)
        if wk:
            ok, note = await weekly_service.attach_photo(wk["Instance ID"], uid, file_id)
            if ok:
                await msg.reply_text(
                    f"{note}\n<b>{messages.esc(wk.get('Title'))}</b>", parse_mode="HTML")
            return
        return  # replied to something unrelated — stay quiet

    # 2) No reply: auto-match only if the sender has exactly one open item across
    #    both ad-hoc tasks and weekly checklists.
    asg_opens = assignment_service.open_for_staff(uid)
    wk_opens = weekly_service.pending_for_staff(uid)
    total = len(asg_opens) + len(wk_opens)
    if total == 1:
        if asg_opens:
            a = asg_opens[0]
            ok, note = await assignment_service.attach_proof(a["Assignment ID"], uid, file_id)
            if ok:
                await msg.reply_text(
                    f"{note}\n<b>{messages.esc(a.get('Title'))}</b>", parse_mode="HTML")
        else:
            w = wk_opens[0]
            ok, note = await weekly_service.attach_photo(w["Instance ID"], uid, file_id)
            if ok:
                await msg.reply_text(
                    f"{note}\n<b>{messages.esc(w.get('Title'))}</b>", parse_mode="HTML")
        return
    if total >= 2:
        await msg.reply_text(
            f"📸 You have <b>{total} open items</b>. Please <b>reply</b> to the specific "
            f"task's message with your photo so I know which one it's for.",
            parse_mode="HTML")


def register(application) -> None:
    h = application.add_handler
    # Group 1 runs alongside the main handlers; passively refreshes usernames.
    h(TypeHandler(Update, capture_user), group=1)
    # Capture the OIC's typed issue (private text, not a command) after they
    # tap Mark Incomplete. Harmlessly ignores messages when nobody's flagging.
    h(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, on_issue_reply))
    # Staff photo proof in the group completes an assigned task.
    h(MessageHandler(filters.ChatType.GROUPS & filters.PHOTO, on_group_photo))
    h(CommandHandler("start", cmd_start))
    h(CommandHandler("help", cmd_help))
    h(CommandHandler(["note", "issue"], cmd_note))
    h(CommandHandler(["mytask", "checklist_open"], cmd_mytask))
    h(CommandHandler("schedule", cmd_schedule))
    h(CommandHandler(["review", "signoff", "pending"], cmd_review))
    h(CommandHandler(["reviewweek", "weeksignoff"], cmd_reviewweek))
    h(CommandHandler(["reassign", "editschedule"], cmd_reassign))
    h(CommandHandler(["diskspace", "storage", "disk"], cmd_diskspace))
    h(CommandHandler("opener", cmd_opener))
    h(CommandHandler("closer", cmd_closer))
    h(CommandHandler("closed", cmd_closed))
    h(CommandHandler("open", cmd_open))
    h(CommandHandler("copyweek", cmd_copyweek))
    h(CommandHandler(["staff", "ids", "staffids"], cmd_staff))
    h(CommandHandler("addstaff", cmd_addstaff))
    h(CommandHandler(["syncusernames", "refreshusernames"], cmd_syncusernames))
    h(CommandHandler("removestaff", cmd_removestaff))
    h(CommandHandler("summary", cmd_summary))
    h(CommandHandler("announce", cmd_announce))
    h(CommandHandler("additem", cmd_additem))
    h(CommandHandler("checklist", cmd_checklist))
    h(CommandHandler("test", cmd_test))
    h(CallbackQueryHandler(on_callback, pattern=STAFF_CALLBACK_PATTERN))

    # ---- Owner Mode (isolated module). Adds only /setupowner + /unsetupowner
    # for now; cannot affect staff handlers. ----
    from app.owner import handlers as owner_handlers
    owner_handlers.register(application)
