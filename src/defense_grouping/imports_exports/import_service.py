import asyncio
import hashlib
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.db.session import Database
from defense_grouping.db.types import PersonType
from defense_grouping.governance.audit import write_audit
from defense_grouping.imports_exports.course_times import CourseCalendar, CourseTimeError
from defense_grouping.imports_exports.schemas import (
    ImportIssue,
    ImportKind,
    ImportPreview,
    ImportResult,
    Severity,
)
from defense_grouping.imports_exports.templates import (
    TEMPLATES,
    ParsedRow,
    ParseResult,
    parse_workbook,
)
from defense_grouping.master_data.activity_resources import require_editable_slot
from defense_grouping.master_data.service import interval_fingerprint, validate_directions
from defense_grouping.models.availability import (
    CourseOccupancy,
    LeaveRecord,
    Room,
    RoomAvailability,
)
from defense_grouping.models.defense import DefenseActivity, DefenseSlot
from defense_grouping.models.governance import ImportBatch, ImportStatus
from defense_grouping.models.master import (
    Department,
    Direction,
    Major,
    Student,
    StudentDirection,
    Teacher,
    TeacherDirection,
)
from defense_grouping.scheduling.reschedule import lock_activity

IMPORT_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="excel-import")
SHANGHAI = ZoneInfo("Asia/Shanghai")
TITLE_RANKS = {"教授": 5, "副教授": 4, "讲师": 3, "助教": 2}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def split_directions(value: object) -> list[str]:
    if value in (None, ""):
        return []
    return [item.strip() for item in re.split(r"[、,，;；]", str(value)) if item.strip()]


def parse_person_type(value: object) -> PersonType | None:
    normalized = str(value).strip().casefold()
    if normalized in {"教师", "teacher"}:
        return PersonType.TEACHER
    if normalized in {"学生", "student"}:
        return PersonType.STUDENT
    return None


def parse_date_value(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value).strip())


def parse_time_value(value: object) -> time:
    if isinstance(value, datetime):
        return value.time().replace(tzinfo=None)
    if isinstance(value, time):
        return value.replace(tzinfo=None)
    return time.fromisoformat(str(value).strip())


def parse_datetime_value(value: object) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).strip())
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI)
    return parsed.astimezone(UTC)


def issue(row: ParsedRow, field: str, code: str, message: str) -> ImportIssue:
    return ImportIssue(
        sheet=row.sheet,
        row=row.row,
        field=field,
        severity=Severity.ERROR,
        code=code,
        message=message,
    )


def required_fields(row: ParsedRow, fields: Sequence[str]) -> list[ImportIssue]:
    return [
        issue(row, field, "required", "该字段不能为空")
        for field in fields
        if row.values.get(field) in (None, "")
    ]


async def resolve_direction_ids(
    session: AsyncSession,
    department_id: int,
    names: list[str],
) -> tuple[list[str], list[str]]:
    if not names:
        return [], []
    rows = (
        await session.scalars(
            select(Direction).where(
                Direction.department_id == department_id,
                Direction.name.in_(names),
            )
        )
    ).all()
    by_name = {row.name: str(row.id) for row in rows}
    missing = [name for name in names if name not in by_name]
    return [by_name[name] for name in names if name in by_name], missing


async def resolve_person(
    session: AsyncSession,
    person_type: PersonType,
    number: str,
    department_id: int,
) -> int | None:
    if person_type is PersonType.TEACHER:
        teacher_id: int | None = await session.scalar(
            select(Teacher.id).where(
                Teacher.employee_number == number,
                Teacher.department_id == department_id,
            )
        )
        return teacher_id
    student_id: int | None = await session.scalar(
        select(Student.id).where(
            Student.student_number == number,
            Student.department_id == department_id,
        )
    )
    return student_id


type RowAction = Literal["creates", "updates", "unchanged"]
type RowValidation = tuple[dict[str, Any] | None, list[ImportIssue], RowAction | None]


async def _person_unchanged(
    session: AsyncSession, person: Student | Teacher, command: dict[str, Any]
) -> bool:
    if (
        not person.is_active
        or person.department_id != int(command["department_id"])
        or person.name != command["name"]
    ):
        return False
    if isinstance(person, Student):
        if (
            person.major_id != int(command["major_id"])
            or person.advisor_id != int(command["advisor_id"])
            or person.grade != command["grade"]
        ):
            return False
        directions = select(StudentDirection.direction_id).where(
            StudentDirection.student_id == person.id
        )
    else:
        if (
            person.title != command["title"]
            or person.title_rank != command["title_rank"]
            or person.workload_limit != command["workload_limit"]
        ):
            return False
        directions = select(TeacherDirection.direction_id).where(
            TeacherDirection.teacher_id == person.id
        )
    # Direction order and the workbook's choice of separator are not data changes.
    return set(await session.scalars(directions)) == {
        int(item) for item in command["direction_ids"]
    }


