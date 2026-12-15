from __future__ import annotations

from sqlalchemy import Select, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from defense_grouping.api.errors import APIError
from defense_grouping.auth.permissions import Principal
from defense_grouping.db.base import utc_now
from defense_grouping.governance.audit import write_audit
from defense_grouping.models.defense import (
    DefenseActivity,
    DefenseGroup,
    DefenseSlot,
    PanelAssignment,
    PlanStatus,
    RescheduleRequest,
    RescheduleStatus,
    SchedulePlan,
)
from defense_grouping.models.identity import Role, RoleAssignment
from defense_grouping.models.master import Teacher
from defense_grouping.scheduling.schemas import (
    PersonReference,
    RescheduleCreate,
    RescheduleRead,
    RescheduleReview,
    ResourceOption,
)

OPEN_STATUSES = (RescheduleStatus.PENDING, RescheduleStatus.APPROVED)


def slot_label(slot: DefenseSlot) -> str:
    return f"{slot.slot_date} {slot.start_time:%H:%M}–{slot.end_time:%H:%M}"


async def lock_activity(session: AsyncSession, activity_id: int) -> None:
    # The write locks this activity on PostgreSQL and serializes writers on SQLite.
    await session.execute(
        update(DefenseActivity)
        .where(DefenseActivity.id == activity_id)
        .values(version=DefenseActivity.version, updated_at=DefenseActivity.updated_at)
        .execution_options(synchronize_session=False)
    )


def _academic_departments(principal: Principal) -> Select[tuple[int | None]]:
    return select(RoleAssignment.department_id).where(
        RoleAssignment.user_id == principal.user_id,
        RoleAssignment.role == Role.ACADEMIC_ADMIN,
    )


