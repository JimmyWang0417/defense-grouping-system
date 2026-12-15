from collections.abc import Iterable
from io import BytesIO
from math import ceil
from unicodedata import east_asian_width
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.db.base import as_utc
from defense_grouping.models.availability import Room
from defense_grouping.models.defense import (
    DefenseActivity,
    DefenseGroup,
    DefenseSlot,
    PanelAssignment,
    PlanStatus,
    SchedulePlan,
    StudentAssignment,
)
from defense_grouping.models.master import Student, Teacher

BEIJING = ZoneInfo("Asia/Shanghai")
CONSTRAINT_LABELS = {
    "advisor_conflict": "导师回避",
    "course_conflict": "课程冲突",
    "leave_conflict": "请假冲突",
    "workload_limit": "教师工作量上限",
}
METRIC_LABELS = {
    "student_balance": "最大组与最小组人数差",
    "teacher_load_balance": "教师工作量偏差（按教师人数放大）",
    "direction_mismatch": "专业方向未匹配的学生数",
    "schedule_gaps": "教师时段间隔罚分",
    "approved_exception_use": "已用例外数",
    "weighted_total": "加权总罚分（越低越好）",
    "manually_adjusted": "是否手动调整",
}
HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(name="微软雅黑", size=10, color="FFFFFF", bold=True)
BODY_FONT = Font(name="微软雅黑", size=10, color="18324A")
ROW_FILL = PatternFill("solid", fgColor="F0F6FC")
BODY_ALIGNMENT = Alignment(vertical="center", wrap_text=True)


def _text_width(text: str) -> int:
    return sum(2 if east_asian_width(char) in ("W", "F") else 1 for char in text)


def _roster(labels: Iterable[str]) -> str:
    """Keep each person's name and number together when wrapping a long list."""
    lines: list[str] = []
    line = ""
    for label in labels:
        candidate = f"{line}、{label}" if line else label
        if line and _text_width(candidate) > 42:
            lines.append(line)
            line = label
        else:
            line = candidate
    if line:
        lines.append(line)
    return "\n".join(lines)


def _format_sheet(sheet: Worksheet) -> None:
    # Set the filter only after the body has been populated.
    sheet.auto_filter.ref = sheet.dimensions
    sheet.row_dimensions[1].height = 26
    sheet.print_title_rows = "1:1"
    sheet.page_setup.orientation = "landscape" if sheet.max_column > 5 else "portrait"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    line_counts: dict[int, int] = {}
    for index, column in enumerate(sheet.columns, start=1):
        width = max(12, _text_width(str(column[0].value)) + 7)
        for row_index, cell in enumerate(column[1:], start=2):
            cell.alignment = BODY_ALIGNMENT
            cell.font = BODY_FONT
            if row_index % 2 == 0:
                cell.fill = ROW_FILL
            if isinstance(cell.value, str):
                # This is a static report. Even a name beginning with "=" is literal text.
                cell.data_type = "s"
                cell.number_format = "@"
            if cell.value is None:
                continue
            lengths = [_text_width(line) for line in str(cell.value).split("\n")]
            width = max(width, min(58, max(lengths) + 4))
            lines = sum(max(1, ceil(length / 54)) for length in lengths)
            line_counts[row_index] = max(lines, line_counts.get(row_index, 1))
        sheet.column_dimensions[get_column_letter(index)].width = width
    for row, lines in line_counts.items():
        sheet.row_dimensions[row].height = min(409, 17 * lines + 6)


def _number(value: object) -> int | None:
    """Exception snapshots may contain JSON numbers or decimal strings."""
    text = str(value)
    if text.isdecimal() and len(text) <= 10 and 0 < int(text) <= 2147483647:
        return int(text)
    return None


def _snapshot_ids(plan: SchedulePlan, field: str) -> set[int]:
    return {
        key for item in plan.exception_snapshot if (key := _number(item.get(field))) is not None
    }


def _label(labels: dict[int, str], value: object, missing: str) -> str:
    return "" if value in (None, "") else labels.get(_number(value) or 0, missing)


