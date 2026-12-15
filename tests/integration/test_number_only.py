from __future__ import annotations

from defense_grouping.master_data.schemas import StudentUpdate
from tests.integration.test_master_data_api import create_major_and_direction, create_teacher


async def test_numeric_advisor_number_never_falls_back_to_a_teacher_key(master_harness) -> None:
    h = master_harness
    headers = await h.headers()
    major, _ = await create_major_and_direction(h, headers)
    first = await create_teacher(h, headers, "000001")
    payload = {
        "student_number": "00001001",
        "name": "测试学生",
        "department_id": str(h.department_id),
        "major_id": major["id"],
        "grade": "2026",
        "advisor_id": first["id"],
        "number_only": True,
    }
    failed = await h.client.post("/api/v1/students", headers=headers, json=payload)
    assert (
        failed.status_code == 422
        and failed.json()["error"]["code"] == "advisor_department_mismatch"
    )
    # An old API client that passed an internal ID as a string remains valid.
    payload.pop("number_only")
    created = await h.client.post("/api/v1/students", headers=headers, json=payload)
    assert created.status_code == 201, created.text
    original = created.json()
    assert original["advisor_number"] == "000001"
    url = f"/api/v1/students/{original['id']}"
    change = {"version": original["version"], "advisor_id": first["id"], "number_only": True}
    refused = await h.client.patch(url, headers=headers, json=change)
    assert refused.status_code == 422
    second = await create_teacher(h, headers, first["id"])
    changed = await h.client.patch(url, headers=headers, json=change)
    assert changed.status_code == 200, changed.text
    assert changed.json()["advisor_id"] == second["id"]
    assert "number_only" not in StudentUpdate.model_validate(change).model_dump()
    back = await h.client.patch(
        url,
        headers=headers,
        json={**change, "version": changed.json()["version"], "advisor_id": "000001"},
    )
    assert back.json()["advisor_id"] == first["id"]
    # An explicit integer ID still selects that record even after a number collides with it.
    old_client = await h.client.patch(
        url,
        headers=headers,
        json={"version": back.json()["version"], "advisor_id": int(first["id"])},
    )
    assert old_client.json()["advisor_id"] == first["id"]


async def test_course_and_leave_strict_numbers_handle_missing_and_colliding_ids(
    master_harness, configured_schedule
) -> None:
    h = master_harness
    headers = await h.headers()
    teacher_id = configured_schedule.teacher_ids[0]
    student_id = configured_schedule.student_ids[0]
    body = {
        "department_id": h.department_id,
        "starts_at": "2026-09-18T08:30:00+08:00",
        "ends_at": "2026-09-18T10:00:00+08:00",
        "number_only": True,
    }
    course = {**body, "person_type": "teacher", "person_id": str(teacher_id)}
    leave = {**body, "person_type": "student", "person_id": student_id, "reason": "课程请假"}
    for path, payload in (("occupancies", course), ("leaves", leave)):
        response = await h.client.post(f"/api/v1/{path}", headers=headers, json=payload)
        assert (
            response.status_code == 422
            and response.json()["error"]["code"] == "person_department_mismatch"
        )
        results = await h.client.get(f"/api/v1/{path}", headers=headers)
        assert results.json()["total"] == 0

    other = await create_teacher(h, headers, str(teacher_id))
    recorded = await h.client.post("/api/v1/occupancies", headers=headers, json=course)
    assert recorded.status_code == 201
    assert recorded.json()["person_id"] == other["id"]
    assert recorded.json()["person_number"] == str(teacher_id)
    leave["person_id"] = "SCHED-S001"
    saved = await h.client.post("/api/v1/leaves", headers=headers, json=leave)
    assert saved.status_code == 201, saved.text
    assert saved.json()["person_id"] == str(student_id)
    assert saved.json()["person_number"] == "SCHED-S001"
