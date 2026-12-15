from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from defense_grouping.db.types import PersonType
from defense_grouping.models.availability import CourseOccupancy
from defense_grouping.models.defense import DefenseSlot
from tests.integration.schedule_support import create_ready_plan


async def published_assignment(harness, schedule):
    admin, ready = await create_ready_plan(harness, schedule)
    client = harness.client
    published = await client.post(f"/api/v1/plans/{ready['id']}/publish", headers=admin)
    assert published.status_code == 200, published.text
    teacher = await harness.headers("teacher-user")
    assignments = await client.get("/api/v1/teacher/schedule", headers=teacher)
    assert assignments.status_code == 200, assignments.text
    assignment = assignments.json()[0]
    path = f"/api/v1/teacher/assignments/{assignment['panel_assignment_id']}"
    slots = await client.get(f"{path}/reschedule-options", headers=teacher)
    assert len(slots.json()) == 1
    return admin, teacher, published.json(), assignment, path, slots.json()[0]["id"]


@pytest.mark.asyncio
async def test_approved_request_controls_draft_and_changes_visible_schedule(
    master_harness, configured_schedule
) -> None:
    h = master_harness
    client = h.client
    admin, teacher, original, old_assignment, path, target = await published_assignment(
        h, configured_schedule
    )
    generic_response = await client.post(f"/api/v1/plans/{original['id']}/copy", headers=admin)
    generic = generic_response.json()
    group = generic["groups"][0]
    payload = {"version": generic["version"], "slot_id": target}
    adjusted = await client.patch(
        f"/api/v1/plans/{generic['id']}/groups/{group['id']}", headers=admin, json=payload
    )
    assert adjusted.status_code == 200, adjusted.text
    assert adjusted.json()["groups"][0]["slot_id"] == target

    submit_path = f"{path}/reschedule-requests"
    a, b = await asyncio.gather(
        *(
            client.post(
                submit_path,
                headers=teacher,
                json={
                    "requested_slot_id": target,
                    "reason": "原时段有课",
                },
            )
            for _ in range(2)
        )
    )
    assert sorted([a.status_code, b.status_code]) == [201, 409]
    item = (a if a.status_code == 201 else b).json()
    assert item["status"] == "pending"
    request_path = f"/api/v1/reschedule-requests/{item['id']}"
    denied = await client.post(f"{request_path}/draft", headers=admin)
    assert denied.json()["error"]["code"] == "reschedule_not_approved"
    teacher_review = await client.post(
        f"{request_path}/review", headers=teacher, json={"decision": "approved"}
    )
    assert teacher_review.status_code == 403
    outsider = await client.post(
        f"{request_path}/review",
        headers=await h.headers("other-admin"),
        json={"decision": "approved"},
    )
    assert outsider.status_code == 404
    approved = await client.post(
        f"{request_path}/review", headers=admin, json={"decision": "approved", "note": "同意"}
    )
    assert approved.status_code == 200, approved.text
    result_a, result_b = await asyncio.gather(
        *(client.post(f"{request_path}/draft", headers=admin) for _ in range(2))
    )
    assert result_a.status_code == result_b.status_code == 200
    plan_id = result_a.json()["draft_plan_id"]
    assert result_b.json()["draft_plan_id"] == plan_id != generic["id"]
    no_change = await client.post(f"/api/v1/plans/{plan_id}/validate", headers=admin)
    assert no_change.json()["error"]["code"] == "reschedule_no_time_change"

    current = await client.get("/api/v1/teacher/schedule", headers=teacher)
    assert current.json()[0]["plan_id"] == original["id"]
    group_id = result_a.json()["draft_group_id"]
    detail = (await client.get(f"/api/v1/plans/{plan_id}", headers=admin)).json()
    async with h.database.session() as db:
        target_slot = await db.get(DefenseSlot, int(target))
        assert target_slot is not None
        local = ZoneInfo("Asia/Shanghai")
        occupancy = CourseOccupancy(
            department_id=h.department_id,
            person_type=PersonType.TEACHER,
            person_id=configured_schedule.teacher_ids[0],
            starts_at=datetime.combine(
                target_slot.slot_date, target_slot.start_time, local
            ).astimezone(UTC),
            ends_at=datetime.combine(target_slot.slot_date, target_slot.end_time, local).astimezone(
                UTC
            ),
            source_fingerprint="test-reschedule-occupied",
        )
        db.add(occupancy)
        await db.commit()
        occupancy_id = occupancy.id
    response = await client.patch(
        f"/api/v1/plans/{plan_id}/groups/{group_id}",
        headers=admin,
        json={"version": detail["version"], "slot_id": target},
    )
    assert response.json()["error"]["code"] == "plan_validation_failed"
    async with h.database.session() as db:
        occupancy = await db.get(CourseOccupancy, occupancy_id)
        assert occupancy is not None
        await db.delete(occupancy)
        await db.commit()
    edited = await client.patch(
        f"/api/v1/plans/{plan_id}/groups/{group_id}",
        headers=admin,
        json={"version": detail["version"], "slot_id": target},
    )
    assert edited.status_code == 200, edited.text
    valid = await client.post(f"/api/v1/plans/{plan_id}/validate", headers=admin)
    assert valid.status_code == 200, valid.text
    published = await client.post(f"/api/v1/plans/{plan_id}/publish", headers=admin)
    assert published.status_code == 200, published.text
    current = (await client.get("/api/v1/teacher/schedule", headers=teacher)).json()[0]
    assert current["plan_id"] == plan_id
    assert current["start_time"] != old_assignment["start_time"]
    assert current["confirmation_status"] == "pending"
    history = (await client.get("/api/v1/teacher/reschedule-requests", headers=teacher)).json()
    assert len(history) == 1
    assert history[0]["status"] == "applied"
    assert history[0]["applied_slot_label"] == history[0]["requested_slot_label"]
    assert history[0]["draft_plan_version"] == published.json()["version_number"]
    old = await client.get(f"/api/v1/plans/{original['id']}", headers=admin)
    assert old.json()["status"] == "archived"
    assert old.json()["groups"][0]["slot_id"] != target