def _slot_unchanged(slot: DefenseSlot, max_groups: int) -> bool:
    return not slot.is_custom and slot.max_groups == max_groups


def _room_interval(text: str) -> tuple[date, time, time]:
    if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}-\d{2}:\d{2}", text) is None:
        raise ValueError("invalid room interval")
    day, times = text.split(" ")
    start, end = map(time.fromisoformat, times.split("-"))
    if start >= end:
        raise ValueError("invalid room interval")
    return date.fromisoformat(day), start, end


async def _missing_room_interval(
    session: AsyncSession, room_id: int, availability: str
) -> tuple[date, time, time] | None:
    # A blank cell leaves the room's existing availability intact.
    if not availability:
        return None
    day, start, end = _room_interval(availability)
    existing = await session.scalar(
        select(RoomAvailability.id).where(
            RoomAvailability.room_id == room_id,
            RoomAvailability.available_date == day,
            RoomAvailability.start_time == start,
            RoomAvailability.end_time == end,
        )
    )
    return (day, start, end) if existing is None else None


async def validate_student_row(
    session: AsyncSession,
    batch: ImportBatch,
    department: Department,
    row: ParsedRow,
) -> RowValidation:
    issues = required_fields(row, ("学号", "姓名", "院系", "专业", "年级", "导师工号"))
    if issues:
        return None, issues, None
    if str(row.values["院系"]).strip() != department.name:
        issues.append(issue(row, "院系", "department_mismatch", "院系与当前导入范围不一致"))
    major = await session.scalar(
        select(Major).where(
            Major.department_id == batch.department_id,
            Major.name == str(row.values["专业"]).strip(),
        )
    )
    if major is None:
        issues.append(issue(row, "专业", "major_not_found", "专业不存在"))
    advisor = await session.scalar(
        select(Teacher).where(
            Teacher.department_id == batch.department_id,
            Teacher.employee_number == str(row.values["导师工号"]).strip(),
        )
    )
    if advisor is None:
        issues.append(issue(row, "导师工号", "advisor_not_found", "导师工号不存在"))
    direction_ids, missing = await resolve_direction_ids(
        session,
        batch.department_id,
        split_directions(row.values.get("专业方向")),
    )
    if missing:
        issues.append(
            issue(row, "专业方向", "direction_not_found", f"专业方向不存在：{'、'.join(missing)}")
        )
    if issues or major is None or advisor is None:
        return None, issues, None
    number = str(row.values["学号"]).strip()
    existing = await session.scalar(select(Student).where(Student.student_number == number))
    command = {
        "student_number": number,
        "name": str(row.values["姓名"]).strip(),
        "department_id": str(batch.department_id),
        "major_id": str(major.id),
        "grade": str(row.values["年级"]).strip(),
        "direction_ids": direction_ids,
        "advisor_id": str(advisor.id),
    }
    if existing is None:
        return command, [], "creates"
    unchanged = await _person_unchanged(session, existing, command)
    return command, [], "unchanged" if unchanged else "updates"


async def validate_teacher_row(
    session: AsyncSession,
    batch: ImportBatch,
    department: Department,
    row: ParsedRow,
) -> RowValidation:
    issues = required_fields(row, ("工号", "姓名", "院系", "职称", "工作量上限"))
    if issues:
        return None, issues, None
    if str(row.values["院系"]).strip() != department.name:
        issues.append(issue(row, "院系", "department_mismatch", "院系与当前导入范围不一致"))
    direction_ids, missing = await resolve_direction_ids(
        session,
        batch.department_id,
        split_directions(row.values.get("专业方向")),
    )
    if missing:
        issues.append(
            issue(row, "专业方向", "direction_not_found", f"专业方向不存在：{'、'.join(missing)}")
        )
    try:
        workload_limit = int(row.values["工作量上限"])
        if workload_limit < 1:
            raise ValueError
    except (TypeError, ValueError):
        issues.append(issue(row, "工作量上限", "invalid_integer", "工作量上限必须为正整数"))
        workload_limit = 1
    if issues:
        return None, issues, None
    number = str(row.values["工号"]).strip()
    existing = await session.scalar(select(Teacher).where(Teacher.employee_number == number))
    title = str(row.values["职称"]).strip()
    command = {
        "employee_number": number,
        "name": str(row.values["姓名"]).strip(),
        "department_id": str(batch.department_id),
        "title": title,
        "title_rank": TITLE_RANKS.get(title, 1),
        "direction_ids": direction_ids,
        "workload_limit": workload_limit,
    }
    if existing is None:
        return command, [], "creates"
    unchanged = await _person_unchanged(session, existing, command)
    return command, [], "unchanged" if unchanged else "updates"


