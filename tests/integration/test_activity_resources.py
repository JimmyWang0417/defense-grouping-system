"""Editing an existing activity must never rewrite the content of a plan."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx

from defense_grouping.client.api_client import ApiClient
from defense_grouping.client.session import MemoryRefreshTokenStore
from defense_grouping.client.views.activity_wizard import ActivityWizardView
from tests.client.test_interactive_views import FakePage, page
from tests.integration.conftest import INTEGRATION_PASSWORD
from tests.integration.schedule_support import create_ready_plan
from tests.integration.test_record_workbooks import book, cell, preview
from tests.integration.test_reschedule_requests import published_assignment


async def test_resource_scope_and_stale_room_selection(master_harness, configured_schedule):
    h = master_harness
    path = f"/api/v1/activities/{configured_schedule.activity_id}"
    headers = await h.headers()
    denied = await h.client.get(f"{path}/resources", headers=await h.headers("other-admin"))
    assert denied.status_code == 403
    original = await h.client.get(f"{path}/resources", headers=headers)
    rooms = [str(key) for key in configured_schedule.room_ids]
    assert set(original.json()["selected_room_ids"]) == set(rooms)
    assert not original.json()["used_room_ids"]
    update = await h.client.put(
        f"{path}/rooms", headers=headers, json={"room_ids": rooms[:1], "expected_room_ids": rooms}
    )
    assert update.status_code == 200
    stale = await h.client.put(
        f"{path}/rooms", headers=headers, json={"room_ids": rooms[1:], "expected_room_ids": rooms}
    )
    assert stale.status_code == 409
    latest = (await h.client.get(f"{path}/resources", headers=headers)).json()
    assert latest["selected_room_ids"] == rooms[:1]
    assert len(latest["rooms"]) == 2


async def test_existing_plan_blocks_edit_delete_and_detach_in_every_state(
    master_harness, configured_schedule
):
    h = master_harness
    path = f"/api/v1/activities/{configured_schedule.activity_id}"
    headers, plan = await create_ready_plan(h, configured_schedule)
    group = plan["groups"][0]
    plan_path = f"/api/v1/plans/{plan['id']}"
    for action in (None, "publish", "withdraw"):
        if action:
            response = await h.client.post(f"{plan_path}/{action}", headers=headers)
            assert response.status_code == 200, response.text
        resources = (await h.client.get(f"{path}/resources", headers=headers)).json()
        slot = next(s for s in resources["slots"] if s["id"] == group["slot_id"])
        assert slot["lock_reason"]
        assert group["room_id"] in resources["used_room_ids"]
        update = await h.client.put(
            f"{path}/slots/{slot['id']}", headers=headers, json={**slot, "max_groups": 5}
        )
        assert update.status_code == 409
        assert "调整时间" in update.json()["error"]["message"]
        delete = await h.client.delete(f"{path}/slots/{slot['id']}", headers=headers)
        assert delete.status_code == 409
        remove = await h.client.put(
            f"{path}/rooms",
            headers=headers,
            json={
                "room_ids": [
                    uid for uid in resources["selected_room_ids"] if uid != group["room_id"]
                ]
            },
        )
        assert remove.status_code == 409
        assert (await h.client.delete(path, headers=headers)).status_code == 409
        new = (await h.client.get(f"{path}/resources", headers=headers)).json()
        assert new == resources
    # A room that has never been used may still be deselected.
    allowed = await h.client.put(
        f"{path}/rooms", headers=headers, json={"room_ids": [group["room_id"]]}
    )
    assert allowed.status_code == 200


async def test_pending_request_keeps_requested_slot(master_harness, configured_schedule):
    h = master_harness
    headers, teacher, _, _, target_path, uid = await published_assignment(h, configured_schedule)
    submit = await h.client.post(
        f"{target_path}/reschedule-requests",
        headers=teacher,
        json={"requested_slot_id": uid, "reason": "上午有课，需要调时"},
    )
    assert submit.status_code == 201
    path = f"/api/v1/activities/{configured_schedule.activity_id}"
    resources = (await h.client.get(f"{path}/resources", headers=headers)).json()
    slot = next(s for s in resources["slots"] if s["id"] == uid)
    assert "调时" in slot["lock_reason"]
    response = await h.client.delete(f"{path}/slots/{uid}", headers=headers)
    assert response.status_code == 409
    response = await h.client.put(
        f"{path}/slots/{uid}", headers=headers, json={**slot, "date": "2026-12-12"}
    )
    assert response.status_code == 409

    reviewed = await h.client.post(
        f"/api/v1/reschedule-requests/{submit.json()['id']}/review",
        headers=headers,
        json={"decision": "rejected", "note": "教师保留原时段"},
    )
    assert reviewed.status_code == 200
    released = await h.client.put(
        f"{path}/slots/{uid}", headers=headers, json={**slot, "date": "2026-12-12"}
    )
    assert released.status_code == 200
    stale = await h.client.delete(
        f"{path}/slots/{uid}", headers=headers, params={"version": slot["version"]}
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "optimistic_lock_conflict"


async def test_exception_cannot_be_reassigned_by_editing_its_slot(
    master_harness, configured_schedule
):
    h = master_harness
    headers = await h.headers()
    path = f"/api/v1/activities/{configured_schedule.activity_id}"
    slot = (await h.client.get(f"{path}/slots", headers=headers)).json()[0]
    response = await h.client.post(
        "/api/v1/exceptions",
        headers=headers,
        json={
            "activity_id": str(configured_schedule.activity_id),
            "subject_type": "person_slot",
            "constraint_code": "course_conflict",
            "person_id": str(configured_schedule.teacher_ids[0]),
            "slot_id": slot["id"],
            "reason": "本次课程已经由其他教师代课",
            "expires_at": (datetime.now(UTC) + timedelta(days=2)).isoformat(),
        },
    )
    assert response.status_code == 201, response.text
    update = await h.client.put(
        f"{path}/slots/{slot['id']}", headers=headers, json={**slot, "date": "2026-10-16"}
    )
    assert update.status_code == 409
    assert update.json()["error"]["code"] == "slot_exception_in_use"
    latest = (await h.client.get(f"{path}/resources", headers=headers)).json()["slots"][0]
    assert "例外" in latest["lock_reason"]
    assert latest["date"] == slot["date"]


async def test_custom_time_in_draft_cannot_be_overwritten_as_a_standard_slot(
    master_harness, configured_schedule
):
    h = master_harness
    headers, _, plan, _, _, _ = await published_assignment(h, configured_schedule)
    manual = {"date": "2026-10-12", "start_time": "13:15", "end_time": "15:15"}
    response = await h.client.patch(
        f"/api/v1/plans/{plan['id']}/groups/{plan['groups'][0]['id']}",
        headers=headers,
        json={"version": plan["version"], "create_draft": True, "custom_time": manual},
    )
    assert response.status_code == 200, response.text
    path = f"/api/v1/activities/{configured_schedule.activity_id}/slots"
    create = await h.client.post(path, headers=headers, json={**manual, "max_groups": 8})
    assert create.status_code == 409
    assert create.json()["error"]["code"] == "slot_in_use"
    assert len((await h.client.get(path, headers=headers)).json()) == 2


async def test_plan_created_after_slot_workbook_preview_blocks_confirm(
    master_harness, configured_schedule
):
    h = master_harness
    headers = await h.headers()
    exported = await book(h, headers, "slot")
    for idx in (2, 3):
        cell(exported.active, "最大组数", idx).value = 4
    checked = await preview(h, headers, "slot", exported)
    assert checked["status"] == "ready" and checked["updates"] == 2
    await create_ready_plan(h, configured_schedule)
    confirmation = await h.client.post(f"/api/v1/imports/{checked['id']}/confirm", headers=headers)
    assert confirmation.status_code == 409
    assert "调整时间" in confirmation.json()["error"]["message"]
    rejected = await preview(h, headers, "slot", exported)
    assert rejected["status"] == "failed"
    assert "调整时间" in rejected["issues"][0]["message"]
    latest = await book(h, headers, "slot")
    assert all(str(cell(latest.active, "最大组数", idx).value) == "1" for idx in (2, 3))


async def test_activity_resource_editor_with_scoped_api(master_harness, configured_schedule):
    h = master_harness
    api = ApiClient(
        "http://testserver",
        token_store=MemoryRefreshTokenStore(),
        transport=httpx.ASGITransport(app=h.app),
    )
    try:
        session = await api.login("academic-admin", INTEGRATION_PASSWORD)
        session.selected_activity_id = str(configured_schedule.activity_id)
        wizard = ActivityWizardView(page(FakePage()), api, session)
        wizard.name.value = "尚未提交的新活动"
        await wizard.open_resources()
        editor = wizard.resources
        assert editor.root.visible
        assert len(editor.slots) == 2
        assert all(box.value for box in editor.room_boxes.values())
        editor.edit_slot()
        editor.day.value = "2026-10-12"
        editor.start.value = "09:00"
        editor.end.value = "10:30"
        await editor.save_slot()
        assert editor.slot_feedback.error and len(editor.slots) == 2
        editor.start.value = "12:00"
        editor.end.value = "14:00"
        await editor.save_slot()
        assert len(editor.slots) == 3
        slot = editor.slots[-1]
        editor.edit_slot(slot)
        editor.end.value = "14:15"
        await editor.save_slot()
        assert editor.slots[-1]["end_time"].startswith("14:15")
        assert editor.slots[-1]["version"] == slot["version"] + 1
        first = str(configured_schedule.room_ids[0])
        editor.room_boxes[first].value = False
        await editor.save_rooms()
        assert not editor.room_feedback.error
        assert "已保存" in editor.room_feedback.message
        await editor.load()
        assert not editor.room_boxes[first].value
        assert len(editor.slots) == 3
        editor.ask_delete(editor.slots[-1])
        await editor.delete_slot()
        assert len(editor.slots) == 2
        wizard.close_resources()
        assert wizard.name.value == "尚未提交的新活动"
        assert not editor.root.visible
    finally:
        await api.close()
