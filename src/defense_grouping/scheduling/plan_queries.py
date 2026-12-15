"""Read and compare plans without changing their publication state."""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.models.availability import (
    Room,
)
from defense_grouping.models.defense import (
    ActivityRoom,
    DefenseGroup,
    DefenseSlot,
    PanelAssignment,
    SchedulePlan,
    StudentAssignment,
)
from defense_grouping.models.master import (
    Student,
    Teacher,
)
from defense_grouping.scheduling.domain import (
    GroupSolution,
    ScheduleSolution,
)
from defense_grouping.scheduling.reschedule import (
    slot_label,
)
from defense_grouping.scheduling.schemas import (
    GroupRead,
    PersonReference,
    PlanComparison,
    PlanRead,
    ResourceOption,
)


def _integer_value(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int | float):
        return int(value)
    return default


def _numeric_value(value: object) -> float:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int | float):
        return float(value)
    return 0


async def plan_solution(session: AsyncSession, plan: SchedulePlan) -> ScheduleSolution:
    groups = list(
        await session.scalars(
            select(DefenseGroup)
            .where(DefenseGroup.plan_id == plan.id)
            .order_by(DefenseGroup.code, DefenseGroup.id)
        )
    )
    students = list(
        await session.scalars(select(StudentAssignment).where(StudentAssignment.plan_id == plan.id))
    )
    panels = list(
        await session.scalars(select(PanelAssignment).where(PanelAssignment.plan_id == plan.id))
    )
    students_by_group: dict[int, list[str]] = defaultdict(list)
    teachers_by_group: dict[int, list[str]] = defaultdict(list)
    chairs: dict[int, str] = {}
    for student_assignment in students:
        students_by_group[student_assignment.group_id].append(str(student_assignment.student_id))
    for panel_assignment in panels:
        teachers_by_group[panel_assignment.group_id].append(str(panel_assignment.teacher_id))
        if panel_assignment.is_chair:
            chairs[panel_assignment.group_id] = str(panel_assignment.teacher_id)
    return ScheduleSolution(
        groups=tuple(
            GroupSolution(
                id=str(group.id),
                student_ids=tuple(sorted(students_by_group[group.id])),
                teacher_ids=tuple(sorted(teachers_by_group[group.id])),
                chair_id=chairs.get(group.id, ""),
                slot_id=str(group.slot_id),
                room_id=str(group.room_id),
            )
            for group in groups
        ),
        objective_components=tuple(
            sorted(
                (key, _integer_value(value))
                for key, value in plan.quality_metrics.items()
                if isinstance(value, int | float) and not isinstance(value, bool)
            )
        ),
    )


def person_reference(person: Student | Teacher) -> PersonReference:
    number = person.student_number if isinstance(person, Student) else person.employee_number
    return PersonReference(id=person.id, number=number, name=person.name)


def room_label(room: Room) -> str:
    return " · ".join(
        part for part in (room.campus, f"{room.building} {room.name}".strip()) if part
    )


async def plan_read(session: AsyncSession, plan: SchedulePlan) -> PlanRead:
    solution = await plan_solution(session, plan)
    groups = await session.scalars(
        select(DefenseGroup).where(DefenseGroup.plan_id == plan.id).order_by(DefenseGroup.code)
    )
    solution_by_id = {int(item.id): item for item in solution.groups}
    student_ids = {int(identifier) for item in solution.groups for identifier in item.student_ids}
    teacher_ids = {int(identifier) for item in solution.groups for identifier in item.teacher_ids}
    students = {
        row.id: person_reference(row)
        for row in await session.scalars(select(Student).where(Student.id.in_(student_ids)))
    }
    teachers = {
        row.id: person_reference(row)
        for row in await session.scalars(select(Teacher).where(Teacher.id.in_(teacher_ids)))
    }
    slots = {
        slot.id: slot
        for slot in await session.scalars(
            select(DefenseSlot)
            .where(
                DefenseSlot.activity_id == plan.activity_id,
                or_(
                    DefenseSlot.is_custom.is_(False),
                    DefenseSlot.id.in_(
                        select(DefenseGroup.slot_id).where(DefenseGroup.plan_id == plan.id)
                    ),
                ),
            )
            .order_by(DefenseSlot.slot_date, DefenseSlot.start_time)
        )
    }
    activity_room_ids = set(
        await session.scalars(
            select(ActivityRoom.room_id).where(ActivityRoom.activity_id == plan.activity_id)
        )
    )
    group_rows = groups.all()
    rooms = {
        room.id: room_label(room)
        for room in await session.scalars(
            select(Room)
            .where(Room.id.in_(activity_room_ids | {group.room_id for group in group_rows}))
            .order_by(Room.building, Room.name)
        )
    }
    group_details = []
    for group in group_rows:
        assignment = solution_by_id[group.id]
        members = [int(identifier) for identifier in assignment.student_ids]
        panel = [int(identifier) for identifier in assignment.teacher_ids]
        chair_id = int(assignment.chair_id)
        group_details.append(
            GroupRead(
                id=group.id,
                code=group.code,
                slot_id=group.slot_id,
                room_id=group.room_id,
                student_ids=members,
                teacher_ids=panel,
                chair_id=chair_id,
                version=group.version,
                students=sorted(
                    (students[member] for member in members), key=lambda member: member.number
                ),
                teachers=sorted(
                    (teachers[member] for member in panel), key=lambda member: member.number
                ),
                chair=teachers.get(chair_id),
                slot_label=slot_label(slots[group.slot_id]),
                date=slots[group.slot_id].slot_date,
                start_time=slots[group.slot_id].start_time,
                end_time=slots[group.slot_id].end_time,
                custom_time=slots[group.slot_id].is_custom,
                room_name=rooms.get(group.room_id, ""),
            )
        )
    return PlanRead(
        id=plan.id,
        activity_id=plan.activity_id,
        version_number=plan.version_number,
        source_plan_id=plan.source_plan_id,
        status=plan.status,
        solver_parameters=plan.solver_parameters,
        quality_metrics=plan.quality_metrics,
        exception_snapshot=plan.exception_snapshot,
        validated_at=plan.validated_at,
        published_at=plan.published_at,
        version=plan.version,
        groups=group_details,
        slots=[
            ResourceOption(id=slot.id, label=slot_label(slot))
            for slot in slots.values()
            if not slot.is_custom
        ],
        rooms=[
            ResourceOption(id=identifier, label=label)
            for identifier, label in rooms.items()
            if identifier in activity_room_ids
        ],
    )


