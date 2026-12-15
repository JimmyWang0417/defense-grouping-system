from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from defense_grouping.client.api_client import ApiClient
from defense_grouping.client.session import MemoryRefreshTokenStore
from defense_grouping.client.views.availability import AvailabilityView
from defense_grouping.models.availability import RoomAvailability
from defense_grouping.models.master import Student, Teacher
from tests.client.test_interactive_views import FakePage, page
from tests.integration.conftest import INTEGRATION_PASSWORD


def interval(department: int) -> dict[str, object]:
    return {
        "department_id": department,
        "person_type": "teacher",
        "person_id": "SCHED-T001",
        "number_only": True,
        "starts_at": "2026-12-23T08:30:00+08:00",
        "ends_at": "2026-12-23T10:30:00+08:00",
    }


@pytest.mark.parametrize("resource", ["occupancies", "leaves"])
async def test_interval_patch_number_scope_overlap_and_versions(
    master_harness, configured_schedule, resource
):
    h = master_harness
    headers = await h.headers()
    foreign = await h.headers("other-admin")
    url = "/api/v1/" + resource
    record = interval(h.department_id)
    if resource == "leaves":
        record["reason"] = "学院会议"
    created = await h.client.post(url, headers=headers, json=record)
    assert created.status_code == 201, created.text
    row = created.json()
    edit_url = f"{url}/{row['id']}"
    assert (await h.client.post(url, headers=headers, json=record)).status_code == 409
    second = await h.client.post(
        url,
        headers=headers,
        json={**record, "starts_at": record["ends_at"], "ends_at": "2026-12-23T11:00:00+08:00"},
    )
    assert second.status_code == 201
    body = {"version": row["version"], "ends_at": "2026-12-23T10:31:00+08:00"}
    assert (await h.client.patch(edit_url, headers=headers, json=body)).status_code == 409
    assert (await h.client.patch(edit_url, headers=foreign, json=body)).status_code == 403
    assert (await h.client.get(url, headers=foreign)).json()["total"] == 0
    for change, status in [
        ({"department_id": h.other_department_id}, 403),
        ({"person_id": str(configured_schedule.teacher_ids[0]), "number_only": True}, 422),
        ({"person_id": "OTHER-T001", "number_only": True}, 422),
        ({"starts_at": "2026-12-23T07:30"}, 422),
        ({"person_type": "student"}, 422),
        ({"person_id": None}, 422),
    ]:
        response = await h.client.patch(
            edit_url, headers=headers, json={"version": row["version"], **change}
        )
        assert response.status_code == status, response.text
    patch = {"version": row["version"], "person_type": "student", "person_id": "SCHED-S001"}
    if resource == "leaves":
        patch.update(reason="调研外出", status="revoked")
    else:
        patch.update(teaching_week=16, weekday=3, start_section=3, end_section=4)
    changed = await h.client.patch(edit_url, headers=headers, json=patch)
    assert changed.status_code == 200, changed.text
    updated = changed.json()
    assert updated["id"] == row["id"] and updated["version"] == row["version"] + 1
    assert updated["person_name"] == "答辩学生1" and updated["person_number"] == "SCHED-S001"
    assert updated["person_id"] == str(configured_schedule.student_ids[0])
    if resource == "leaves":
        assert updated["reason"] == "调研外出" and updated["status"] == "revoked"
    else:
        assert updated["teaching_week"] == 16 and updated["weekday"] == 3
        assert updated["start_section"] == 3 and updated["end_section"] == 4
        bad = await h.client.patch(
            edit_url, headers=headers, json={"version": updated["version"], "end_section": 2}
        )
        assert bad.status_code == 422
    stale = await h.client.patch(edit_url, headers=headers, json=patch)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "optimistic_lock_conflict"
    assert (await h.client.get(url, headers=headers)).json()["total"] == 2


async def test_course_scope_and_nullable_sections(master_harness, configured_schedule):
    h = master_harness
    headers = await h.headers()
    terms = []
    for ref, dep in (("academic-admin", h.department_id), ("other-admin", h.other_department_id)):
        response = await h.client.post(
            "/api/v1/terms",
            headers=await h.headers(ref),
            json={
                "name": "秋季学期",
                "code": "202601",
                "department_id": dep,
                "start_date": "2026-09-01",
                "end_date": "2027-01-24",
            },
        )
        assert response.status_code == 201, response.text
        terms.append(response.json()["id"])
    payload = {**interval(h.department_id), "academic_term_id": terms[1], "teaching_week": 16}
    response = await h.client.post("/api/v1/occupancies", headers=headers, json=payload)
    assert response.status_code == 422
    payload["academic_term_id"] = terms[0]
    created = await h.client.post("/api/v1/occupancies", headers=headers, json=payload)
    assert created.status_code == 201
    url = f"/api/v1/occupancies/{created.json()['id']}"
    data = {"version": 1, "academic_term_id": terms[1]}
    assert (await h.client.patch(url, headers=headers, json=data)).status_code == 422
    data.update(academic_term_id=None, teaching_week=None)
    cleared = await h.client.patch(url, headers=headers, json=data)
    assert cleared.status_code == 200
    assert cleared.json()["teaching_week"] is None and cleared.json()["academic_term_id"] is None