def _header(sheet: Worksheet, values: list[str]) -> None:
    sheet.append(values)
    for cell in sheet[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
    sheet.freeze_panes = "A2"


async def export_plan_workbook(session: AsyncSession, plan: SchedulePlan) -> bytes:
    if plan.status != PlanStatus.PUBLISHED:
        raise APIError(status_code=409, code="plan_not_published", message="只能导出已发布方案")
    activity = await session.get(DefenseActivity, plan.activity_id)
    if activity is None:
        raise APIError(status_code=404, code="activity_not_found", message="答辩活动不存在")
    groups = list(
        await session.scalars(
            select(DefenseGroup)
            .where(DefenseGroup.plan_id == plan.id)
            .order_by(DefenseGroup.code, DefenseGroup.id)
        )
    )
    group_ids = [group.id for group in groups]
    slot_ids = {group.slot_id for group in groups} | _snapshot_ids(plan, "slot_id")
    slots = (
        {
            slot.id: slot
            for slot in await session.scalars(
                select(DefenseSlot).where(
                    DefenseSlot.activity_id == plan.activity_id, DefenseSlot.id.in_(slot_ids)
                )
            )
        }
        if slot_ids
        else {}
    )
    rooms = (
        {
            room.id: room
            for room in await session.scalars(
                select(Room).where(Room.id.in_(group.room_id for group in groups))
            )
        }
        if groups
        else {}
    )
    student_assignments = (
        list(
            await session.scalars(
                select(StudentAssignment).where(StudentAssignment.group_id.in_(group_ids))
            )
        )
        if group_ids
        else []
    )
    panel_assignments = (
        list(
            await session.scalars(
                select(PanelAssignment).where(PanelAssignment.group_id.in_(group_ids))
            )
        )
        if group_ids
        else []
    )
    # A person in an exception can be an advisor outside the assigned panel.
    person_ids = _snapshot_ids(plan, "person_id")
    student_ids = (
        {item.student_id for item in student_assignments}
        | _snapshot_ids(plan, "student_id")
        | person_ids
    )
    teacher_ids = (
        {item.teacher_id for item in panel_assignments}
        | _snapshot_ids(plan, "teacher_id")
        | person_ids
    )
    students = (
        {
            student.id: student
            for student in await session.scalars(
                select(Student).where(
                    Student.department_id == activity.department_id, Student.id.in_(student_ids)
                )
            )
        }
        if student_ids
        else {}
    )
    teachers = (
        {
            teacher.id: teacher
            for teacher in await session.scalars(
                select(Teacher).where(
                    Teacher.department_id == activity.department_id, Teacher.id.in_(teacher_ids)
                )
            )
        }
        if teacher_ids
        else {}
    )
    students_by_group: dict[int, list[StudentAssignment]] = {}
    panels_by_group: dict[int, list[PanelAssignment]] = {}
    for student_assignment in student_assignments:
        students_by_group.setdefault(student_assignment.group_id, []).append(student_assignment)
    for panel_assignment in panel_assignments:
        panels_by_group.setdefault(panel_assignment.group_id, []).append(panel_assignment)

    workbook = Workbook()
    summary = workbook.active
    assert summary is not None
    summary.title = "分组总表"
    _header(summary, ["组号", "日期", "开始", "结束", "教室", "组长", "答辩教师", "学生"])
    for group in groups:
        slot = slots[group.slot_id]
        room = rooms[group.room_id]
        panels = panels_by_group.get(group.id, [])
        group_students = students_by_group.get(group.id, [])
        chair = next((item for item in panels if item.is_chair), None)
        summary.append(
            [
                group.code,
                slot.slot_date.isoformat(),
                slot.start_time.isoformat(timespec="minutes"),
                slot.end_time.isoformat(timespec="minutes"),
                f"{room.campus}/{room.building}/{room.name}",
                teachers[chair.teacher_id].name if chair else "",
                _roster(
                    teachers[item.teacher_id].name
                    for item in sorted(
                        panels, key=lambda value: teachers[value.teacher_id].employee_number
                    )
                ),
                _roster(
                    f"{students[item.student_id].student_number} {students[item.student_id].name}"
                    for item in sorted(
                        group_students,
                        key=lambda value: students[value.student_id].student_number,
                    )
                ),
            ]
        )

    teacher_sheet = workbook.create_sheet("教师安排")
    _header(teacher_sheet, ["工号", "姓名", "组号", "是否组长", "日期", "时段", "教室"])
    for group in groups:
        slot = slots[group.slot_id]
        room = rooms[group.room_id]
        for panel_assignment in sorted(
            panels_by_group.get(group.id, []),
            key=lambda value: teachers[value.teacher_id].employee_number,
        ):
            teacher = teachers[panel_assignment.teacher_id]
            teacher_sheet.append(
                [
                    teacher.employee_number,
                    teacher.name,
                    group.code,
                    "是" if panel_assignment.is_chair else "否",
                    slot.slot_date.isoformat(),
                    f"{slot.start_time:%H:%M}-{slot.end_time:%H:%M}",
                    f"{room.campus}/{room.building}/{room.name}",
                ]
            )

    student_sheet = workbook.create_sheet("学生安排")
    _header(student_sheet, ["学号", "姓名", "组号", "日期", "时段", "教室"])
    for group in groups:
        slot = slots[group.slot_id]
        room = rooms[group.room_id]
        for student_assignment in sorted(
            students_by_group.get(group.id, []),
            key=lambda value: students[value.student_id].student_number,
        ):
            student = students[student_assignment.student_id]
            student_sheet.append(
                [
                    student.student_number,
                    student.name,
                    group.code,
                    slot.slot_date.isoformat(),
                    f"{slot.start_time:%H:%M}-{slot.end_time:%H:%M}",
                    f"{room.campus}/{room.building}/{room.name}",
                ]
            )

    room_sheet = workbook.create_sheet("教室时段")
    _header(room_sheet, ["日期", "开始", "结束", "校区", "楼宇", "教室", "组号"])
    for group in groups:
        slot = slots[group.slot_id]
        room = rooms[group.room_id]
        room_sheet.append(
            [
                slot.slot_date.isoformat(),
                slot.start_time.isoformat(timespec="minutes"),
                slot.end_time.isoformat(timespec="minutes"),
                room.campus,
                room.building,
                room.name,
                group.code,
            ]
        )

    exception_sheet = workbook.create_sheet("冲突与例外")
    _header(
        exception_sheet,
        ["例外编号", "约束类型", "教师", "学生", "人员", "时段"],
    )
    teacher_labels = {key: f"{row.employee_number} {row.name}" for key, row in teachers.items()}
    student_labels = {key: f"{row.student_number} {row.name}" for key, row in students.items()}
    people = {key: f"教师 {label}" for key, label in teacher_labels.items()}
    people.update({key: f"学生 {label}" for key, label in student_labels.items()})
    slot_labels = {
        key: f"{row.slot_date} {row.start_time:%H:%M}-{row.end_time:%H:%M}"
        for key, row in slots.items()
    }
    for item in plan.exception_snapshot:
        exception_sheet.append(
            [
                str(_number(item.get("id")) or ""),
                CONSTRAINT_LABELS.get(str(item.get("constraint_code")), "其他约束"),
                _label(teacher_labels, item.get("teacher_id"), "未找到教师档案"),
                _label(student_labels, item.get("student_id"), "未找到学生档案"),
                _label(people, item.get("person_id"), "未找到人员档案"),
                _label(slot_labels, item.get("slot_id"), "未找到答辩时段"),
            ]
        )

    metadata = workbook.create_sheet("方案信息")
    _header(metadata, ["字段", "值"])
    metadata.append(["方案版本", plan.version_number])
    metadata.append(["方案编号", str(plan.id)])
    metadata.append(["活动编号", str(plan.activity_id)])
    metadata.append(["状态", "已发布"])
    published = as_utc(plan.published_at).astimezone(BEIJING) if plan.published_at else None
    metadata.append(
        ["发布时间", published.isoformat(sep=" ", timespec="seconds") if published else ""]
    )
    metadata.append(["时间基准", "北京时间（UTC+08:00）"])
    metadata.append(["活动名称", activity.name])
    for key, value in sorted(plan.quality_metrics.items()):
        label = METRIC_LABELS.get(key, f"其他指标（{key}）")
        if isinstance(value, bool):
            value = "是" if value else "否"
        metadata.append([label, value])

    for sheet in workbook.worksheets:
        _format_sheet(sheet)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
