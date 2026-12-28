"""Evidence delivery: >10 photos split into labelled 'part k/n' albums so one
submission in two albums never looks like a duplicate send."""
import pytest

from app.services import evidence_delivery as ed


def _ev(i):
    return {
        "Evidence ID": f"EV{i}", "Task ID": "T1", "Task Item ID": f"I{i}",
        "Drive File ID": f"file{i}", "Evidence Type": "Live Camera Photo",
        "Uploaded At": f"2026-12-20T13:00:{i:02d}",
    }


@pytest.mark.asyncio
async def test_more_than_ten_photos_split_into_labelled_parts(monkeypatch):
    groups = []  # each entry = list of (caption) for one media group

    async def fake_send_media_group(target, media):
        groups.append([m.caption for m in media])
        return [type("M", (), {"message_id": 100 + len(groups)})()]

    monkeypatch.setattr(ed.notify, "send_media_group", fake_send_media_group)
    monkeypatch.setattr(ed.storage_service, "read_bytes", lambda fid: b"img")
    monkeypatch.setattr("app.repositories.evidence_repo.for_date",
                        lambda d: [_ev(i) for i in range(12)])
    monkeypatch.setattr("app.repositories.task_repo.get",
                        lambda tid: {"Assigned Staff Name": "Allyssa",
                                     "Checklist Type": "Closing Check"})

    sent = await ed.send_evidence("2026-12-20", to_chat_id=999)

    assert sent == 12
    assert len(groups) == 2                 # 10 + 2
    assert len(groups[0]) == 10 and len(groups[1]) == 2
    # The album's visible caption (first photo) is tagged as a part.
    assert "part 1/2" in groups[0][0]
    assert "part 2/2" in groups[1][0]
    # Only the first photo of each album carries the part tag.
    assert "part" not in groups[0][1]


@pytest.mark.asyncio
async def test_ten_or_fewer_photos_have_no_part_label(monkeypatch):
    groups = []

    async def fake_send_media_group(target, media):
        groups.append([m.caption for m in media])
        return [type("M", (), {"message_id": 1})()]

    monkeypatch.setattr(ed.notify, "send_media_group", fake_send_media_group)
    monkeypatch.setattr(ed.storage_service, "read_bytes", lambda fid: b"img")
    monkeypatch.setattr("app.repositories.evidence_repo.for_date",
                        lambda d: [_ev(i) for i in range(5)])
    monkeypatch.setattr("app.repositories.task_repo.get",
                        lambda tid: {"Assigned Staff Name": "Allyssa",
                                     "Checklist Type": "Closing Check"})

    sent = await ed.send_evidence("2026-12-20", to_chat_id=999)
    assert sent == 5
    assert len(groups) == 1
    assert all("part" not in c for c in groups[0])
