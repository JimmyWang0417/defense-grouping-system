"""Apply one atomic change to a group. On failure, retain the previous schedule."""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.auth.permissions import Principal
from defense_grouping.db.types import PersonType
from defense_grouping.governance.audit import write_audit
from defense_grouping.master_data.service import (
    check_version,
    find_person_in_department,
)
from defense_grouping.models.availability import (
    Room,
)
from defense_grouping.models.defense import (
    ActivityRoom,
    DefenseActivity,
    DefenseGroup,
    DefenseSlot,
    PanelAssignment,
    PlanStatus,
    SchedulePlan,
    StudentAssignment,
)
from defense_grouping.scheduling.drafts import _copy_plan
from defense_grouping.scheduling.plan_checks import check_persisted_plan
from defense_grouping.scheduling.plan_queries import room_label
from defense_grouping.scheduling.reschedule import (
    lock_activity,
    slot_label,
)
from defense_grouping.scheduling.schemas import (
    GroupAdjustment,
    ManualTime,
)


async def _manual_slot(
    session: AsyncSession, activity_id: int, interval: ManualTime
) -> DefenseSlot:
    """Reuse equal intervals without mutating any existing activity or publication."""
    slot = await session.scalar(
        select(DefenseSlot).where(
            DefenseSlot.activity_id == activity_id,
            DefenseSlot.slot_date == interval.date,
            DefenseSlot.start_time == interval.start_time,
            DefenseSlot.end_time == interval.end_time,
        )
    )
    if slot is None:
        capacity = await session.scalar(
            select(func.count())
            .select_from(ActivityRoom)
            .where(ActivityRoom.activity_id == activity_id)
        )
        slot = DefenseSlot(
            activity_id=activity_id,
            slot_date=interval.date,
            start_time=interval.start_time,
            end_time=interval.end_time,
            is_custom=True,
            max_groups=max(1, capacity or 0),
        )
        session.add(slot)
        await session.flush()
    return slot


async def exchange_students(
    session: AsyncSession,
    plan: SchedulePlan,
    group: DefenseGroup,
    outgoing: int,
    incoming: int,
) -> None:
    """Move both assignments in one transaction and validate both groups together."""
    assignments = {
        item.student_id: item
        for item in await session.scalars(
            select(StudentAssignment).where(
                StudentAssignment.plan_id == plan.id,
                StudentAssignment.student_id.in_((outgoing, incoming)),
            )
        )
    }
    first, second = assignments.get(outgoing), assignments.get(incoming)
    if first is None or second is None or first.group_id != group.id or second.group_id == group.id:
        raise APIError(
            status_code=422,
            code="invalid_student_exchange",
            message="请选择本组一名学生和同一方案中另一组的一名学生。",
        )
    other = await session.get(DefenseGroup, second.group_id)
    if other is None or other.plan_id != plan.id:
        raise APIError(
            status_code=409, code="exchange_group_missing", message="对方组已变更，请刷新方案。"
        )
    first.group_id, second.group_id = second.group_id, first.group_id
    other.version += 1


