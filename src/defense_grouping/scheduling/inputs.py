"""Build a read-only scheduling snapshot from current rules, people and time windows."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.db.base import as_utc, utc_now
from defense_grouping.models.availability import (
    CourseOccupancy,
    LeaveRecord,
    LeaveStatus,
    Room,
    RoomAvailability,
)
from defense_grouping.models.defense import (
    ActivityRoom,
    ActivityRuleSet,
    DefenseActivity,
    DefenseGroup,
    DefenseSlot,
)
from defense_grouping.models.governance import ApprovalStatus, ConstraintException
from defense_grouping.models.master import (
    Student,
    StudentDirection,
    Teacher,
    TeacherDirection,
)
from defense_grouping.scheduling.domain import (
    ApprovedException,
    AvailabilityConflict,
    RoomSupply,
    SchedulingInput,
    SchedulingRules,
    SlotSupply,
    StudentDemand,
    TeacherSupply,
)

LOCAL_TIMEZONE = ZoneInfo("Asia/Shanghai")


def _slot_bounds(slot: DefenseSlot) -> tuple[datetime, datetime]:
    starts_at = datetime.combine(slot.slot_date, slot.start_time, LOCAL_TIMEZONE).astimezone(UTC)
    ends_at = datetime.combine(slot.slot_date, slot.end_time, LOCAL_TIMEZONE).astimezone(UTC)
    return starts_at, ends_at


def _overlaps(
    starts_at: datetime,
    ends_at: datetime,
    other_starts_at: datetime,
    other_ends_at: datetime,
) -> bool:
    return starts_at < other_ends_at and ends_at > other_starts_at


async def build_scheduling_input(
    session: AsyncSession,
    activity_id: int,
    *,
    seed: int,
    plan_id: int | None = None,
) -> SchedulingInput:
    activity = await session.get(DefenseActivity, activity_id)
    if activity is None:
        raise APIError(status_code=404, code="activity_not_found", message="答辩活动不存在")
    rules = await session.scalar(
        select(ActivityRuleSet).where(
            ActivityRuleSet.activity_id == activity.id,
            ActivityRuleSet.rule_version == activity.current_rule_version,
        )
    )
    if rules is None:
        raise APIError(
            status_code=409, code="activity_rules_missing", message="答辩活动尚未配置规则"
        )

    students = list(
        await session.scalars(
            select(Student)
            .where(
                Student.department_id == activity.department_id,
                Student.is_active.is_(True),
            )
            .order_by(Student.student_number, Student.id)
        )
    )
    teachers = list(
        await session.scalars(
            select(Teacher)
            .where(
                Teacher.department_id == activity.department_id,
                Teacher.is_active.is_(True),
            )
            .order_by(Teacher.employee_number, Teacher.id)
        )
    )
    slots = list(
        await session.scalars(
            select(DefenseSlot)
            .where(
                DefenseSlot.activity_id == activity.id,
                or_(
                    DefenseSlot.is_custom.is_(False),
                    DefenseSlot.id.in_(
                        select(DefenseGroup.slot_id).where(DefenseGroup.plan_id == plan_id)
                    ),
                ),
            )
            .order_by(DefenseSlot.slot_date, DefenseSlot.start_time, DefenseSlot.id)
        )
    )
    rooms = list(
        await session.scalars(
            select(Room)
            .join(ActivityRoom, ActivityRoom.room_id == Room.id)
            .where(ActivityRoom.activity_id == activity.id)
            .order_by(Room.campus, Room.building, Room.name, Room.id)
        )
    )

    student_directions: dict[int, set[str]] = defaultdict(set)
    if students:
        direction_rows = await session.execute(
            select(StudentDirection.student_id, StudentDirection.direction_id).where(
                StudentDirection.student_id.in_(student.id for student in students)
            )
        )
        for student_id, direction_id in direction_rows:
            student_directions[student_id].add(str(direction_id))
    teacher_directions: dict[int, set[str]] = defaultdict(set)
    if teachers:
        direction_rows = await session.execute(
            select(TeacherDirection.teacher_id, TeacherDirection.direction_id).where(
                TeacherDirection.teacher_id.in_(teacher.id for teacher in teachers)
            )
        )
        for teacher_id, direction_id in direction_rows:
            teacher_directions[teacher_id].add(str(direction_id))

    person_ids = [student.id for student in students] + [teacher.id for teacher in teachers]
    occupancies = (
        list(
            await session.scalars(
                select(CourseOccupancy).where(CourseOccupancy.person_id.in_(person_ids))
            )
        )
        if person_ids
        else []
    )
    leaves = (
        list(
            await session.scalars(
                select(LeaveRecord).where(
                    LeaveRecord.person_id.in_(person_ids),
                    LeaveRecord.status == LeaveStatus.APPROVED,
                )
            )
        )
        if person_ids
        else []
    )
    blocks_by_person: dict[int, list[tuple[str, datetime, datetime]]] = defaultdict(list)
    for occupancy in occupancies:
        blocks_by_person[occupancy.person_id].append(
            ("course_conflict", as_utc(occupancy.starts_at), as_utc(occupancy.ends_at))
        )
    for leave in leaves:
        blocks_by_person[leave.person_id].append(
            ("leave_conflict", as_utc(leave.starts_at), as_utc(leave.ends_at))
        )

    slot_bounds = {slot.id: _slot_bounds(slot) for slot in slots}
    conflicts: set[tuple[str, str, str]] = set()

    def available_slots(person_id: int) -> frozenset[str]:
        available: set[str] = set()
        for slot in slots:
            slot_starts, slot_ends = slot_bounds[slot.id]
            blocked = False
            for code, starts_at, ends_at in blocks_by_person[person_id]:
                if _overlaps(slot_starts, slot_ends, starts_at, ends_at):
                    conflicts.add((str(person_id), str(slot.id), code))
                    blocked = True
            if not blocked:
                available.add(str(slot.id))
        return frozenset(available)

    room_availabilities = (
        list(
            await session.scalars(
                select(RoomAvailability).where(
                    RoomAvailability.room_id.in_(room.id for room in rooms)
                )
            )
        )
        if rooms
        else []
    )
    availability_by_room: dict[int, list[RoomAvailability]] = defaultdict(list)
    for availability in room_availabilities:
        availability_by_room[availability.room_id].append(availability)

    def room_slots(room_id: int) -> frozenset[str]:
        configured = availability_by_room[room_id]
        if not configured:
            return frozenset(str(slot.id) for slot in slots)
        return frozenset(
            str(slot.id)
            for slot in slots
            if any(
                item.available_date == slot.slot_date
                and item.start_time <= slot.start_time
                and item.end_time >= slot.end_time
                for item in configured
            )
        )

    approved_rows = list(
        await session.scalars(
            select(ConstraintException).where(
                ConstraintException.activity_id == activity.id,
                ConstraintException.status == ApprovalStatus.APPROVED,
            )
        )
    )
    now = utc_now()
    approved_rows = [item for item in approved_rows if as_utc(item.expires_at) >= now]
    weights = rules.soft_weights
    return SchedulingInput(
        activity_id=str(activity.id),
        seed=seed,
        students=tuple(
            StudentDemand(
                id=str(student.id),
                advisor_id=str(student.advisor_id),
                direction_ids=frozenset(student_directions[student.id]),
                available_slot_ids=available_slots(student.id),
            )
            for student in students
        ),
        teachers=tuple(
            TeacherSupply(
                id=str(teacher.id),
                title_rank=teacher.title_rank,
                direction_ids=frozenset(teacher_directions[teacher.id]),
                available_slot_ids=available_slots(teacher.id),
                workload_limit=teacher.workload_limit,
            )
            for teacher in teachers
        ),
        slots=tuple(
            SlotSupply(
                id=str(slot.id),
                max_groups=slot.max_groups,
                sequence=index,
                starts_at=slot_bounds[slot.id][0],
                ends_at=slot_bounds[slot.id][1],
                is_custom=slot.is_custom,
            )
            for index, slot in enumerate(slots, start=1)
        ),
        rooms=tuple(
            RoomSupply(
                id=str(room.id),
                capacity=room.capacity,
                available_slot_ids=room_slots(room.id),
            )
            for room in rooms
        ),
        rules=SchedulingRules(
            students_per_group=rules.students_per_group,
            teachers_per_group=rules.teachers_per_group,
            chair_min_title_rank=rules.chair_min_title_rank,
            teacher_workload_limit=rules.teacher_workload_limit,
            balance_students_weight=int(weights.get("balance_students", 0)),
            balance_teacher_load_weight=int(weights.get("balance_teacher_load", 0)),
            direction_match_weight=int(weights.get("direction_match", 0)),
            compact_schedule_weight=int(weights.get("compact_schedule", 0)),
            exception_use_weight=int(weights.get("exception_use", 0)),
        ),
        exceptions=tuple(
            ApprovedException(
                id=str(item.id),
                constraint_code=item.constraint_code,
                teacher_id=str(item.teacher_id) if item.teacher_id else None,
                student_id=str(item.student_id) if item.student_id else None,
                person_id=str(item.person_id) if item.person_id else None,
                slot_id=str(item.slot_id) if item.slot_id else None,
            )
            for item in approved_rows
        ),
        availability_conflicts=tuple(
            AvailabilityConflict(person_id, slot_id, code)
            for person_id, slot_id, code in sorted(conflicts)
        ),
    )