async def validate_course_row(
    session: AsyncSession,
    batch: ImportBatch,
    row: ParsedRow,
    calendar: CourseCalendar,
) -> RowValidation:
    issues = required_fields(row, ("人员编号", "人员类型", "日期或教学周", "开始节次", "结束节次"))
    if issues:
        return None, issues, None
    person_type = parse_person_type(row.values["人员类型"])
    if person_type is None:
        return (
            None,
            [issue(row, "人员类型", "invalid_person_type", "人员类型必须为教师或学生")],
            None,
        )
    number = str(row.values["人员编号"]).strip()
    person_id = await resolve_person(session, person_type, number, batch.department_id)
    if person_id is None:
        issues.append(issue(row, "人员编号", "person_not_found", "人员编号不存在"))
    try:
        interval = calendar.resolve(row.values)
    except CourseTimeError as exc:
        issues.append(issue(row, exc.field, "invalid_course_interval", str(exc)))
        return None, issues, None
    starts_at, ends_at = interval.start, interval.end
    if issues:
        return None, issues, None
    fingerprint = interval_fingerprint(person_type, person_id, starts_at, ends_at)
    existing = await session.scalar(
        select(CourseOccupancy.id).where(
            CourseOccupancy.department_id == batch.department_id,
            CourseOccupancy.source_fingerprint == fingerprint,
        )
    )
    return (
        {
            "department_id": str(batch.department_id),
            "person_type": person_type.value,
            "person_id": str(person_id),
            **interval.metadata(),
            "starts_at": starts_at.isoformat(),
            "ends_at": ends_at.isoformat(),
            "source_fingerprint": fingerprint,
        },
        [],
        "unchanged" if existing is not None else "creates",
    )


async def _leave_exists(session: AsyncSession, department_id: int, command: dict[str, Any]) -> bool:
    # Manual entries use the interval alone as their key. Excel also includes the reason.
    manual_key = interval_fingerprint(
        PersonType(command["person_type"]),
        int(command["person_id"]),
        datetime.fromisoformat(command["starts_at"]),
        datetime.fromisoformat(command["ends_at"]),
    )
    existing = await session.scalar(
        select(LeaveRecord.id).where(
            LeaveRecord.department_id == department_id,
            LeaveRecord.source_fingerprint.in_((command["source_fingerprint"], manual_key)),
            LeaveRecord.reason == command["reason"],
        )
    )
    return existing is not None


async def validate_leave_row(
    session: AsyncSession,
    batch: ImportBatch,
    row: ParsedRow,
) -> RowValidation:
    issues = required_fields(row, ("人员编号", "人员类型", "开始时间", "结束时间", "原因"))
    if issues:
        return None, issues, None
    person_type = parse_person_type(row.values["人员类型"])
    if person_type is None:
        return (
            None,
            [issue(row, "人员类型", "invalid_person_type", "人员类型必须为教师或学生")],
            None,
        )
    number = str(row.values["人员编号"]).strip()
    person_id = await resolve_person(session, person_type, number, batch.department_id)
    if person_id is None:
        issues.append(issue(row, "人员编号", "person_not_found", "人员编号不存在"))
    try:
        starts_at = parse_datetime_value(row.values["开始时间"])
        ends_at = parse_datetime_value(row.values["结束时间"])
        if ends_at <= starts_at:
            raise ValueError
    except (TypeError, ValueError):
        issues.append(issue(row, "结束时间", "invalid_interval", "结束时间必须晚于开始时间"))
        starts_at = ends_at = datetime.now(UTC)
    if issues:
        return None, issues, None
    reason = str(row.values["原因"]).strip()
    command = {
        "department_id": str(batch.department_id),
        "person_type": person_type.value,
        "person_id": str(person_id),
        "starts_at": starts_at.isoformat(),
        "ends_at": ends_at.isoformat(),
        "reason": reason,
        "source_fingerprint": interval_fingerprint(
            person_type, person_id, starts_at, ends_at, reason
        ),
    }
    existing = await _leave_exists(session, batch.department_id, command)
    return command, [], "unchanged" if existing else "creates"


