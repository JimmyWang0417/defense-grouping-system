import asyncio
from datetime import UTC, date, datetime, time
from io import BytesIO

import pytest
from openpyxl import load_workbook

from defense_grouping.db.types import PersonType
from defense_grouping.models.availability import (
    CourseOccupancy,
    LeaveRecord,
    Room,
    RoomAvailability,
)


async def book(h, headers, kind):
    r = await h.client.get(f"/api/v1/imports/records/{kind}", headers=headers)
    assert r.status_code == 200, r.text
    return load_workbook(BytesIO(r.content))


async def preview(h, headers, kind, workbook):
    stream = BytesIO()
    workbook.save(stream)
    res = await h.client.post(
        f"/api/v1/imports/{kind}/preflight",
        headers=headers,
        files={"file": ("修改.xlsx", stream.getvalue())},
    )
    assert res.status_code == 202, res.text
    path = f"/api/v1/imports/{res.json()['id']}"
    for _ in range(150):
        data = (await h.client.get(path, headers=headers)).json()
        if data["status"] in ("ready", "failed"):
            return data
        await asyncio.sleep(0.03)
    raise AssertionError("preview timeout")


def cell(sheet, key, index=2):
    return sheet.cell(index, [c.value for c in sheet[1]].index(key) + 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "column", "new"),
    [
        ("student", "姓名", "林同学"),
        ("teacher", "工作量上限", "7"),
        ("course", "开始时间", "2026-10-16 08:15:00"),
        ("leave", "原因", "现场答辩协调会"),
        ("room", "容量", "98"),
        ("slot", "开始时间", time(8, 15)),
    ],
)
async def test_edit_existing_data_without_inserting_a_second_record(
    master_harness, configured_schedule, kind, column, new
):
    h = master_harness
    headers = await h.headers()
    if kind in {"course", "leave"}:
        common = {
            "department_id": h.department_id,
            "person_type": PersonType.TEACHER,
            "person_id": configured_schedule.teacher_ids[0],
            "starts_at": datetime(2026, 10, 16, 0, tzinfo=UTC),
            "ends_at": datetime(2026, 10, 16, 2, tzinfo=UTC),
            "source_fingerprint": "initial",
        }
        async with h.database.session() as session:
            session.add(
                CourseOccupancy(**common)
                if kind == "course"
                else LeaveRecord(**common, reason="参会")
            )
            await session.commit()
    workbook = await book(h, headers, kind)
    sheet = workbook.active
    original = cell(sheet, column).value
    assert original != str(new)
    cell(sheet, column).value = new
    check = await preview(h, headers, kind, workbook)
    assert check["status"] == "ready" and check["updates"] == 1 and check["creates"] == 0, check
    assert len(check["changes"]) == 1
    assert cell((await book(h, headers, kind)).active, column).value == original
    response = await h.client.post(f"/api/v1/imports/{check['id']}/confirm", headers=headers)
    assert response.status_code == 200, response.text
    reread = (await book(h, headers, kind)).active
    assert reread.max_row == sheet.max_row
    assert cell(reread, column).value == str(new)
    assert cell(reread, "记录编号").value == cell(sheet, "记录编号").value
    stale = await preview(h, headers, kind, workbook)
    assert stale["status"] == "failed" and stale["issues"][0]["code"] == "edit_stale"