@pytest.mark.asyncio
async def test_rejection_and_withdrawal_keep_request_history(
    master_harness, configured_schedule
) -> None:
    h = master_harness
    client = h.client
    admin, teacher, original, _assignment, path, target = await published_assignment(
        h, configured_schedule
    )
    slot_response = await client.put(
        f"/api/v1/activities/{configured_schedule.activity_id}/slots/{original['groups'][0]['slot_id']}",
        headers=admin,
        json={
            "date": "2026-10-13",
            "start_time": "08:00",
            "end_time": "10:00",
            "max_groups": 1,
            "version": 1,
        },
    )
    assert slot_response.json()["error"]["code"] == "published_slot_immutable"

    async def submit():
        response = await client.post(
            f"{path}/reschedule-requests",
            headers=teacher,
            json={"requested_slot_id": target, "reason": "改期请求"},
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    rejected_id = await submit()
    review_path = f"/api/v1/reschedule-requests/{rejected_id}/review"
    no_note = await client.post(review_path, headers=admin, json={"decision": "rejected"})
    assert no_note.status_code == 422
    rejected = await client.post(
        review_path,
        headers=admin,
        json={"decision": "rejected", "note": "评委时间冲突"},
    )
    assert rejected.status_code == 200
    pending_id = await submit()
    await client.post(f"/api/v1/plans/{original['id']}/withdraw", headers=admin)
    history = (await client.get("/api/v1/teacher/reschedule-requests", headers=teacher)).json()
    by_id = {item["id"]: item for item in history}
    assert by_id[rejected_id]["review_note"] == "评委时间冲突"
    assert by_id[pending_id]["status"] == "superseded"
