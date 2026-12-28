"""Two-tier sign-off: on every submission BOTH the OIC and the admin get the
evidence pushed immediately, each with verify buttons (OIC tier-1, admin final)."""
import pytest

from app.services import summary_service as ss


class _S:
    admin_telegram_user_id = 999
    staff_group_chat_id = 111


@pytest.mark.asyncio
async def test_submission_pushes_evidence_and_buttons_to_both(monkeypatch):
    sent = []  # (chat_id, has_buttons)

    async def fake_send(chat, text, reply_markup=None, **kw):
        sent.append((chat, reply_markup is not None))

    async def fake_evidence(date_iso, ct=None, to_chat_id=None, collect_ids=None):
        sent.append((("EVIDENCE", to_chat_id), False))
        return 1

    monkeypatch.setattr(ss.notify, "send_message", fake_send)
    monkeypatch.setattr("app.services.evidence_delivery.send_evidence", fake_evidence)
    monkeypatch.setattr(ss.reviews, "add", lambda tid, reason: {"Review ID": "RV1"})
    monkeypatch.setattr(ss, "get_settings", lambda: _S())
    # OIC (Angel, tg 555) is distinct from the admin (999).
    monkeypatch.setattr(ss.staff_repo, "oversight_target", lambda tg: (555, "Angel", False))
    monkeypatch.setattr("app.repositories.evidence_repo.for_task", lambda tid: [])
    monkeypatch.setattr("app.repositories.task_repo.items_for", lambda tid: [])

    task = {"Task ID": "T1", "Date": "2026-11-18", "Checklist Type": "Closing Check",
            "Assigned Staff Name": "Carol", "Assigned Telegram User ID": "200",
            "Submitted At": "2026-11-18T23:00:00", "Checklist Result": "All Complete"}
    await ss.notify_submission(task, "Complete")

    chats_with_buttons = [c for c, b in sent if b]
    assert 555 in chats_with_buttons              # OIC got verify buttons
    assert 999 in chats_with_buttons              # admin got final-verify buttons
    # Evidence was pushed to BOTH the OIC and the admin.
    ev_targets = [c[1] for c, b in sent if isinstance(c, tuple) and c[0] == "EVIDENCE"]
    assert 555 in ev_targets and 999 in ev_targets


@pytest.mark.asyncio
async def test_admin_review_card_message_id_is_stored(monkeypatch):
    # The admin's single review card id is remembered so later steps edit it in
    # place (no duplicate button messages the admin could tap twice).
    class _Msg:
        message_id = 4242

    async def fake_send(chat, text, reply_markup=None, **kw):
        return _Msg() if reply_markup is not None else None

    async def fake_evidence(date_iso, ct=None, to_chat_id=None, collect_ids=None):
        return 1

    monkeypatch.setattr(ss.notify, "send_message", fake_send)
    monkeypatch.setattr("app.services.evidence_delivery.send_evidence", fake_evidence)
    monkeypatch.setattr(ss.reviews, "add", lambda tid, reason: {"Review ID": "RV1"})
    monkeypatch.setattr(ss, "get_settings", lambda: _S())
    monkeypatch.setattr(ss.staff_repo, "oversight_target", lambda tg: (555, "Angel", False))
    monkeypatch.setattr("app.repositories.evidence_repo.for_task", lambda tid: [])
    monkeypatch.setattr("app.repositories.task_repo.items_for", lambda tid: [])
    updates = {}
    monkeypatch.setattr("app.repositories.task_repo.update",
                        lambda tid, ch: updates.setdefault(tid, {}).update(ch))

    task = {"Task ID": "T1", "Date": "2026-11-18", "Checklist Type": "Closing Check",
            "Assigned Staff Name": "Carol", "Assigned Telegram User ID": "200",
            "Submitted At": "2026-11-18T23:00:00", "Checklist Result": "All Complete"}
    await ss.notify_submission(task, "Complete")
    assert updates.get("T1", {}).get("Admin Review Msg ID") == "4242"