async def _check_standard_slot(
    session: AsyncSession, activity_id: int, day: date, start: time, end: time
) -> None:
    overlap = await session.scalar(
        select(DefenseSlot.id)
        .where(
            DefenseSlot.activity_id == activity_id,
            DefenseSlot.slot_date == day,
            DefenseSlot.is_custom.is_(False),
            DefenseSlot.start_time < end,
            DefenseSlot.end_time > start,
        )
        .limit(1)
    )
    if overlap is not None:
        raise APIError(
            status_code=409, code="slot_overlap", message="与已有标准时段重叠，请重新核对起止时间。"
        )


async def validate_slot_row(
    session: AsyncSession,
    batch: ImportBatch,
    row: ParsedRow,
) -> RowValidation:
    issues = required_fields(row, ("活动", "日期", "开始时间", "结束时间", "最大组数"))
    if issues:
        return None, issues, None
    activity = await session.scalar(
        select(DefenseActivity).where(
            DefenseActivity.department_id == batch.department_id,
            DefenseActivity.name == str(row.values["活动"]).strip(),
        )
    )
    if activity is None:
        issues.append(issue(row, "活动", "activity_not_found", "答辩活动不存在"))
    try:
        slot_date = parse_date_value(row.values["日期"])
        start_time = parse_time_value(row.values["开始时间"])
        end_time = parse_time_value(row.values["结束时间"])
        max_groups = int(row.values["最大组数"])
        if end_time <= start_time or not 1 <= max_groups <= 200:
            raise ValueError
    except (TypeError, ValueError):
        issues.append(issue(row, "开始时间", "invalid_slot", "日期、时间或最大组数无效"))
        slot_date, start_time, end_time, max_groups = datetime.now(UTC).date(), time(), time(), 1
    if issues or activity is None:
        return None, issues, None
    existing = await session.scalar(
        select(DefenseSlot).where(
            DefenseSlot.activity_id == activity.id,
            DefenseSlot.slot_date == slot_date,
            DefenseSlot.start_time == start_time,
            DefenseSlot.end_time == end_time,
        )
    )
    action: RowAction = "creates"
    if existing is None or existing.is_custom:
        try:
            await _check_standard_slot(session, activity.id, slot_date, start_time, end_time)
        except APIError as error:
            return None, [issue(row, "开始时间", error.code, error.message)], None
    if existing is not None:
        action = "unchanged" if _slot_unchanged(existing, max_groups) else "updates"
        if action == "updates":
            try:
                await require_editable_slot(session, existing)
            except APIError as error:
                return None, [issue(row, "开始时间", error.code, error.message)], None
    return (
        {
            "activity_id": str(activity.id),
            "date": slot_date.isoformat(),
            "start_time": start_time.isoformat(),
            "end_time": end_time.isoformat(),
            "max_groups": max_groups,
        },
        [],
        action,
    )


async def validate_room_row(
    session: AsyncSession,
    batch: ImportBatch,
    row: ParsedRow,
) -> RowValidation:
    issues = required_fields(row, ("校区", "楼宇", "教室", "容量"))
    try:
        capacity = int(row.values["容量"])
        if capacity < 1:
            raise ValueError
    except (TypeError, ValueError):
        issues.append(issue(row, "容量", "invalid_capacity", "容量必须为正整数"))
        capacity = 1
    availability = str(row.values.get("可用日期时段") or "").strip()
    if availability:
        try:
            _room_interval(availability)
        except ValueError:
            issues.append(
                issue(
                    row,
                    "可用日期时段",
                    "invalid_room_interval",
                    "请填写有效日期及起止时间，格式为 YYYY-MM-DD HH:MM-HH:MM",
                )
            )
    if issues:
        return None, issues, None
    campus = str(row.values["校区"]).strip()
    building = str(row.values["楼宇"]).strip()
    name = str(row.values["教室"]).strip()
    existing = await session.scalar(
        select(Room).where(Room.campus == campus, Room.building == building, Room.name == name)
    )
    action: RowAction = "creates"
    if existing is not None:
        action = "updates"
        if (
            existing.department_id == batch.department_id
            and existing.capacity == capacity
            and await _missing_room_interval(session, existing.id, availability) is None
        ):
            action = "unchanged"
    return (
        {
            "department_id": str(batch.department_id),
            "campus": campus,
            "building": building,
            "name": name,
            "capacity": capacity,
            "availability": availability,
        },
        [],
        action,
    )


