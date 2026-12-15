"""Copy a complete assignment set and link approved requests to an editable draft."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.auth.permissions import Principal
from defense_grouping.models.defense import (
    DefenseGroup,
    PanelAssignment,
    PlanStatus,
    RescheduleRequest,
    RescheduleStatus,
    SchedulePlan,
    StudentAssignment,
)
from defense_grouping.scheduling.reschedule import (
    audit_reschedule,
    list_reschedule_requests,
    lock_activity,
    locked_reschedule_request,
)
from defense_grouping.scheduling.schemas import (
    RescheduleRead,
)


async def copy_plan(
    session: AsyncSession,
    source: SchedulePlan,
    principal: Principal,
) -> SchedulePlan:
    await lock_activity(session, source.activity_id)
    await session.refresh(source)
    copied = await _copy_plan(session, source, principal)
    await session.commit()
    return copied


async def _next_plan_version(session: AsyncSession, activity_id: int) -> int:
    latest = await session.scalar(
        select(func.max(SchedulePlan.version_number)).where(SchedulePlan.activity_id == activity_id)
    )
    return (latest or 0) + 1


@dataclass
class DraftGroup:
    """All assignments for one group, before allocating its new database ID."""

    code: str
    slot_id: int
    room_id: int
    students: list[int] = field(default_factory=list)
    panel: list[tuple[int, bool]] = field(default_factory=list)


async def _source_groups(session: AsyncSession, source: SchedulePlan) -> list[DraftGroup]:
    groups = {
        row.id: DraftGroup(row.code, row.slot_id, row.room_id)
        for row in await session.scalars(
            select(DefenseGroup)
            .where(DefenseGroup.plan_id == source.id)
            .order_by(DefenseGroup.code, DefenseGroup.id)
        )
    }
    for student in await session.scalars(
        select(StudentAssignment).where(StudentAssignment.plan_id == source.id)
    ):
        groups[student.group_id].students.append(student.student_id)
    for teacher in await session.scalars(
        select(PanelAssignment).where(PanelAssignment.plan_id == source.id)
    ):
        groups[teacher.group_id].panel.append((teacher.teacher_id, teacher.is_chair))
    return list(groups.values())


async def _copy_plan(
    session: AsyncSession,
    source: SchedulePlan,
    principal: Principal,
    *,
    groups: list[DraftGroup] | None = None,
) -> SchedulePlan:
    # A batch may swap two occupied rooms. Insert the final assignments together
    # so no intermediate group collides with an old room or teacher assignment.
    if groups is None:
        groups = await _source_groups(session, source)
    parameters = dict(source.solver_parameters)
    # Keep the exact publication being edited, even when a draft is copied again.
    if source.status == PlanStatus.PUBLISHED:
        parameters["based_on_publication"] = source.id
    elif source.status == PlanStatus.ARCHIVED:
        parameters.pop("based_on_publication", None)
    copied = SchedulePlan(
        activity_id=source.activity_id,
        version_number=await _next_plan_version(session, source.activity_id),
        source_plan_id=source.id,
        created_by_id=principal.user_id,
        status=PlanStatus.DRAFT,
        solver_parameters=parameters,
        quality_metrics=dict(source.quality_metrics),
        exception_snapshot=list(source.exception_snapshot),
    )
    session.add(copied)
    await session.flush()
    for source_group in groups:
        group = DefenseGroup(
            plan_id=copied.id,
            code=source_group.code,
            slot_id=source_group.slot_id,
            room_id=source_group.room_id,
        )
        session.add(group)
        await session.flush()
        session.add_all(
            [
                StudentAssignment(
                    plan_id=copied.id,
                    group_id=group.id,
                    student_id=student_id,
                )
                for student_id in source_group.students
            ]
        )
        session.add_all(
            [
                PanelAssignment(
                    plan_id=copied.id,
                    group_id=group.id,
                    teacher_id=teacher_id,
                    is_chair=is_chair,
                )
                for teacher_id, is_chair in source_group.panel
            ]
        )
    return copied


async def start_reschedule(
    session: AsyncSession, principal: Principal, item_id: int, request_id: str
) -> RescheduleRead:
    item, source = await locked_reschedule_request(session, principal, item_id)
    if item.status != RescheduleStatus.APPROVED:
        raise APIError(
            status_code=409, code="reschedule_not_approved", message="教务批准后才能生成调时草稿"
        )
    if item.draft_plan_id is None:
        draft = await session.scalar(
            select(SchedulePlan)
            .join(RescheduleRequest, RescheduleRequest.draft_plan_id == SchedulePlan.id)
            .join(PanelAssignment, PanelAssignment.id == RescheduleRequest.panel_assignment_id)
            .where(
                PanelAssignment.plan_id == source.id,
                RescheduleRequest.status == RescheduleStatus.APPROVED,
                SchedulePlan.status.in_((PlanStatus.DRAFT, PlanStatus.READY)),
            )
            .limit(1)
        )
        if draft is None:
            draft = await _copy_plan(session, source, principal)
        elif draft.status == PlanStatus.READY:
            draft.status = PlanStatus.DRAFT
            draft.validated_at = None
            draft.version += 1
        item.draft_plan_id = draft.id
        await audit_reschedule(
            session, principal, item, "draft", request_id, previous=RescheduleStatus.APPROVED
        )
    await session.commit()
    return (await list_reschedule_requests(session, principal, own=False, request_id=item.id))[0]
