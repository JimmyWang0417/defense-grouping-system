"""Apply revisions by their immutable row numbers. Dry runs use a rolled-back savepoint."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.auth.permissions import Principal
from defense_grouping.imports_exports.import_service import (
    DefaultImportWriter,
    issue,
    parse_date_value,
    parse_datetime_value,
    parse_time_value,
    validate_student_row,
    validate_teacher_row,
)
from defense_grouping.imports_exports.record_workbook import SHEETS, WINDOWS, snapshot
from defense_grouping.imports_exports.schemas import ImportIssue, ImportKind
from defense_grouping.imports_exports.templates import ParsedRow
from defense_grouping.master_data.activity_resources import require_editable_slot
from defense_grouping.master_data.availability import save_person_interval, save_room_window
from defense_grouping.master_data.schemas import (
    LeaveUpdate,
    OccupancyUpdate,
    RoomAvailabilityUpdate,
    RoomUpdate,
    SlotUpdate,
    StudentUpdate,
    TeacherUpdate,
)
from defense_grouping.master_data.service import check_version
from defense_grouping.models.availability import CourseOccupancy, LeaveRecord, Room
from defense_grouping.models.defense import DefenseSlot
from defense_grouping.models.governance import ImportBatch
from defense_grouping.models.master import Department, Student, Teacher
from defense_grouping.scheduling.reschedule import lock_activity


def _invalid(text: str) -> APIError:
    return APIError(status_code=422, code="invalid_record_edit", message=text)


def _stale() -> APIError:
    return APIError(
        status_code=409,
        code="import_preview_changed",
        message="原记录已变化或不属于所选院系，请重新下载已有数据，核对后再上传。",
    )


async def _person(
    session: AsyncSession, batch: ImportBatch, dept: Department, kind: ImportKind, row: ParsedRow
) -> None:
    values = row.values
    key = int(values["记录编号"])
    if kind is ImportKind.STUDENT:
        target = await session.get(Student, key, with_for_update=True, populate_existing=True)
        if (
            not target
            or target.department_id != dept.id
            or target.student_number != values["学号"]
            or not target.is_active
        ):
            raise _stale()
        check_version(target.version, int(values["修订号"]))
        StudentUpdate(version=target.version, name=values["姓名"], grade=values["年级"])
        cmd, issues, _ = await validate_student_row(session, batch, dept, row)
    else:
        teacher = await session.get(Teacher, key, with_for_update=True, populate_existing=True)
        if (
            not teacher
            or teacher.department_id != dept.id
            or teacher.employee_number != values["工号"]
            or not teacher.is_active
        ):
            raise _stale()
        check_version(teacher.version, int(values["修订号"]))
        teacher_data = TeacherUpdate(
            version=teacher.version,
            name=values["姓名"],
            title=values["职称"],
            title_rank=int(values["职称等级"]),
            workload_limit=int(values["工作量上限"]),
        )
        # Existing records may have no title. Keep that valid state while changing another field.
        actual = ParsedRow(row.sheet, row.row, {**values, "职称": values["职称"] or "未设置"})
        cmd, issues, _ = await validate_teacher_row(session, batch, dept, actual)
        if cmd is not None:
            cmd.update(title=teacher_data.title, title_rank=teacher_data.title_rank)
    if issues or cmd is None:
        raise _invalid("，".join(f"{x.field} {x.message}" for x in issues))
    count = await DefaultImportWriter().apply(session, batch, [cmd])
    if count[0]:
        raise _stale()
    await session.flush()


async def _slot(session: AsyncSession, key: int, data: SlotUpdate) -> None:
    slot = await session.get(DefenseSlot, key)
    if not slot or slot.is_custom:
        raise _stale()
    await lock_activity(session, slot.activity_id)
    await session.refresh(slot)
    check_version(slot.version, data.version)
    await require_editable_slot(session, slot)
    overlapping = await session.scalar(
        select(DefenseSlot.id)
        .where(
            DefenseSlot.id != key,
            DefenseSlot.activity_id == slot.activity_id,
            DefenseSlot.slot_date == data.date,
            or_(
                DefenseSlot.is_custom.is_(False),
                (DefenseSlot.start_time == data.start_time)
                & (DefenseSlot.end_time == data.end_time),
            ),
            DefenseSlot.start_time < data.end_time,
            DefenseSlot.end_time > data.start_time,
        )
        .limit(1)
    )
    if overlapping is not None:
        raise _invalid("答辩时段与已有时段重叠，请核对日期、开始和结束时间。")
    slot.slot_date, slot.start_time, slot.end_time = data.date, data.start_time, data.end_time
    slot.max_groups = data.max_groups
    slot.version += 1
    await session.flush()


async def _write(
    session: AsyncSession, batch: ImportBatch, dept: Department, row: ParsedRow
) -> None:
    v = row.values
    key = int(v["记录编号"])
    kind = ImportKind(batch.template_kind)
    # Batch scope has already been checked on upload and confirmation. Restrict the
    # shared form validators to this one department, even for a multi-department user.
    scope = Principal(batch.confirmed_by_id or batch.uploader_id, frozenset(), frozenset({dept.id}))
    if row.sheet == WINDOWS.name:
        await save_room_window(
            session,
            scope,
            RoomAvailabilityUpdate(
                updated_at=parse_datetime_value(v["修订号"]),
                available_date=parse_date_value(v["日期"]),
                start_time=parse_time_value(v["开始时间"]),
                end_time=parse_time_value(v["结束时间"]),
            ),
            key,
        )
        return
    version = int(v["修订号"])
    if kind in {ImportKind.TEACHER, ImportKind.STUDENT}:
        await _person(session, batch, dept, kind, row)
    elif kind is ImportKind.SLOT:
        await _slot(
            session,
            key,
            SlotUpdate(
                version=version,
                date=parse_date_value(v["日期"]),
                start_time=parse_time_value(v["开始时间"]),
                end_time=parse_time_value(v["结束时间"]),
                max_groups=int(v["最大组数"]),
            ),
        )
    elif kind is ImportKind.ROOM:
        room = await session.get(Room, key, populate_existing=True, with_for_update=True)
        if not room or room.department_id != dept.id:
            raise _stale()
        check_version(room.version, version)
        payload = RoomUpdate(
            version=version,
            campus=v["校区"],
            building=v["楼宇"],
            name=v["教室"],
            capacity=int(v["容量"]),
        )
        for name, value in payload.model_dump(exclude={"version"}).items():
            setattr(room, name, value)
        room.version += 1
        await session.flush()
    else:
        start, end = parse_datetime_value(v["开始时间"]), parse_datetime_value(v["结束时间"])
        if kind is ImportKind.COURSE:
            course = await session.get(CourseOccupancy, key)
            if not course or course.department_id != dept.id:
                raise _stale()
            await save_person_interval(
                session,
                scope,
                course,
                OccupancyUpdate(
                    version=version,
                    starts_at=start,
                    ends_at=end,
                    academic_term_id=None,
                    teaching_week=None,
                    weekday=None,
                    start_section=None,
                    end_section=None,
                ),
            )
        else:
            leave = await session.get(LeaveRecord, key)
            if not leave or leave.department_id != dept.id:
                raise _stale()
            await save_person_interval(
                session,
                scope,
                leave,
                LeaveUpdate(version=version, starts_at=start, ends_at=end, reason=v["原因"]),
            )


def _message(exc: Exception) -> str:
    if isinstance(exc, APIError):
        return exc.message
    if isinstance(exc, IntegrityError):
        return "与已有记录重复。请核对同名教室、人员和时间。"
    if isinstance(exc, ValidationError):
        fields = {
            "name": "姓名或门牌",
            "capacity": "教室容量",
            "title_rank": "职称等级",
            "workload_limit": "工作量上限",
            "max_groups": "最大组数",
            "reason": "请假原因",
            "grade": "年级",
            "campus": "校区",
            "building": "楼宇",
        }
        location = exc.errors()[0]["loc"]
        field = fields.get(str(location[0]), "填写内容") if location else "起止时间"
        return f"{field}无效。请核对是否为空、超出范围，或结束时间早于开始时间。"
    return "日期、时间或数字格式不正确。请参考工作簿中的填写说明。"


async def preview_edits(
    session: AsyncSession, batch: ImportBatch, dept: Department, rows: tuple[ParsedRow, ...]
) -> dict[str, Any]:
    kind = ImportKind(batch.template_kind)
    records = {SHEETS[kind].name: await snapshot(session, dept, kind)}
    if any(r.sheet == WINDOWS.name for r in rows):
        records[WINDOWS.name] = await snapshot(session, dept, kind, windows=True)
    edits: list[dict[str, Any]] = []
    issues: list[ImportIssue] = []
    summary: list[str] = []
    unchanged = 0
    trial = await session.begin_nested()
    try:
        for row in rows:
            v = row.values
            original = records[row.sheet].get(int(v["记录编号"]))
            if not original or original["修订号"] != v["修订号"]:
                issues.append(issue(row, "修订号", "edit_stale", _stale().message))
                continue
            spec = WINDOWS if row.sheet == WINDOWS.name else SHEETS[kind]
            protected = next((col for col in spec.identity if original[col] != v[col]), None)
            if protected:
                issues.append(
                    issue(row, protected, "edit_read_only", "灰色列用于定位原记录，请保留原值。")
                )
                continue
            changed = [col for col in spec.editable if original[col] != v[col]]
            if not changed:
                unchanged += 1
                continue
            try:
                async with session.begin_nested():
                    await _write(session, batch, dept, row)
            except (APIError, ValueError, TypeError, IntegrityError, OverflowError) as exc:
                issues.append(issue(row, "、".join(changed), "edit_invalid", _message(exc)))
                continue
            edits.append({"edit_row": row.row, "sheet": row.sheet, "values": v})
            description = "，".join(f"{f} {original[f] or '空'} → {v[f] or '空'}" for f in changed)
            summary.append(f"{row.sheet} · 第 {row.row} 行　{description}")
    finally:
        await trial.rollback()
    return {
        "progress": 100,
        "commands": edits,
        "editing": True,
        "changes": summary,
        "issues": [i.model_dump(mode="json") for i in issues],
        "creates": 0,
        "updates": len(edits),
        "unchanged": unchanged,
    }


async def confirm_edits(
    session: AsyncSession, batch: ImportBatch, commands: list[dict[str, Any]]
) -> tuple[int, int, int]:
    # Serialize edits with other data maintenance in this department.
    await session.execute(
        update(Department)
        .where(Department.id == batch.department_id)
        .values(updated_at=Department.updated_at)
        .execution_options(synchronize_session=False)
    )
    dept = await session.get_one(Department, batch.department_id)
    kind = ImportKind(batch.template_kind)
    records = {SHEETS[kind].name: await snapshot(session, dept, kind)}
    if any(c["sheet"] == WINDOWS.name for c in commands):
        records[WINDOWS.name] = await snapshot(session, dept, kind, windows=True)
    for c in commands:
        row = ParsedRow(c["sheet"], c["edit_row"], c["values"])
        original = records[row.sheet].get(int(row.values["记录编号"]))
        spec = WINDOWS if row.sheet == WINDOWS.name else SHEETS[kind]
        if not original or any(original[x] != row.values[x] for x in ("修订号", *spec.identity)):
            raise _stale()
        try:
            await _write(session, batch, dept, row)
        except (ValueError, TypeError, IntegrityError, OverflowError) as exc:
            raise _invalid(_message(exc)) from exc
    return 0, len(commands), batch.unchanged_count