async def validate_parsed(
    session: AsyncSession,
    batch: ImportBatch,
    parsed: ParseResult,
) -> dict[str, Any]:
    kind = ImportKind(batch.template_kind)
    department = await session.get(Department, batch.department_id)
    if department is None:
        raise ValueError("department no longer exists")
    if parsed.editing and not parsed.structural_errors:
        from defense_grouping.imports_exports.record_edits import preview_edits

        return await preview_edits(session, batch, department, parsed.rows)
    issues = [
        ImportIssue(
            sheet=TEMPLATES[kind].sheet_name,
            row=row_number,
            field=field,
            severity=Severity.ERROR,
            code=code,
            message=message,
        )
        for row_number, field, code, message in parsed.structural_errors
    ]
    commands: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    windows: dict[tuple[str, str], list[tuple[str, str, int]]] = {}
    counts = {"creates": 0, "updates": 0, "unchanged": 0}
    calendar = (
        await CourseCalendar.load(session, batch.department_id)
        if kind is ImportKind.COURSE
        else None
    )
    for row in () if parsed.editing else parsed.rows:
        if kind is ImportKind.STUDENT:
            command, row_issues, action = await validate_student_row(
                session, batch, department, row
            )
        elif kind is ImportKind.TEACHER:
            command, row_issues, action = await validate_teacher_row(
                session, batch, department, row
            )
        elif kind is ImportKind.COURSE:
            assert calendar is not None
            command, row_issues, action = await validate_course_row(session, batch, row, calendar)
        elif kind is ImportKind.LEAVE:
            command, row_issues, action = await validate_leave_row(session, batch, row)
        elif kind is ImportKind.SLOT:
            command, row_issues, action = await validate_slot_row(session, batch, row)
        else:
            command, row_issues, action = await validate_room_row(session, batch, row)
        issues.extend(row_issues)
        if command is None or action is None:
            continue
        business_key = json_key(kind, command)
        if business_key in seen_keys:
            issues.append(issue(row, first_key_field(kind), "duplicate_row", "文件内业务键重复"))
            continue
        seen_keys.add(business_key)
        if kind == ImportKind.SLOT:
            windows.setdefault((command["activity_id"], command["date"]), []).append(
                (command["start_time"], command["end_time"], row.row)
            )
        commands.append(command)
        counts[action] += 1
    for ranges in windows.values():
        last_end, last_row = "", 0
        for start, end, row_number in sorted(ranges):
            if start < last_end:
                issues.append(
                    ImportIssue(
                        sheet=TEMPLATES[kind].sheet_name,
                        row=row_number,
                        field="开始时间",
                        severity=Severity.ERROR,
                        code="slot_overlap",
                        message=f"与本表第 {last_row} 行时段重叠，请错开时间。",
                    )
                )
            if end > last_end:
                last_end, last_row = end, row_number
    return {
        "progress": 100,
        "issues": [item.model_dump(mode="json") for item in issues],
        "commands": commands,
        **counts,
    }


def json_key(kind: ImportKind, command: dict[str, Any]) -> str:
    fields = {
        ImportKind.STUDENT: ("student_number",),
        ImportKind.TEACHER: ("employee_number",),
        ImportKind.COURSE: ("source_fingerprint",),
        ImportKind.LEAVE: ("source_fingerprint",),
        ImportKind.SLOT: ("activity_id", "date", "start_time", "end_time"),
        ImportKind.ROOM: ("campus", "building", "name"),
    }[kind]
    return "|".join(str(command[field]) for field in fields)


def first_key_field(kind: ImportKind) -> str:
    return {
        ImportKind.STUDENT: "学号",
        ImportKind.TEACHER: "工号",
        ImportKind.COURSE: "人员编号",
        ImportKind.LEAVE: "人员编号",
        ImportKind.SLOT: "活动",
        ImportKind.ROOM: "教室",
    }[kind]


