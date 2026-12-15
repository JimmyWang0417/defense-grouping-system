"""Transitions between draft, ready, published and archived plans."""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.auth.permissions import Principal
from defense_grouping.db.base import utc_now
from defense_grouping.governance.audit import write_audit
from defense_grouping.models.defense import (
    PanelAssignment,
    PlanStatus,
    RescheduleStatus,
    SchedulePlan,
    TeacherConfirmation,
)
from defense_grouping.scheduling.plan_checks import check_persisted_plan
from defense_grouping.scheduling.reschedule import (
    audit_reschedule,
    lock_activity,
    reschedule_publication,
    supersede_open_requests,
)


async def validate_plan(session: AsyncSession, plan: SchedulePlan) -> SchedulePlan:
    await lock_activity(session, plan.activity_id)
    await session.refresh(plan)
    if plan.status not in {PlanStatus.DRAFT, PlanStatus.READY}:
        raise APIError(
            status_code=409, code="invalid_plan_transition", message="当前方案状态不可复检"
        )
    plan.status = PlanStatus.VALIDATING
    await session.flush()
    snapshot = await check_persisted_plan(session, plan)
    await reschedule_publication(session, plan)
    plan.status = PlanStatus.READY
    plan.validated_at = utc_now()
    plan.exception_snapshot = snapshot
    plan.version += 1
    await session.commit()
    return plan


async def publish_plan(
    session: AsyncSession,
    plan: SchedulePlan,
    principal: Principal,
    request_id: str,
) -> SchedulePlan:
    await lock_activity(session, plan.activity_id)
    await session.refresh(plan)
    if plan.status != PlanStatus.READY:
        raise APIError(
            status_code=409, code="invalid_plan_transition", message="只有已复检方案可发布"
        )
    baseline, applied_requests = await reschedule_publication(session, plan)
    snapshot = await check_persisted_plan(session, plan)
    await session.execute(
        update(SchedulePlan)
        .where(
            SchedulePlan.activity_id == plan.activity_id,
            SchedulePlan.id != plan.id,
            SchedulePlan.status == PlanStatus.PUBLISHED,
        )
        .values(status=PlanStatus.ARCHIVED, version=SchedulePlan.version + 1)
    )
    plan.status = PlanStatus.PUBLISHED
    plan.published_at = utc_now()
    plan.validated_at = utc_now()
    plan.exception_snapshot = snapshot
    plan.version += 1
    panels = list(
        await session.scalars(select(PanelAssignment).where(PanelAssignment.plan_id == plan.id))
    )
    existing_confirmation_ids = (
        set(
            await session.scalars(
                select(TeacherConfirmation.panel_assignment_id).where(
                    TeacherConfirmation.panel_assignment_id.in_(item.id for item in panels)
                )
            )
        )
        if panels
        else set()
    )
    session.add_all(
        [
            TeacherConfirmation(panel_assignment_id=item.id)
            for item in panels
            if item.id not in existing_confirmation_ids
        ]
    )
    for item in applied_requests:
        item.status = RescheduleStatus.APPLIED
        await audit_reschedule(
            session, principal, item, "apply", request_id, previous=RescheduleStatus.APPROVED
        )
    if baseline is not None:
        await supersede_open_requests(session, baseline.id)
    await write_audit(
        session,
        actor_id=principal.user_id,
        action="plan.publish",
        object_type="schedule_plan",
        object_id=plan.id,
        request_id=request_id,
        before_summary={"status": PlanStatus.READY.value},
        after_summary={"status": PlanStatus.PUBLISHED.value},
    )
    await session.commit()
    return plan


async def archive_plan(
    session: AsyncSession,
    plan: SchedulePlan,
    principal: Principal,
    request_id: str,
) -> SchedulePlan:
    await lock_activity(session, plan.activity_id)
    await session.refresh(plan)
    if plan.status != PlanStatus.PUBLISHED:
        raise APIError(
            status_code=409, code="invalid_plan_transition", message="只有已发布方案可撤回"
        )
    plan.status = PlanStatus.ARCHIVED
    plan.version += 1
    await supersede_open_requests(session, plan.id)
    await write_audit(
        session,
        actor_id=principal.user_id,
        action="plan.withdraw",
        object_type="schedule_plan",
        object_id=plan.id,
        request_id=request_id,
        before_summary={"status": PlanStatus.PUBLISHED.value},
        after_summary={"status": PlanStatus.ARCHIVED.value},
    )
    await session.commit()
    return plan