async def compare_plans(
    session: AsyncSession,
    left: SchedulePlan,
    right: SchedulePlan,
) -> PlanComparison:
    if left.activity_id != right.activity_id:
        raise APIError(
            status_code=409, code="plan_activity_mismatch", message="只能比较同一活动的方案"
        )
    left_read = await plan_read(session, left)
    right_read = await plan_read(session, right)
    left_groups = {item.code: item for item in left_read.groups}
    right_groups = {item.code: item for item in right_read.groups}
    left_students = {
        student_id: group.code for group in left_read.groups for student_id in group.student_ids
    }
    right_students = {
        student_id: group.code for group in right_read.groups for student_id in group.student_ids
    }
    people = {
        p.id: f"{p.number} {p.name}"
        for g in [*left_read.groups, *right_read.groups]
        for p in [*g.students, *g.teachers]
    }
    student_moves: list[dict[str, object]] = [
        {
            "student_id": str(student_id),
            "student_label": people.get(student_id),
            "from_group": left_students.get(student_id),
            "to_group": right_students.get(student_id),
        }
        for student_id in sorted(set(left_students) | set(right_students), key=str)
        if left_students.get(student_id) != right_students.get(student_id)
    ]
    teacher_changes: list[dict[str, object]] = []
    resource_changes: list[dict[str, object]] = []
    for code in sorted(set(left_groups) | set(right_groups)):
        left_group = left_groups.get(code)
        right_group = right_groups.get(code)
        left_teachers = set(left_group.teacher_ids) if left_group else set()
        right_teachers = set(right_group.teacher_ids) if right_group else set()
        if left_teachers != right_teachers:
            teacher_changes.append(
                {
                    "group_code": code,
                    "added_names": "、".join(
                        sorted(people[t] for t in right_teachers - left_teachers)
                    ),
                    "removed_names": "、".join(
                        sorted(people[t] for t in left_teachers - right_teachers)
                    ),
                    "added": [
                        str(item) for item in sorted(right_teachers - left_teachers, key=str)
                    ],
                    "removed": [
                        str(item) for item in sorted(left_teachers - right_teachers, key=str)
                    ],
                }
            )
        if (
            left_group is None
            or right_group is None
            or (
                left_group.slot_id != right_group.slot_id
                or left_group.room_id != right_group.room_id
            )
        ):
            resource_changes.append(
                {
                    "group_code": code,
                    "before": f"{left_group.slot_label} · {left_group.room_name}"
                    if left_group
                    else "新增",
                    "after": f"{right_group.slot_label} · {right_group.room_name}"
                    if right_group
                    else "移除",
                    "slot_changed": left_group is None
                    or right_group is None
                    or left_group.slot_id != right_group.slot_id,
                    "room_changed": left_group is None
                    or right_group is None
                    or left_group.room_id != right_group.room_id,
                }
            )
    numeric_keys = {
        key
        for key, value in {**left.quality_metrics, **right.quality_metrics}.items()
        if isinstance(value, int | float) and not isinstance(value, bool)
    }
    objective_deltas = {
        key: _numeric_value(right.quality_metrics.get(key))
        - _numeric_value(left.quality_metrics.get(key))
        for key in sorted(numeric_keys)
    }
    return PlanComparison(
        left_plan_id=left.id,
        right_plan_id=right.id,
        student_moves=student_moves,
        teacher_changes=teacher_changes,
        resource_changes=resource_changes,
        objective_deltas=objective_deltas,
        exception_use_delta=len(right.exception_snapshot) - len(left.exception_snapshot),
    )