async def adjust_group(
    session: AsyncSession,
    plan: SchedulePlan,
    group_id: int,
    payload: GroupAdjustment,
    principal: Principal,
    request_id: str,
) -> SchedulePlan:
    await lock_activity(session, plan.activity_id)
    await session.refresh(plan)
    if plan.status == PlanStatus.PUBLISHED and not payload.create_draft:
        raise APIError(
            status_code=409,
            code="published_plan_immutable",
            message="已发布方案不可原地修改，请先复制为新草稿",
        )
    if plan.status not in {PlanStatus.DRAFT, PlanStatus.READY, PlanStatus.PUBLISHED}:
        raise APIError(
            status_code=409, code="plan_not_editable", message="此版本不可调整，请切换到最新方案"
        )
    check_version(plan.version, payload.version)
    group = await session.get(DefenseGroup, group_id)
    if group is None or group.plan_id != plan.id:
        raise APIError(status_code=404, code="group_not_found", message="答辩组不存在")
    activity = await session.get(DefenseActivity, plan.activity_id)
    assert activity is not None

    original_version = plan.version_number
    original_slot = await session.get(DefenseSlot, group.slot_id)
    assert original_slot is not None
    original_room = await session.get(Room, group.room_id)
    assert original_room is not None
    if plan.status == PlanStatus.PUBLISHED:
        # Copy and validate within the same transaction. Cancelling the UI or
        # a failed constraint check must never leave a stray draft.
        original_code = group.code
        plan = await _copy_plan(session, plan, principal)
        group = await session.scalar(
            select(DefenseGroup).where(
                DefenseGroup.plan_id == plan.id, DefenseGroup.code == original_code
            )
        )
        assert group is not None

    async def person_id(kind: PersonType, identifier: int | str) -> int:
        person = await find_person_in_department(
            session, activity.department_id, kind, identifier, number_only=payload.number_only
        )
        return person.id

    chair_id = (
        await person_id(PersonType.TEACHER, payload.chair_id)
        if payload.chair_id is not None
        else None
    )
    new_slot = original_slot
    if payload.custom_time:
        new_slot = await _manual_slot(session, plan.activity_id, payload.custom_time)
    new_slot_id = payload.slot_id or new_slot.id
    new_room_id = payload.room_id or group.room_id
    if new_slot_id != group.slot_id:
        slot = await session.get(DefenseSlot, new_slot_id)
        if (
            slot is None
            or slot.activity_id != plan.activity_id
            or (slot.is_custom and payload.custom_time is None)
        ):
            raise APIError(
                status_code=422,
                code="invalid_group_slot",
                message="请选择本活动的答辩时段",
                fields={"slot_id": "请选择本活动的答辩时段"},
            )
        new_slot = slot
    if (
        new_room_id != group.room_id
        and await session.get(ActivityRoom, (plan.activity_id, new_room_id)) is None
    ):
        raise APIError(
            status_code=422,
            code="invalid_group_room",
            message="请选择本活动的答辩教室",
            fields={"room_id": "请选择本活动的答辩教室"},
        )
    if (new_slot_id, new_room_id) == (group.slot_id, group.room_id) and all(
        field is None
        for field in (payload.student_ids, payload.teacher_ids, payload.chair_id, payload.exchange)
    ):
        raise APIError(
            status_code=422, code="no_group_change", message="时间和教室没有变化，请修改后再保存"
        )
    if (new_slot_id, new_room_id) != (group.slot_id, group.room_id):
        occupied = await session.scalar(
            select(DefenseGroup.id).where(
                DefenseGroup.plan_id == plan.id,
                DefenseGroup.id != group.id,
                DefenseGroup.slot_id == new_slot_id,
                DefenseGroup.room_id == new_room_id,
            )
        )
        if occupied is not None:
            raise APIError(
                status_code=409,
                code="group_room_occupied",
                message="该时段的教室已被其他答辩组占用，请另选教室或时段",
            )
        group.slot_id = new_slot_id
        group.room_id = new_room_id
    if payload.exchange:
        await exchange_students(
            session, plan, group, payload.exchange.outgoing, payload.exchange.incoming
        )
    if payload.student_ids is not None:
        students = {await person_id(PersonType.STUDENT, value) for value in payload.student_ids}
        already_assigned = await session.scalar(
            select(StudentAssignment.id)
            .where(
                StudentAssignment.plan_id == plan.id,
                StudentAssignment.group_id != group.id,
                StudentAssignment.student_id.in_(students),
            )
            .limit(1)
        )
        if already_assigned:
            raise APIError(
                status_code=409,
                code="student_already_assigned",
                message="有学生已安排在其他组，请核对学号",
            )
        await session.execute(
            delete(StudentAssignment).where(StudentAssignment.group_id == group.id)
        )
        session.add_all(
            [
                StudentAssignment(plan_id=plan.id, group_id=group.id, student_id=student_id)
                for student_id in students
            ]
        )
    if payload.teacher_ids is not None:
        teachers = {await person_id(PersonType.TEACHER, value) for value in payload.teacher_ids}
        await session.execute(delete(PanelAssignment).where(PanelAssignment.group_id == group.id))
        if chair_id is None:
            raise APIError(
                status_code=422,
                code="chair_required",
                message="修改答辩组教师时必须指定组长",
            )
        session.add_all(
            [
                PanelAssignment(
                    plan_id=plan.id,
                    group_id=group.id,
                    teacher_id=teacher_id,
                    is_chair=teacher_id == chair_id,
                )
                for teacher_id in teachers
            ]
        )
    elif chair_id is not None:
        assignments = list(
            await session.scalars(
                select(PanelAssignment).where(PanelAssignment.group_id == group.id)
            )
        )
        for assignment in assignments:
            assignment.is_chair = assignment.teacher_id == chair_id
    group.version += 1
    await session.flush()
    snapshot = await check_persisted_plan(session, plan, editing=True)
    plan.version += 1
    plan.validated_at = None
    plan.status = PlanStatus.DRAFT
    plan.quality_metrics = {"manually_adjusted": True}
    plan.exception_snapshot = snapshot
    new_room = await session.get(Room, group.room_id)
    assert new_room is not None
    await write_audit(
        session,
        actor_id=principal.user_id,
        action="plan.adjust_group",
        object_type="defense_group",
        object_id=group.id,
        request_id=request_id,
        before_summary={
            "version": original_version,
            "group": group.code,
            "time": slot_label(original_slot),
            "room": room_label(original_room),
        },
        after_summary={
            "version": plan.version_number,
            "group": group.code,
            "time": slot_label(new_slot),
            "room": room_label(new_room),
            "note": payload.note,
            **({"exchange": payload.exchange.model_dump(mode="json")} if payload.exchange else {}),
        },
    )
    await session.commit()
    return plan
