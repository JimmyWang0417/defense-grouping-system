"""Write and read revisioned edit sheets separately from blank import templates."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from typing import Any
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.db.base import as_utc
from defense_grouping.db.types import PersonType
from defense_grouping.imports_exports.schemas import ImportKind
from defense_grouping.models.availability import (
    CourseOccupancy,
    LeaveRecord,
    Room,
    RoomAvailability,
)
from defense_grouping.models.defense import DefenseActivity, DefenseSlot
from defense_grouping.models.master import (
    Department,
    Direction,
    Major,
    Student,
    StudentDirection,
    Teacher,
    TeacherDirection,
)


@dataclass(frozen=True)
class EditSheet:
    name: str
    identity: tuple[str, ...]
    editable: tuple[str, ...]

    @property
    def columns(self) -> tuple[str, ...]:
        return ("记录编号", "修订号", *self.identity, *self.editable)


SHEETS = {
    ImportKind.STUDENT: EditSheet(
        "修改学生信息", ("学号", "院系"), ("姓名", "专业", "年级", "专业方向", "导师工号")
    ),
    ImportKind.TEACHER: EditSheet(
        "修改教师信息", ("工号", "院系"), ("姓名", "职称", "职称等级", "专业方向", "工作量上限")
    ),
    ImportKind.COURSE: EditSheet(
        "修改课程占用", ("人员类型", "人员编号", "姓名"), ("开始时间", "结束时间")
    ),
    ImportKind.LEAVE: EditSheet(
        "修改请假记录", ("人员类型", "人员编号", "姓名"), ("开始时间", "结束时间", "原因")
    ),
    ImportKind.ROOM: EditSheet("修改教室信息", (), ("校区", "楼宇", "教室", "容量")),
    ImportKind.SLOT: EditSheet(
        "修改答辩时段", ("活动",), ("日期", "开始时间", "结束时间", "最大组数")
    ),
}
WINDOWS = EditSheet("修改开放时段", ("校区", "楼宇", "教室"), ("日期", "开始时间", "结束时间"))
LOCAL = ZoneInfo("Asia/Shanghai")
type Snapshot = dict[int, dict[str, str]]


def as_cell(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    return str(value).strip() if value is not None else ""


def local_time(value: datetime) -> str:
    return as_cell(as_utc(value).astimezone(LOCAL).replace(tzinfo=None))


async def snapshot(
    session: AsyncSession, dept: Department, kind: ImportKind, *, windows: bool = False
) -> Snapshot:
    spec = WINDOWS if windows else SHEETS[kind]
    result: Snapshot = {}

    def add(key: int, version: object, *values: object) -> None:
        result[key] = dict(zip(spec.columns, map(as_cell, (key, version, *values)), strict=True))

    if windows:
        statement = (
            select(RoomAvailability, Room)
            .join(Room, Room.id == RoomAvailability.room_id)
            .where(Room.department_id == dept.id)
            .order_by(RoomAvailability.id)
        )
        for window, location in await session.execute(statement):
            add(
                window.id,
                as_utc(window.updated_at).isoformat(),
                location.campus,
                location.building,
                location.name,
                window.available_date,
                window.start_time,
                window.end_time,
            )
    elif kind is ImportKind.SLOT:
        slots = (
            select(DefenseSlot, DefenseActivity.name)
            .join(DefenseActivity)
            .where(DefenseActivity.department_id == dept.id, DefenseSlot.is_custom.is_(False))
            .order_by(DefenseSlot.activity_id, DefenseSlot.slot_date, DefenseSlot.start_time)
        )
        for slot, activity in await session.execute(slots):
            add(
                slot.id,
                slot.version,
                activity,
                slot.slot_date,
                slot.start_time,
                slot.end_time,
                slot.max_groups,
            )
    elif kind is ImportKind.ROOM:
        for room in await session.scalars(
            select(Room)
            .where(Room.department_id == dept.id)
            .order_by(Room.campus, Room.building, Room.name)
        ):
            add(room.id, room.version, room.campus, room.building, room.name, room.capacity)
    elif kind in {ImportKind.STUDENT, ImportKind.TEACHER}:
        directions: dict[int, list[str]] = defaultdict(list)
        key = (
            StudentDirection.student_id
            if kind is ImportKind.STUDENT
            else TeacherDirection.teacher_id
        )
        link = (
            StudentDirection.direction_id
            if kind is ImportKind.STUDENT
            else TeacherDirection.direction_id
        )
        for person_id, label in await session.execute(
            select(key, Direction.name)
            .join(Direction, Direction.id == link)
            .where(Direction.department_id == dept.id)
            .order_by(Direction.name)
        ):
            directions[person_id].append(label)
        if kind is ImportKind.STUDENT:
            students = (
                select(Student, Major.name, Teacher.employee_number)
                .join(Major, Major.id == Student.major_id)
                .join(Teacher, Teacher.id == Student.advisor_id)
                .where(
                    Student.department_id == dept.id,
                    Student.is_active.is_(True),
                    Major.department_id == dept.id,
                    Teacher.department_id == dept.id,
                )
                .order_by(Student.student_number)
            )
            for student, major, advisor in await session.execute(students):
                add(
                    student.id,
                    student.version,
                    student.student_number,
                    dept.name,
                    student.name,
                    major,
                    student.grade,
                    "、".join(directions[student.id]),
                    advisor,
                )
        else:
            for teacher in await session.scalars(
                select(Teacher)
                .where(Teacher.department_id == dept.id, Teacher.is_active.is_(True))
                .order_by(Teacher.employee_number)
            ):
                add(
                    teacher.id,
                    teacher.version,
                    teacher.employee_number,
                    dept.name,
                    teacher.name,
                    teacher.title,
                    teacher.title_rank,
                    "、".join(directions[teacher.id]),
                    teacher.workload_limit,
                )
    else:
        model = CourseOccupancy if kind is ImportKind.COURSE else LeaveRecord
        for person_type, party, number, label in (
            (PersonType.TEACHER, Teacher, Teacher.employee_number, "教师"),
            (PersonType.STUDENT, Student, Student.student_number, "学生"),
        ):
            periods = (
                select(model, number, party.name)
                .join(party, party.id == model.person_id)
                .where(
                    model.department_id == dept.id,
                    party.department_id == dept.id,
                    model.person_type == person_type,
                )
                .order_by(number, model.starts_at)
            )
            for period, identifier, person_name in await session.execute(periods):
                extra = [period.reason] if isinstance(period, LeaveRecord) else []
                add(
                    period.id,
                    period.version,
                    label,
                    identifier,
                    person_name,
                    local_time(period.starts_at),
                    local_time(period.ends_at),
                    *extra,
                )
    return result


def _render(sheet: Worksheet, spec: EditSheet, rows: Snapshot) -> None:
    sheet.title = spec.name
    sheet.append(spec.columns)
    for record in rows.values():
        sheet.append([record[col] for col in spec.columns])
    sheet.freeze_panes = "C2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.row_dimensions[1].height = 26
    for i, col in enumerate(spec.columns, 1):
        edit = col in spec.editable
        header = sheet.cell(1, i)
        header.fill = PatternFill("solid", fgColor="096E75" if edit else "445D7B")
        header.font = Font(color="FFFFFF", bold=True)
        header.alignment = Alignment(horizontal="center")
        column = sheet.column_dimensions[get_column_letter(i)]
        column.width = min(
            56,
            max(
                14,
                2 * len(col) + 5,
                max(
                    (len(r[col]) + sum(not c.isascii() for c in r[col]) + 4 for r in rows.values()),
                    default=0,
                ),
            ),
        )
        column.number_format = "@"
        for cell in sheet.iter_cols(min_col=i, max_col=i, min_row=2, max_row=sheet.max_row):
            for item in cell:
                item.data_type = "s"
                item.number_format = "@"
                if not edit:
                    item.fill = PatternFill("solid", fgColor="EBF0F6")
    sheet.sheet_view.showGridLines = True


async def export_records(session: AsyncSession, department_id: int, kind: ImportKind) -> bytes:
    department = await session.get(Department, department_id)
    if not department:
        raise APIError(status_code=404, code="missing_department", message="所选院系不存在。")
    rows = await snapshot(session, department, kind)
    if not rows:
        raise APIError(
            status_code=422,
            code="no_records",
            message="本院还没有这类记录。请下载空白模板新增，或先在网页中录入。",
        )
    workbook = Workbook()
    sheet = workbook.active
    assert isinstance(sheet, Worksheet)
    _render(sheet, SHEETS[kind], rows)
    if kind is ImportKind.ROOM:
        windows = await snapshot(session, department, kind, windows=True)
        if windows:
            _render(workbook.create_sheet(), WINDOWS, windows)
    instructions = workbook.create_sheet("填写说明")
    instructions.column_dimensions["A"].width = 105
    for text in [
        "这份表用于修改已有记录。请在原行填写白色区域，保留灰色列与表头。",
        "可删除不需要修改的行。删去一行不会删除系统里的记录。新增记录请另用空白模板。",
        "保存为 .xlsx，回到「数据导入」，选择同一资料类型和院系，点击「选择文件并预检」。",
        "预检后核对改动，点击「确认导入」后才会写入。如果提示修订号过期，请重新下载。",
        "日期按 2026-12-21 填写，时间按 10:15 填写。带日期的时间如 2026-12-21 10:15，均为北京时间。",
        "已用于方案的时段受保护。要修改已发布安排，请在「方案管理」中另存为草稿。",
        "课表改为具体起止时间后，原先的学期、教学周和节次标记会清空。专业方向之间用顿号分隔。",
    ]:
        instructions.append([text])
        instructions.row_dimensions[instructions.max_row].height = 24
    out = BytesIO()
    workbook.save(out)
    return out.getvalue()


def edit_values(
    sheet: Worksheet, spec: EditSheet
) -> tuple[list[tuple[int, dict[str, Any]]], list[tuple[int, str, str, str]]]:
    rows: list[tuple[int, dict[str, Any]]] = []
    errors: list[tuple[int, str, str, str]] = []
    if (
        sheet.max_column != len(spec.columns)
        or tuple(cell.value for cell in sheet[1]) != spec.columns
    ):
        return [], [(1, "", "invalid_headers", f"请保留「{spec.name}」工作表的原始表头和顺序。")]
    if sheet.max_row > 20001:
        return [], [(1, "", "too_many_rows", "一次最多修改 20000 行。")]
    seen: set[str] = set()
    for index, cells in enumerate(sheet.iter_rows(min_row=2), 2):
        if all(c.value in (None, "") for c in cells):
            continue
        if any(c.data_type in {"e", "f"} for c in cells):
            errors.append((index, "", "invalid_cell", "请直接填写内容，不能包含公式或错误值。"))
            continue
        data = {
            key: as_cell(
                c.value.date() if key == "日期" and isinstance(c.value, datetime) else c.value
            )
            for key, c in zip(spec.columns, cells, strict=True)
        }
        identifier = data["记录编号"]
        if (
            not identifier.isascii()
            or not identifier.isdecimal()
            or len(identifier) > 10
            or not data["修订号"]
        ):
            errors.append(
                (
                    index,
                    "记录编号",
                    "edit_identity",
                    "请保留原记录编号和修订号，新增记录请用空白模板。",
                )
            )
        elif identifier in seen:
            errors.append((index, "记录编号", "duplicate_row", "同一记录只允许出现一次。"))
        else:
            rows.append((index, data))
            seen.add(identifier)
    return rows, errors
