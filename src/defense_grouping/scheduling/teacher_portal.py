"""List published assignments and confirm attendance for the signed-in teacher."""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.auth.permissions import Principal
from defense_grouping.db.base import utc_now
from defense_grouping.models.availability import (
    Room,
)
from defense_grouping.models.defense import (
    ConfirmationStatus,
    DefenseActivity,
    DefenseGroup,
    DefenseSlot,
    PanelAssignment,
    PlanStatus,
    SchedulePlan,
    StudentAssignment,
    TeacherConfirmation,
)
from defense_grouping.models.identity import Role, RoleAssignment
from defense_grouping.models.master import (
    Student,
    Teacher,
)
from defense_grouping.scheduling.plan_queries import person_reference, room_label
from defense_grouping.scheduling.schemas import (
    ConfirmationRead,
    TeacherScheduleItem,
)


async def teacher_schedule(
    session: AsyncSession,
    principal: Principal,
) -> list[TeacherScheduleItem]:
    teacher = await session.scalar(
        select(Teacher).where(
            Teacher.user_id == principal.user_id,
            Teacher.is_active.is_(True),
            Teacher.department_id.in_(
                select(RoleAssignment.department_id).where(
                    RoleAssignment.user_id == principal.user_id, RoleAssignment.role == Role.TEACHER
                )
            ),
        )
    )
    if teacher is None:
        raise APIError(
            status_code=404,
            code="teacher_profile_not_found",
            message="此账号还未关联有效的教师档案，请联系系统管理员绑定工号。",
        )
    rows = (
        await session.execute(
            select(
                PanelAssignment,
                DefenseGroup,
                SchedulePlan,
                DefenseSlot,
                TeacherConfirmation,
                Room,
                DefenseActivity.name,
            )
            .join(DefenseGroup, DefenseGroup.id == PanelAssignment.group_id)
            .join(SchedulePlan, SchedulePlan.id == PanelAssignment.plan_id)
            .join(DefenseActivity, DefenseActivity.id == SchedulePlan.activity_id)
            .join(DefenseSlot, DefenseSlot.id == DefenseGroup.slot_id)
            .join(Room, Room.id == DefenseGroup.room_id)
            .join(
                TeacherConfirmation, TeacherConfirmation.panel_assignment_id == PanelAssignment.id
            )
            .where(
                PanelAssignment.teacher_id == teacher.id,
                SchedulePlan.status == PlanStatus.PUBLISHED,
            )
            .order_by(DefenseSlot.slot_date, DefenseSlot.start_time, DefenseGroup.code)
        )
    ).all()
    if not rows:
        return []
    # Read all members in two queries even when a teacher sits on many panels.
    ids = [group.id for _, group, *_rest in rows]
    pupils: dict[int, list[Student]] = defaultdict(list)
    colleagues: dict[int, list[Teacher]] = defaultdict(list)
    for group_id, student in await session.execute(
        select(StudentAssignment.group_id, Student)
        .join(Student, StudentAssignment.student_id == Student.id)
        .where(StudentAssignment.group_id.in_(ids))
        .order_by(Student.student_number)
    ):
        pupils[group_id].append(student)
    for group_id, fellow in await session.execute(
        select(PanelAssignment.group_id, Teacher)
        .join(Teacher, PanelAssignment.teacher_id == Teacher.id)
        .where(PanelAssignment.group_id.in_(ids), Teacher.id != teacher.id)
        .order_by(Teacher.employee_number)
    ):
        colleagues[group_id].append(fellow)
    result: list[TeacherScheduleItem] = []
    for panel, group, plan, slot, confirmation, room, activity_name in rows:
        students = pupils[group.id]
        fellows = colleagues[group.id]
        result.append(
            TeacherScheduleItem(
                activity_id=plan.activity_id,
                activity_name=activity_name,
                version_number=plan.version_number,
                plan_id=plan.id,
                group_id=group.id,
                group_code=group.code,
                panel_assignment_id=panel.id,
                student_ids=[student.id for student in students],
                fellow_teacher_ids=[fellow.id for fellow in fellows],
                date=slot.slot_date,
                start_time=slot.start_time,
                end_time=slot.end_time,
                room_id=group.room_id,
                exception_marker=bool(plan.exception_snapshot),
                confirmation_status=confirmation.status,
                students=[person_reference(student) for student in students],
                fellow_teachers=[person_reference(fellow) for fellow in fellows],
                room_name=room_label(room),
            )
        )
    return result


async def confirm_teacher_assignment(
    session: AsyncSession,
    principal: Principal,
    panel_assignment_id: int,
) -> ConfirmationRead:
    row = await session.execute(
        select(TeacherConfirmation, PanelAssignment, Teacher, SchedulePlan)
        .join(
            PanelAssignment,
            PanelAssignment.id == TeacherConfirmation.panel_assignment_id,
        )
        .join(Teacher, Teacher.id == PanelAssignment.teacher_id)
        .join(SchedulePlan, SchedulePlan.id == PanelAssignment.plan_id)
        .where(
            TeacherConfirmation.panel_assignment_id == panel_assignment_id,
            Teacher.user_id == principal.user_id,
            Teacher.is_active.is_(True),
            Teacher.department_id.in_(
                select(RoleAssignment.department_id).where(
                    RoleAssignment.user_id == principal.user_id, RoleAssignment.role == Role.TEACHER
                )
            ),
            SchedulePlan.status == PlanStatus.PUBLISHED,
        )
    )
    found = row.one_or_none()
    if found is None:
        raise APIError(status_code=404, code="assignment_not_found", message="教师答辩安排不存在")
    confirmation, _panel, _teacher, _plan = found
    if confirmation.status != ConfirmationStatus.CONFIRMED:
        confirmation.status = ConfirmationStatus.CONFIRMED
        confirmation.confirmed_at = utc_now()
        confirmation.version += 1
        await session.commit()
    return ConfirmationRead(
        panel_assignment_id=confirmation.panel_assignment_id,
        status=confirmation.status,
        confirmed_at=confirmation.confirmed_at,
        version=confirmation.version,
    )