def test_admin_review_buttons_expose_decision_actions():
    from app.telegram import keyboards
    kb = keyboards.admin_review_buttons("RV1")
    datas = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "rev:ok:RV1" in datas        # approve / final sign-off
    assert "rev:reup:RV1" in datas      # ask for re-upload in group
    assert "rev:notdone:RV1" in datas   # mark not done
    assert "rev:view:RV1" in datas      # resend evidence


@pytest.mark.asyncio
async def test_request_reupload_posts_tagged_group_message(monkeypatch):
    from app.services import task_service as ts
    sent = []

    async def fake_send(chat, text, **kw):
        sent.append((chat, text))

    monkeypatch.setattr(ts.notify, "send_message", fake_send)
    monkeypatch.setattr(ts, "get_settings", lambda: _S())
    monkeypatch.setattr(ts, "with_mention", lambda t: {"_assignee_mention": "@carol"})
    updates = {}
    monkeypatch.setattr(ts.task_repo, "update",
                        lambda tid, ch: updates.__setitem__(tid, ch))

    await ts.request_reupload_in_group(
        {"Task ID": "T1", "Checklist Type": "Closing Check", "Assigned Staff Name": "Carol"})
    assert sent and sent[0][0] == _S.staff_group_chat_id
    assert "@carol" in sent[0][1] and "re-upload" in sent[0][1].lower()
    assert updates["T1"]["Review Required"] is True


@pytest.mark.asyncio
async def test_reupload_message_names_date_and_flagged_item(monkeypatch):
    from app.services import task_service as ts
    sent = []

    async def fake_send(chat, text, **kw):
        sent.append(text)

    monkeypatch.setattr(ts.notify, "send_message", fake_send)
    monkeypatch.setattr(ts, "get_settings", lambda: _S())
    monkeypatch.setattr(ts, "with_mention", lambda t: {"_assignee_mention": "@carol"})
    monkeypatch.setattr(ts.task_repo, "update", lambda tid, ch: None)
    monkeypatch.setattr("app.repositories.evidence_repo.for_task",
                        lambda tid: [{"Task Item ID": "I1", "Blank Photo": True}])
    monkeypatch.setattr(ts.task_repo, "get_item",
                        lambda iid: {"Item Name": "Take Photo of Store after Lock-up"})
    monkeypatch.setattr(ts, "missing_items", lambda tid: [])

    await ts.request_reupload_in_group(
        {"Task ID": "T1", "Checklist Type": "Closing Check",
         "Date": "2026-11-18", "Assigned Staff Name": "Carol"})
    msg = sent[0]
    assert "Take Photo of Store after Lock-up" in msg   # specific item
    assert "blank" in msg.lower()                        # the reason
    assert ("2026" in msg or "Nov" in msg)              # the date
    assert "@carol" in msg                               # tagged assignee


@pytest.mark.asyncio
async def test_clear_admin_card_removes_buttons_on_stored_card(monkeypatch):
    # When the admin signs off from a DIFFERENT message (e.g. the small card that
    # 'Resend Evidence' spawns), the official review card must still get its buttons
    # cleared so none dangle after sign-off.
    from app.telegram import handlers as h
    edits = []

    async def fake_edit(chat, mid, text, reply_markup=None):
        edits.append((chat, mid, text, reply_markup))

    monkeypatch.setattr(h.notify, "edit_message", fake_edit)

    task = {"Admin Review Msg ID": "100"}
    await h._clear_admin_card(task, 999, "✅ signed", except_msg_id=555)
    assert edits == [(999, 100, "✅ signed", None)]  # stored card cleared, no buttons


@pytest.mark.asyncio
async def test_clear_admin_card_skips_when_tapped_card_is_the_stored_one(monkeypatch):
    # If the admin tapped the official card itself, the main edit already handled it —
    # don't edit it twice.
    from app.telegram import handlers as h
    edits = []

    async def fake_edit(chat, mid, text, reply_markup=None):
        edits.append(mid)

    monkeypatch.setattr(h.notify, "edit_message", fake_edit)

    task = {"Admin Review Msg ID": "100"}
    await h._clear_admin_card(task, 999, "✅ signed", except_msg_id=100)
    assert edits == []  # same message → no-op