async def test_room_windows_scope_conflict_and_stale_write(master_harness, configured_schedule):
    h = master_harness
    headers = await h.headers()
    foreign = await h.headers("other-admin")
    url = "/api/v1/room-availabilities"
    body = {
        "department_id": h.department_id,
        "room_id": configured_schedule.room_ids[0],
        "available_date": "2026-12-23",
        "start_time": "08:00",
        "end_time": "12:00",
    }
    assert (await h.client.post(url, headers=foreign, json=body)).status_code == 403
    invalid = await h.client.post(url, headers=headers, json={**body, "end_time": "08:00"})
    assert invalid.status_code == 422
    created = await h.client.post(url, headers=headers, json=body)
    assert created.status_code == 201, created.text
    row = created.json()
    assert row["building"] and row["name"] and row["campus"]
    for start in ("08:00", "08:30"):
        assert (
            await h.client.post(url, headers=headers, json={**body, "start_time": start})
        ).status_code == 409
    assert (
        await h.client.post(
            url, headers=headers, json={**body, "start_time": "12:00", "end_time": "16:00"}
        )
    ).status_code == 201
    assert (await h.client.get(url, headers=foreign)).json()["total"] == 0
    assert (await h.client.get(url, headers=headers, params={"page_size": 1, "page": 2})).json()[
        "total"
    ] == 2
    patch_url = f"{url}/{row['id']}"
    patch = {"updated_at": row["updated_at"], "end_time": "12:15"}
    assert (await h.client.patch(patch_url, headers=foreign, json=patch)).status_code == 403
    assert (await h.client.patch(patch_url, headers=headers, json=patch)).status_code == 409
    patch["end_time"] = "11:45"
    changed = await h.client.patch(patch_url, headers=headers, json=patch)
    assert changed.status_code == 200, changed.text
    assert changed.json()["end_time"] == "11:45:00" and changed.json()["id"] == row["id"]
    stale = await h.client.patch(patch_url, headers=headers, json=patch)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "optimistic_lock_conflict"
    async with h.database.session() as db:
        windows = list(await db.scalars(select(RoomAvailability).order_by(RoomAvailability.id)))
        assert len(windows) == 2 and windows[0].end_time.minute == 45


async def test_web_form_roundtrip_for_all_three_categories(master_harness, configured_schedule):
    h = master_harness
    async with h.database.session() as db:
        teacher = await db.get(Teacher, configured_schedule.teacher_ids[0])
        student = await db.get(Student, configured_schedule.student_ids[0])
        teacher.employee_number = "00071"
        student.student_number = "00072"
        await db.commit()
    api = ApiClient(
        "http://testserver",
        token_store=MemoryRefreshTokenStore(),
        transport=httpx.ASGITransport(app=h.app),
    )
    try:
        await api.login("academic-admin", INTEGRATION_PASSWORD)
        view = AvailabilityView(page(FakePage()), api)
        for kind in ("occupancies", "leaves", "room-availabilities"):
            view.kind_picker.value = kind
            await view.switch_kind()
            if kind == "room-availabilities":
                assert len(view.form["room_id"].options) == 2
                view.form["room_id"].value = str(configured_schedule.room_ids[0])
                view.form["available_date"].value = "2026-12-23"
                view.form["start_time"].value = "08:30"
                view.form["end_time"].value = "11:30"
            else:
                view.form["person_id"].value = "00071"
                view.form["starts_at"].value = "2026-12-23 08:30"
                view.form["ends_at"].value = "2026-12-23 10:30"
                if kind == "leaves":
                    view.form["reason"].value = "学院会议"
                else:
                    view.form["teaching_week"].value = "16"
            await view.create()
            assert view.total == 1 and not view.feedback.error, view.feedback.message
            row = view.state.rows[0]
            view._select(row)
            assert (
                view.update_button.visible
                and view.cancel_button.visible
                and not view.create_button.visible
            )
            assert view.form["department_id"].disabled
            view.cancel_edit()
            assert view.selected is None and view.create_button.visible
            view._select(row)
            if kind == "room-availabilities":
                assert view.form["start_time"].value == "08:30"
                view.form["end_time"].value = "08:00"
                await view.update()
                assert view.selected is not None and view.form["end_time"].error
                view.form["end_time"].value = "13:00"
            else:
                assert view.form["person_id"].value == "00071"
                assert view.form["starts_at"].value == "2026-12-23 08:30"
                view.form["person_type"].value = "student"
                view.clear_person()
                view.form["person_id"].value = "00072"
                if kind == "leaves":
                    view.form["status"].value = "revoked"
                    view.form["reason"].value = "会议已取消"
                else:
                    assert view.form["teaching_week"].value == "16"
                    view.form["teaching_week"].value = "17"
            await view.update()
            assert not view.feedback.error, view.feedback.message
            assert view.total == 1 and view.selected is None
            saved = view.state.rows[0]
            assert saved["id"] == row["id"]
            if kind == "room-availabilities":
                assert saved["end_time"] == "13:00:00"
            else:
                assert saved["person_number"] == "00072"
                if kind == "leaves":
                    assert saved["status"] == "revoked" and saved["reason"] == "会议已取消"
                else:
                    assert saved["teaching_week"] == 17
    finally:
        await api.close()