async def _teacher_assignment(
    session: AsyncSession, principal: Principal, assignment_id: int
) -> tuple[PanelAssignment, DefenseGroup, SchedulePlan]:
    row = (
        await session.execute(
            select(PanelAssignment, DefenseGroup, SchedulePlan)
            .join(DefenseGroup, DefenseGroup.id == PanelAssignment.group_id)
            .join(SchedulePlan, SchedulePlan.id == PanelAssignment.plan_id)
            .join(DefenseActivity, DefenseActivity.id == SchedulePlan.activity_id)
            .join(Teacher, Teacher.id == PanelAssignment.teacher_id)
            .join(
                RoleAssignment,
                (RoleAssignment.department_id == DefenseActivity.department_id)
                & (RoleAssignment.user_id == Teacher.user_id)
                & (RoleAssignment.role == Role.TEACHER),
            )
            .where(
                PanelAssignment.id == assignment_id,
                Teacher.user_id == principal.user_id,
                Teacher.is_active.is_(True),
                SchedulePlan.status == PlanStatus.PUBLISHED,
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise APIError(status_code=404, code="assignment_not_found", message="教师答辩安排不存在")
    assignment, group, plan = row
    return assignment, group, plan


async def reschedule_options(
    session: AsyncSession, principal: Principal, assignment_id: int
) -> list[ResourceOption]:
    _assignment, group, plan = await _teacher_assignment(session, principal, assignment_id)
    slots = await session.scalars(
        select(DefenseSlot)
        .where(
            DefenseSlot.activity_id == plan.activity_id,
            DefenseSlot.id != group.slot_id,
            DefenseSlot.is_custom.is_(False),
        )
        .order_by(DefenseSlot.slot_date, DefenseSlot.start_time)
    )
    return [ResourceOption(id=slot.id, label=slot_label(slot)) for slot in slots]


async def list_reschedule_requests(
    session: AsyncSession,
    principal: Principal,
    *,
    own: bool,
    request_id: int | None = None,
) -> list[RescheduleRead]:
    draft = aliased(SchedulePlan)
    draft_group = aliased(DefenseGroup)
    final_slot = aliased(DefenseSlot)
    query = (
        select(
            RescheduleRequest,
            SchedulePlan,
            DefenseActivity,
            DefenseGroup,
            Teacher,
            draft,
            draft_group,
            final_slot,
        )
        .select_from(RescheduleRequest)
        .join(PanelAssignment, PanelAssignment.id == RescheduleRequest.panel_assignment_id)
        .join(SchedulePlan, SchedulePlan.id == PanelAssignment.plan_id)
        .join(DefenseActivity, DefenseActivity.id == SchedulePlan.activity_id)
        .join(DefenseGroup, DefenseGroup.id == PanelAssignment.group_id)
        .join(Teacher, Teacher.id == PanelAssignment.teacher_id)
        .outerjoin(draft, draft.id == RescheduleRequest.draft_plan_id)
        .outerjoin(
            draft_group, (draft_group.plan_id == draft.id) & (draft_group.code == DefenseGroup.code)
        )
        .outerjoin(final_slot, final_slot.id == draft_group.slot_id)
        .order_by(RescheduleRequest.created_at.desc(), RescheduleRequest.id)
    )
    if own:
        query = query.where(RescheduleRequest.requester_id == principal.user_id)
    else:
        query = query.where(DefenseActivity.department_id.in_(_academic_departments(principal)))
    if request_id is not None:
        query = query.where(RescheduleRequest.id == request_id)
    rows = (await session.execute(query)).all()
    return [
        RescheduleRead(
            id=item.id,
            activity_id=activity.id,
            activity_name=activity.name,
            source_plan_version=source.version_number,
            group_code=group.code,
            requester=PersonReference(
                id=teacher.id, name=teacher.name, number=teacher.employee_number
            ),
            requester_id=item.requester_id,
            original_slot_label=item.original_slot_label,
            requested_slot_id=item.requested_slot_id,
            requested_slot_label=item.requested_slot_label,
            reason=item.reason,
            status=item.status,
            created_at=item.created_at,
            reviewed_at=item.reviewed_at,
            review_note=item.review_note,
            draft_plan_id=linked_plan.id if linked_plan else None,
            draft_plan_version=linked_plan.version_number if linked_plan else None,
            draft_group_id=linked_group.id if linked_group else None,
            applied_slot_label=(
                slot_label(slot) if slot and item.status == RescheduleStatus.APPLIED else None
            ),
        )
        for item, source, activity, group, teacher, linked_plan, linked_group, slot in rows
    ]


async def create_reschedule_request(
    session: AsyncSession,
    principal: Principal,
    assignment_id: int,
    payload: RescheduleCreate,
    request_id: str,
) -> RescheduleRead:
    _assignment, _group, plan = await _teacher_assignment(session, principal, assignment_id)
    await lock_activity(session, plan.activity_id)
    assignment, group, plan = await _teacher_assignment(session, principal, assignment_id)
    slot = await session.get(DefenseSlot, payload.requested_slot_id)
    if (
        slot is None
        or slot.is_custom
        or slot.activity_id != plan.activity_id
        or slot.id == group.slot_id
    ):
        raise APIError(
            status_code=422,
            code="invalid_requested_slot",
            message="请选择同一活动中的其他时段",
        )
    existing = await session.scalar(
        select(RescheduleRequest.id)
        .join(PanelAssignment, PanelAssignment.id == RescheduleRequest.panel_assignment_id)
        .where(PanelAssignment.group_id == group.id, RescheduleRequest.status.in_(OPEN_STATUSES))
        .limit(1)
    )
    if existing is not None:
        raise APIError(
            status_code=409, code="reschedule_already_open", message="该组已有正在处理的调时申请"
        )
    original = await session.get(DefenseSlot, group.slot_id)
    assert original is not None
    item = RescheduleRequest(
        panel_assignment_id=assignment.id,
        requester_id=principal.user_id,
        original_slot_label=slot_label(original),
        requested_slot_id=slot.id,
        requested_slot_label=slot_label(slot),
        reason=payload.reason,
    )
    session.add(item)
    await session.flush()
    await audit_reschedule(session, principal, item, "request", request_id)
    await session.commit()
    return (await list_reschedule_requests(session, principal, own=True, request_id=item.id))[0]


async def locked_reschedule_request(
    session: AsyncSession, principal: Principal, item_id: int
) -> tuple[RescheduleRequest, SchedulePlan]:
    query = (
        select(RescheduleRequest, SchedulePlan)
        .select_from(RescheduleRequest)
        .join(PanelAssignment, PanelAssignment.id == RescheduleRequest.panel_assignment_id)
        .join(SchedulePlan, SchedulePlan.id == PanelAssignment.plan_id)
        .join(DefenseActivity, DefenseActivity.id == SchedulePlan.activity_id)
        .where(
            RescheduleRequest.id == item_id,
            DefenseActivity.department_id.in_(_academic_departments(principal)),
        )
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(query)).one_or_none()
    if row is None:
        raise APIError(status_code=404, code="reschedule_not_found", message="调时申请不存在")
    _item, plan = row
    await lock_activity(session, plan.activity_id)
    row = (await session.execute(query)).one_or_none()
    if row is None:
        raise APIError(status_code=404, code="reschedule_not_found", message="调时申请不存在")
    item, plan = row
    if item.requester_id == principal.user_id:
        raise APIError(status_code=403, code="reschedule_self_review", message="请由其他教务审批")
    if plan.status != PlanStatus.PUBLISHED:
        raise APIError(status_code=409, code="reschedule_stale", message="原方案已失效，请刷新列表")
    return item, plan


async def review_reschedule_request(
    session: AsyncSession,
    principal: Principal,
    item_id: int,
    payload: RescheduleReview,
    request_id: str,
) -> RescheduleRead:
    item, _source = await locked_reschedule_request(session, principal, item_id)
    if item.status != RescheduleStatus.PENDING:
        raise APIError(status_code=409, code="reschedule_already_reviewed", message="申请已处理")
    if payload.decision == "rejected" and not payload.note:
        raise APIError(
            status_code=422,
            code="review_note_required",
            message="请填写驳回原因",
            fields={"note": "请填写驳回原因"},
        )
    item.status = RescheduleStatus(payload.decision)
    item.reviewer_id = principal.user_id
    item.reviewed_at = utc_now()
    item.review_note = payload.note or None
    await audit_reschedule(
        session, principal, item, "review", request_id, previous=RescheduleStatus.PENDING
    )
    await session.commit()
    return (await list_reschedule_requests(session, principal, own=False, request_id=item.id))[0]


async def audit_reschedule(
    session: AsyncSession,
    principal: Principal,
    item: RescheduleRequest,
    action: str,
    request_id: str,
    *,
    previous: RescheduleStatus | None = None,
) -> None:
    await write_audit(
        session,
        actor_id=principal.user_id,
        action=f"reschedule.{action}",
        object_type="reschedule_request",
        object_id=item.id,
        request_id=request_id,
        before_summary={"status": previous.value} if previous else None,
        after_summary={"status": item.status.value, "draft_plan_id": str(item.draft_plan_id or "")},
    )


async def supersede_open_requests(session: AsyncSession, source_plan_id: int) -> None:
    assignments = select(PanelAssignment.id).where(PanelAssignment.plan_id == source_plan_id)
    await session.execute(
        update(RescheduleRequest)
        .where(
            RescheduleRequest.panel_assignment_id.in_(assignments),
            RescheduleRequest.status.in_(OPEN_STATUSES),
        )
        .values(status=RescheduleStatus.SUPERSEDED)
    )


async def _latest_published_plan(session: AsyncSession, activity_id: int) -> SchedulePlan | None:
    return (
        await session.scalars(
            select(SchedulePlan)
            .where(SchedulePlan.activity_id == activity_id, SchedulePlan.published_at.is_not(None))
            .order_by(
                (SchedulePlan.status == PlanStatus.PUBLISHED).desc(),
                SchedulePlan.published_at.desc(),
                SchedulePlan.version_number.desc(),
            )
            .limit(1)
        )
    ).first()


async def reschedule_publication(
    session: AsyncSession, plan: SchedulePlan
) -> tuple[SchedulePlan | None, list[RescheduleRequest]]:
    baseline = await _latest_published_plan(session, plan.activity_id)
    linked = (
        await session.execute(
            select(RescheduleRequest, PanelAssignment.plan_id, DefenseGroup.code)
            .join(PanelAssignment, PanelAssignment.id == RescheduleRequest.panel_assignment_id)
            .join(DefenseGroup, DefenseGroup.id == PanelAssignment.group_id)
            .where(RescheduleRequest.draft_plan_id == plan.id)
        )
    ).all()
    if linked and (
        baseline is None
        or baseline.status != PlanStatus.PUBLISHED
        or any(
            source_id != baseline.id or item.status != RescheduleStatus.APPROVED
            for item, source_id, _code in linked
        )
    ):
        raise APIError(
            status_code=409, code="reschedule_stale", message="调时草稿所依据的原方案已失效"
        )
    # Only teacher-initiated requests must be linked and approved. A registrar
    # may adjust a draft independently, without creating a fictitious request.
    expected = plan.solver_parameters.get("based_on_publication")
    if expected is not None and (
        baseline is None or baseline.status != PlanStatus.PUBLISHED or expected != baseline.id
    ):
        raise APIError(
            status_code=409,
            code="plan_source_changed",
            message="所依据的正式版已撤回或有更新。请在当前正式版上重新调整，以免覆盖他人的修改。",
        )
    if baseline is None or not linked:
        return baseline, []
    old_groups = aliased(DefenseGroup)
    new_groups = aliased(DefenseGroup)
    changed = set(
        await session.scalars(
            select(old_groups.code)
            .join(new_groups, new_groups.code == old_groups.code)
            .where(
                old_groups.plan_id == baseline.id,
                new_groups.plan_id == plan.id,
                old_groups.slot_id != new_groups.slot_id,
            )
        )
    )
    approvals = {code: item for item, _source, code in linked}
    if approvals.keys() - changed:
        raise APIError(
            status_code=409,
            code="reschedule_no_time_change",
            message="请先保存申请中答辩组的新时段，再发布",
        )
    return baseline, list(approvals.values())