@pytest.mark.asyncio
async def test_room_and_window_edit_rollback_and_department_scope(
    master_harness, configured_schedule
):
    h = master_harness
    headers = await h.headers()
    denied = await h.client.get(
        "/api/v1/imports/records/room",
        headers=headers,
        params={"department_id": h.other_department_id},
    )
    assert denied.status_code == 403
    async with h.database.session() as session:
        session.add(
            RoomAvailability(
                room_id=configured_schedule.room_ids[0],
                available_date=date(2026, 10, 12),
                start_time=time(8),
                end_time=time(12),
            )
        )
        await session.commit()
    workbook = await book(h, headers, "room")
    cell(workbook.active, "容量").value = 31
    cell(workbook["修改开放时段"], "开始时间").value = "08:30"
    result = await preview(h, headers, "room", workbook)
    assert result["updates"] == 2 and result["status"] == "ready", result
    assert cell((await book(h, headers, "room")).active, "容量").value == "20"
    async with h.database.session() as session:
        room = await session.get(Room, configured_schedule.room_ids[0])
        room.version += 1
        room.capacity = 27
        await session.commit()
    response = await h.client.post(f"/api/v1/imports/{result['id']}/confirm", headers=headers)
    assert response.status_code == 409
    updated = await book(h, headers, "room")
    assert cell(updated.active, "容量").value == "27"
    assert cell(updated["修改开放时段"], "开始时间").value == "08:00:00"
    cell(updated["修改开放时段"], "开始时间").value = "08:30"
    data = await preview(h, headers, "room", updated)
    assert data["status"] == "ready" and data["updates"] == 1, data
    assert (
        await h.client.post(f"/api/v1/imports/{data['id']}/confirm", headers=headers)
    ).status_code == 200
    assert cell((await book(h, headers, "room"))["修改开放时段"], "开始时间").value == "08:30:00"


@pytest.mark.asyncio
async def test_read_only_identity_bad_second_row_and_conflicting_slot_are_rejected(
    master_harness, configured_schedule
):
    h = master_harness
    headers = await h.headers()
    students = await book(h, headers, "student")
    cell(students.active, "学号").value = "000123"
    bad = await preview(h, headers, "student", students)
    assert bad["issues"][0]["code"] == "edit_read_only"
    slots = await book(h, headers, "slot")
    cell(slots.active, "结束时间").value = "10:20"
    bad = await preview(h, headers, "slot", slots)
    assert bad["status"] == "failed" and "重叠" in bad["issues"][0]["message"], bad
    rooms = await book(h, headers, "room")
    cell(rooms.active, "容量").value = 33
    cell(rooms.active, "容量", 3).value = 0
    bad = await preview(h, headers, "room", rooms)
    assert bad["status"] == "failed" and bad["issues"][0]["row"] == 3, bad
    assert cell((await book(h, headers, "room")).active, "容量").value == "20"


@pytest.mark.asyncio
async def test_slot_template_checks_partial_overlap_again_under_lock(
    master_harness, configured_schedule
):
    from defense_grouping.imports_exports.schemas import ImportKind
    from defense_grouping.imports_exports.templates import generate_template
    from defense_grouping.models.defense import DefenseActivity, DefenseSlot

    h = master_harness
    headers = await h.headers()
    async with h.database.session() as session:
        name = (await session.get(DefenseActivity, configured_schedule.activity_id)).name
    data = load_workbook(BytesIO(generate_template(ImportKind.SLOT)))
    data.active.append([name, "2026-10-20", "08:00", "10:00", 1])
    data.active.append([name, "2026-10-20", "09:30", "10:30", 1])
    duplicate = await preview(h, headers, "slot", data)
    assert duplicate["issues"][0]["code"] == "slot_overlap"
    data.active.delete_rows(3)
    valid = await preview(h, headers, "slot", data)
    assert valid["status"] == "ready", valid
    async with h.database.session() as session:
        session.add(
            DefenseSlot(
                activity_id=configured_schedule.activity_id,
                slot_date=date(2026, 10, 20),
                start_time=time(9, 30),
                end_time=time(10, 30),
                max_groups=1,
            )
        )
        await session.commit()
    r = await h.client.post(f"/api/v1/imports/{valid['id']}/confirm", headers=headers)
    assert r.status_code == 409 and "重叠" in r.text
    repeated = await preview(h, headers, "slot", data)
    assert repeated["status"] == "failed" and repeated["issues"][0]["code"] == "slot_overlap"