@pytest.mark.asyncio
async def test_clear_admin_card_noop_without_stored_id(monkeypatch):
    from app.telegram import handlers as h
    called = []

    async def fake_edit(chat, mid, text, reply_markup=None):
        called.append(mid)

    monkeypatch.setattr(h.notify, "edit_message", fake_edit)
    await h._clear_admin_card({}, 999, "✅ signed", except_msg_id=555)
    assert called == []


def test_pending_admin_signoffs_filters_and_sorts(monkeypatch):
    from app import clock, constants
    from app.services import summary_service as ss

    today = clock.today().isoformat()
    old = "2000-01-01"
    tasks = [
        # Awaiting sign-off: submitted, no Admin Verified At.
        {"Task ID": "A", "Date": today, "Checklist Type": "Closing Check",
         "Original Submission Status": constants.SUB_ON_TIME, "Admin Verified At": ""},
        {"Task ID": "B", "Date": today, "Checklist Type": "Opening Check",
         "Original Submission Status": constants.SUB_LATE, "Admin Verified At": ""},
        # Already signed off → excluded.
        {"Task ID": "C", "Date": today, "Checklist Type": "Opener Handover",
         "Original Submission Status": constants.SUB_ON_TIME,
         "Admin Verified At": "2026-01-01T10:00:00"},
        # Not submitted yet → excluded.
        {"Task ID": "D", "Date": today, "Checklist Type": "Opening Check",
         "Original Submission Status": constants.SUB_PENDING, "Admin Verified At": ""},
        # Too old (evidence purged) → excluded.
        {"Task ID": "E", "Date": old, "Checklist Type": "Closing Check",
         "Original Submission Status": constants.SUB_ON_TIME, "Admin Verified At": ""},
    ]
    monkeypatch.setattr("app.repositories.task_repo.all_unresolved", lambda: tasks)
    out = ss.pending_admin_signoffs()
    ids = [t["Task ID"] for t in out]
    # Only A and B qualify; Opening (B) sorts before Closing (A) on the same date.
    assert ids == ["B", "A"]


@pytest.mark.asyncio
async def test_push_pending_signoffs_all_caught_up(monkeypatch):
    from app.services import summary_service as ss
    sent = []

    async def fake_send(chat, text, reply_markup=None, **kw):
        sent.append(text)

    monkeypatch.setattr(ss.notify, "send_message", fake_send)
    monkeypatch.setattr(ss, "pending_admin_signoffs", lambda **kw: [])
    n = await ss.push_pending_signoffs(to_chat_id=999)
    assert n == 0
    assert any("caught up" in t.lower() for t in sent)


@pytest.mark.asyncio
async def test_push_pending_signoffs_pushes_each_card(monkeypatch):
    from app.services import summary_service as ss
    headers = []
    pushed = []

    async def fake_send(chat, text, reply_markup=None, **kw):
        headers.append(text)

    async def fake_decision(task):
        pushed.append(task["Task ID"])

    monkeypatch.setattr(ss.notify, "send_message", fake_send)
    monkeypatch.setattr(ss, "send_admin_decision", fake_decision)
    monkeypatch.setattr(ss, "pending_admin_signoffs",
                        lambda **kw: [{"Task ID": "A"}, {"Task ID": "B"}])
    n = await ss.push_pending_signoffs(to_chat_id=999)
    assert n == 2
    assert pushed == ["A", "B"]
    assert any("2 submissions awaiting" in t for t in headers)