async def run_preflight(database: Database, batch_id: int) -> None:
    async with database.session() as session:
        batch = await session.get(ImportBatch, batch_id)
        if batch is None:
            return
        batch.status = ImportStatus.RUNNING
        batch.preview = {"progress": 10, "issues": [], "commands": []}
        await session.commit()
        try:
            loop = asyncio.get_running_loop()
            parsed = await loop.run_in_executor(
                IMPORT_POOL,
                parse_workbook,
                Path(batch.stored_path),
                ImportKind(batch.template_kind),
            )
            preview = await validate_parsed(session, batch, parsed)
            batch.preview = preview
            batch.create_count = cast(int, preview["creates"])
            batch.update_count = cast(int, preview["updates"])
            batch.unchanged_count = cast(int, preview["unchanged"])
            preview_issues = cast(list[dict[str, Any]], preview["issues"])
            has_errors = any(item["severity"] == Severity.ERROR for item in preview_issues)
            batch.status = ImportStatus.READY if not has_errors else ImportStatus.FAILED
            await session.commit()
        except Exception as exc:  # noqa: BLE001 - persistent jobs must capture every worker error
            await session.rollback()
            batch = await session.get(ImportBatch, batch_id)
            if batch is not None:
                batch.status = ImportStatus.FAILED
                batch.preview = {
                    "progress": 100,
                    "issues": [
                        ImportIssue(
                            sheet=batch.template_kind,
                            row=1,
                            field="",
                            severity=Severity.ERROR,
                            code="workbook_parse_failed",
                            message=f"工作簿解析失败：{type(exc).__name__}",
                        ).model_dump(mode="json")
                    ],
                    "commands": [],
                    "creates": 0,
                    "updates": 0,
                    "unchanged": 0,
                }
                await session.commit()


def preview_from_batch(batch: ImportBatch) -> ImportPreview:
    preview = batch.preview or {}
    progress_value = preview.get("progress", 0)
    progress = progress_value if isinstance(progress_value, int) else 0
    return ImportPreview(
        id=batch.id,
        kind=ImportKind(batch.template_kind),
        status=batch.status,
        progress=progress,
        creates=batch.create_count,
        updates=batch.update_count,
        unchanged=batch.unchanged_count,
        changes=cast(list[str], preview.get("changes", [])),
        issues=[
            ImportIssue.model_validate(item)
            for item in cast(list[dict[str, Any]], preview.get("issues", []))
        ],
    )


class ImportWriter(Protocol):
    async def apply(
        self,
        session: AsyncSession,
        batch: ImportBatch,
        commands: list[dict[str, Any]],
    ) -> tuple[int, int, int]: ...


class DefaultImportWriter:
    async def apply(
        self,
        session: AsyncSession,
        batch: ImportBatch,
        commands: list[dict[str, Any]],
    ) -> tuple[int, int, int]:
        if (commands and "edit_row" in commands[0]) or (
            not commands and batch.preview.get("editing")
        ):
            from defense_grouping.imports_exports.record_edits import confirm_edits

            return await confirm_edits(session, batch, commands)
        handler = {
            ImportKind.STUDENT: self._students,
            ImportKind.TEACHER: self._teachers,
            ImportKind.COURSE: self._courses,
            ImportKind.LEAVE: self._leaves,
            ImportKind.SLOT: self._slots,
            ImportKind.ROOM: self._rooms,
        }[ImportKind(batch.template_kind)]
        return await handler(session, batch, commands)

    async def _students(
        self, session: AsyncSession, batch: ImportBatch, commands: list[dict[str, Any]]
    ) -> tuple[int, int, int]:
        creates = updates = unchanged = 0
        for command in commands:
            major = await session.get(Major, int(command["major_id"]))
            advisor = await session.get(Teacher, int(command["advisor_id"]))
            direction_ids = {int(item) for item in command["direction_ids"]}
            if (
                major is None
                or major.department_id != batch.department_id
                or advisor is None
                or advisor.department_id != batch.department_id
            ):
                raise ValueError("student references changed after preflight")
            await validate_directions(session, batch.department_id, direction_ids)
            student = await session.scalar(
                select(Student).where(Student.student_number == command["student_number"])
            )
            if student is None:
                student = Student(
                    student_number=command["student_number"],
                    department_id=batch.department_id,
                    name=command["name"],
                    major_id=major.id,
                    advisor_id=advisor.id,
                    grade=command["grade"],
                    is_active=True,
                )
                session.add(student)
                await session.flush()
                creates += 1
            else:
                if student.department_id != batch.department_id:
                    raise ValueError("student belongs to another department")
                if await _person_unchanged(session, student, command):
                    unchanged += 1
                    continue
                student.name = command["name"]
                student.major_id = major.id
                student.advisor_id = advisor.id
                student.grade = command["grade"]
                student.is_active = True
                student.version += 1
                await session.execute(
                    delete(StudentDirection).where(StudentDirection.student_id == student.id)
                )
                updates += 1
            session.add_all(
                [
                    StudentDirection(student_id=student.id, direction_id=direction_id)
                    for direction_id in direction_ids
                ]
            )
        return creates, updates, unchanged

    async def _teachers(
        self, session: AsyncSession, batch: ImportBatch, commands: list[dict[str, Any]]
    ) -> tuple[int, int, int]:
        creates = updates = unchanged = 0
        for command in commands:
            direction_ids = {int(item) for item in command["direction_ids"]}
            await validate_directions(session, batch.department_id, direction_ids)
            teacher = await session.scalar(
                select(Teacher).where(Teacher.employee_number == command["employee_number"])
            )
            if teacher is None:
                teacher = Teacher(
                    employee_number=command["employee_number"],
                    department_id=batch.department_id,
                    name=command["name"],
                    title=command["title"],
                    title_rank=command["title_rank"],
                    workload_limit=command["workload_limit"],
                    is_active=True,
                )
                session.add(teacher)
                await session.flush()
                creates += 1
            else:
                if teacher.department_id != batch.department_id:
                    raise ValueError("teacher belongs to another department")
                if await _person_unchanged(session, teacher, command):
                    unchanged += 1
                    continue
                teacher.name = command["name"]
                teacher.title = command["title"]
                teacher.title_rank = command["title_rank"]
                teacher.workload_limit = command["workload_limit"]
                teacher.is_active = True
                teacher.version += 1
                await session.execute(
                    delete(TeacherDirection).where(TeacherDirection.teacher_id == teacher.id)
                )
                updates += 1
            session.add_all(
                [
                    TeacherDirection(teacher_id=teacher.id, direction_id=direction_id)
                    for direction_id in direction_ids
                ]
            )
        return creates, updates, unchanged

    async def _courses(
        self, session: AsyncSession, batch: ImportBatch, commands: list[dict[str, Any]]
    ) -> tuple[int, int, int]:
        creates = unchanged = 0
        calendar = await CourseCalendar.load(session, batch.department_id)
        for command in commands:
            # A new, moved or edited term can change the time without changing row counts.
            if not calendar.matches_preview(command):
                raise APIError(
                    status_code=409,
                    code="import_preview_changed",
                    message="学期或节次表已变化，请重新预检课程占用。",
                )
            existing = await session.scalar(
                select(CourseOccupancy.id).where(
                    CourseOccupancy.department_id == batch.department_id,
                    CourseOccupancy.source_fingerprint == command["source_fingerprint"],
                )
            )
            if existing is not None:
                unchanged += 1
                continue
            session.add(
                CourseOccupancy(
                    department_id=batch.department_id,
                    person_type=PersonType(command["person_type"]),
                    person_id=int(command["person_id"]),
                    academic_term_id=command["academic_term_id"],
                    teaching_week=command["teaching_week"],
                    weekday=command["weekday"],
                    start_section=command["start_section"],
                    end_section=command["end_section"],
                    starts_at=datetime.fromisoformat(command["starts_at"]),
                    ends_at=datetime.fromisoformat(command["ends_at"]),
                    source_fingerprint=command["source_fingerprint"],
                )
            )
            creates += 1
        return creates, 0, unchanged

    async def _leaves(
        self, session: AsyncSession, batch: ImportBatch, commands: list[dict[str, Any]]
    ) -> tuple[int, int, int]:
        creates = unchanged = 0
        for command in commands:
            if await _leave_exists(session, batch.department_id, command):
                unchanged += 1
                continue
            session.add(
                LeaveRecord(
                    department_id=batch.department_id,
                    person_type=PersonType(command["person_type"]),
                    person_id=int(command["person_id"]),
                    starts_at=datetime.fromisoformat(command["starts_at"]),
                    ends_at=datetime.fromisoformat(command["ends_at"]),
                    reason=command["reason"],
                    source_fingerprint=command["source_fingerprint"],
                )
            )
            creates += 1
        return creates, 0, unchanged

    async def _slots(
        self, session: AsyncSession, batch: ImportBatch, commands: list[dict[str, Any]]
    ) -> tuple[int, int, int]:
        del batch
        creates = updates = unchanged = 0
        for command in commands:
            activity_id = int(command["activity_id"])
            await lock_activity(session, activity_id)
            slot_date = date.fromisoformat(command["date"])
            start_time = time.fromisoformat(command["start_time"])
            end_time = time.fromisoformat(command["end_time"])
            slot = await session.scalar(
                select(DefenseSlot).where(
                    DefenseSlot.activity_id == activity_id,
                    DefenseSlot.slot_date == slot_date,
                    DefenseSlot.start_time == start_time,
                    DefenseSlot.end_time == end_time,
                )
            )
            if slot is None or slot.is_custom:
                await _check_standard_slot(session, activity_id, slot_date, start_time, end_time)
            if slot is None:
                session.add(
                    DefenseSlot(
                        activity_id=activity_id,
                        slot_date=slot_date,
                        start_time=start_time,
                        end_time=end_time,
                        max_groups=command["max_groups"],
                    )
                )
                creates += 1
            elif _slot_unchanged(slot, command["max_groups"]):
                unchanged += 1
            else:
                await require_editable_slot(session, slot)
                slot.is_custom = False
                slot.max_groups = command["max_groups"]
                slot.version += 1
                updates += 1
        return creates, updates, unchanged

    async def _rooms(
        self, session: AsyncSession, batch: ImportBatch, commands: list[dict[str, Any]]
    ) -> tuple[int, int, int]:
        creates = updates = unchanged = 0
        for command in commands:
            room = await session.scalar(
                select(Room).where(
                    Room.campus == command["campus"],
                    Room.building == command["building"],
                    Room.name == command["name"],
                )
            )
            if room is None:
                room = Room(
                    department_id=batch.department_id,
                    campus=command["campus"],
                    building=command["building"],
                    name=command["name"],
                    capacity=command["capacity"],
                )
                session.add(room)
                await session.flush()
                creates += 1
                interval = (
                    _room_interval(command["availability"]) if command["availability"] else None
                )
            else:
                if room.department_id != batch.department_id:
                    raise ValueError("room belongs to another department")
                interval = await _missing_room_interval(session, room.id, command["availability"])
                if room.capacity == command["capacity"] and interval is None:
                    unchanged += 1
                    continue
                room.capacity = command["capacity"]
                room.version += 1
                updates += 1
            if interval is not None:
                available_date, start_time, end_time = interval
                session.add(
                    RoomAvailability(
                        room_id=room.id,
                        available_date=available_date,
                        start_time=start_time,
                        end_time=end_time,
                    )
                )
        return creates, updates, unchanged