def test_weekly_signoff_status_and_text(monkeypatch):
    from datetime import date
    from app import constants
    from app.services import summary_service as ss

    monday = date(2026, 12, 21)  # a Monday
    by_date = {
        "2026-12-21": [  # all signed
            {"Task ID": "a", "Original Submission Status": constants.SUB_ON_TIME,
             "Admin Verified At": "x", "Checklist Type": "Opening Check"}],
        "2026-12-23": [  # one signed, one pending
            {"Task ID": "b", "Original Submission Status": constants.SUB_ON_TIME,
             "Admin Verified At": "x", "Checklist Type": "Opening Check"},
            {"Task ID": "c", "Original Submission Status": constants.SUB_LATE,
             "Admin Verified At": "", "Checklist Type": "Closing Check"}],
    }
    monkeypatch.setattr("app.repositories.task_repo.for_date",
                        lambda d: by_date.get(d.isoformat(), []))

    days = ss.weekly_signoff_status(monday)
    assert len(days) == 7
    assert len(days[0]["signed"]) == 1 and len(days[0]["pending"]) == 0   # Mon
    assert len(days[2]["pending"]) == 1                                   # Wed

    text = ss.build_weekly_signoff_text(days)
    assert "Weekly sign-off summary" in text
    assert "✅ Mon Dec 21" in text
    assert "⚠️ Wed Dec 23" in text
    assert "1</b> still awaiting" in text          # exactly one pending all week
    assert "/reviewweek" in text


def test_build_weekly_text_all_signed_shows_celebration(monkeypatch):
    from datetime import date, timedelta
    from app.services import summary_service as ss
    monday = date(2026, 12, 21)
    days = [{"date": monday + timedelta(days=i), "submitted": [], "signed": [], "pending": []}
            for i in range(7)]
    text = ss.build_weekly_signoff_text(days)
    assert "Everything this week is signed off" in text
    assert "/reviewweek" not in text


@pytest.mark.asyncio
async def test_push_week_signoffs_uses_week_scope(monkeypatch):
    from app.services import summary_service as ss
    captured = {}

    async def fake_cards(pending, to_chat_id, max_cards, again_cmd):
        captured["again_cmd"] = again_cmd
        captured["pending"] = pending
        return len(pending)

    monkeypatch.setattr(ss, "_push_signoff_cards", fake_cards)
    monkeypatch.setattr(ss, "pending_signoffs_for_week", lambda: [{"Task ID": "W"}])
    n = await ss.push_week_signoffs(to_chat_id=999)
    assert n == 1
    assert captured["again_cmd"] == "/reviewweek"
    assert captured["pending"] == [{"Task ID": "W"}]


@pytest.mark.asyncio
async def test_single_tier_when_oic_is_admin(monkeypatch):
    sent = []

    async def fake_send(chat, text, reply_markup=None, **kw):
        sent.append((chat, reply_markup is not None))

    async def fake_evidence(date_iso, ct=None, to_chat_id=None, collect_ids=None):
        sent.append((("EVIDENCE", to_chat_id), False))
        return 1

    monkeypatch.setattr(ss.notify, "send_message", fake_send)
    monkeypatch.setattr("app.services.evidence_delivery.send_evidence", fake_evidence)
    monkeypatch.setattr(ss.reviews, "add", lambda tid, reason: {"Review ID": "RV1"})
    monkeypatch.setattr(ss, "get_settings", lambda: _S())
    # No distinct OIC → everything routes to the admin only.
    monkeypatch.setattr(ss.staff_repo, "oversight_target", lambda tg: (999, "Admin", True))
    monkeypatch.setattr("app.repositories.evidence_repo.for_task", lambda tid: [])
    monkeypatch.setattr("app.repositories.task_repo.items_for", lambda tid: [])

    task = {"Task ID": "T1", "Date": "2026-11-18", "Checklist Type": "Closing Check",
            "Assigned Staff Name": "Angel", "Assigned Telegram User ID": "555",
            "Submitted At": "2026-11-18T23:00:00", "Checklist Result": "All Complete"}
    await ss.notify_submission(task, "Complete")

    ev_targets = [c[1] for c, b in sent if isinstance(c, tuple) and c[0] == "EVIDENCE"]
    assert ev_targets == [999]                    # only the admin, once