async def confirm_import(
    session: AsyncSession,
    batch: ImportBatch,
    writer: ImportWriter,
    *,
    actor_id: int,
    request_id: str,
) -> ImportResult:
    batch_id = batch.id
    path = Path(batch.stored_path)
    if not path.is_file() or file_sha256(path) != batch.file_sha256:
        raise APIError(
            status_code=409,
            code="import_file_changed",
            message="上传文件在预检后发生变化，请重新上传",
        )
    if batch.status is not ImportStatus.READY:
        raise APIError(
            status_code=409,
            code="import_not_ready",
            message="导入批次尚未通过预检或已经确认",
        )
    commands = cast(list[dict[str, Any]], batch.preview.get("commands", []))
    try:
        creates, updates, unchanged = await writer.apply(session, batch, commands)
        if (creates, updates, unchanged) != (
            batch.create_count,
            batch.update_count,
            batch.unchanged_count,
        ):
            raise APIError(
                status_code=409,
                code="import_preview_changed",
                message="预检后数据发生变化，导入数量与预检不一致。本次未写入，请重新选择文件并预检。",
            )
        batch.status = ImportStatus.CONFIRMED
        batch.create_count = creates
        batch.update_count = updates
        batch.unchanged_count = unchanged
        batch.confirmed_at = datetime.now(UTC)
        await write_audit(
            session,
            actor_id=actor_id,
            action="import.confirmed",
            object_type="import_batch",
            object_id=batch_id,
            request_id=request_id,
            before_summary={"status": ImportStatus.READY.value},
            after_summary={
                "status": ImportStatus.CONFIRMED.value,
                "creates": creates,
                "updates": updates,
                "unchanged": unchanged,
            },
        )
        await session.commit()
    except Exception as exc:
        await session.rollback()
        failed_batch = await session.get(ImportBatch, batch_id)
        if failed_batch is not None:
            failed_batch.status = ImportStatus.FAILED
            await session.commit()
        if isinstance(exc, APIError):
            raise
        raise APIError(
            status_code=500,
            code="import_write_failed",
            message="导入写入失败，全部数据已回滚",
        ) from exc
    return ImportResult(
        id=batch_id,
        status=batch.status,
        creates=creates,
        updates=updates,
        unchanged=unchanged,
    )
