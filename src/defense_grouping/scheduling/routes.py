from typing import Annotated, cast

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.dependencies import get_db_session
from defense_grouping.auth.permissions import Principal, require_roles
from defense_grouping.models.defense import SchedulePlan
from defense_grouping.models.identity import Role
from defense_grouping.scheduling.executor import TaskExecutor
from defense_grouping.scheduling.reschedule import (
    create_reschedule_request,
    list_reschedule_requests,
    reschedule_options,
    review_reschedule_request,
)
from defense_grouping.scheduling.schemas import (
    ConfirmationRead,
    GroupAdjustment,
    PlanComparison,
    PlanRead,
    PlanSummary,
    RescheduleCreate,
    RescheduleRead,
    RescheduleReview,
    ResourceOption,
    ScheduleJobCreate,
    ScheduleJobRead,
    TeacherScheduleItem,
)
from defense_grouping.scheduling.service import (
    adjust_group,
    archive_plan,
    cancel_schedule_job,
    compare_plans,
    confirm_teacher_assignment,
    copy_plan,
    create_schedule_job,
    get_activity_scoped,
    get_job_scoped,
    get_plan_scoped,
    job_read,
    plan_read,
    publish_plan,
    start_reschedule,
    teacher_schedule,
    validate_plan,
)

router = APIRouter(prefix="/api/v1")

ScopedAdmin = Annotated[
    Principal,
    Depends(require_roles(Role.SYSTEM_ADMIN, Role.ACADEMIC_ADMIN)),
]
TeacherPrincipal = Annotated[Principal, Depends(require_roles(Role.TEACHER))]
AcademicPrincipal = Annotated[Principal, Depends(require_roles(Role.ACADEMIC_ADMIN))]
Session = Annotated[AsyncSession, Depends(get_db_session)]
IdempotencyKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=200),
]


@router.post(
    "/activities/{activity_id}/schedule-jobs",
    response_model=ScheduleJobRead,
    status_code=202,
)
async def create_job(
    activity_id: int,
    payload: ScheduleJobCreate,
    request: Request,
    idempotency_key: IdempotencyKey,
    principal: ScopedAdmin,
    session: Session,
) -> ScheduleJobRead:
    job, data = await create_schedule_job(
        session,
        principal,
        activity_id,
        payload,
        idempotency_key.strip(),
    )
    if data is not None:
        cast(TaskExecutor, request.app.state.task_executor).submit(job.id, data)
    return job_read(job)


@router.get("/schedule-jobs/{job_id}", response_model=ScheduleJobRead)
async def read_job(
    job_id: int,
    principal: ScopedAdmin,
    session: Session,
) -> ScheduleJobRead:
    return job_read(await get_job_scoped(session, principal, job_id))


@router.delete("/schedule-jobs/{job_id}", response_model=ScheduleJobRead)
async def cancel_job(
    job_id: int,
    request: Request,
    principal: ScopedAdmin,
    session: Session,
) -> ScheduleJobRead:
    job = await get_job_scoped(session, principal, job_id)
    job = await cancel_schedule_job(session, job)
    cast(TaskExecutor, request.app.state.task_executor).cancel(job.id)
    return job_read(job)


@router.get("/activities/{activity_id}/plans", response_model=list[PlanRead] | list[PlanSummary])
async def list_plans(
    activity_id: int,
    principal: ScopedAdmin,
    session: Session,
    summary: bool = False,
) -> list[PlanRead] | list[PlanSummary]:
    await get_activity_scoped(session, principal, activity_id)
    plans = list(
        await session.scalars(
            select(SchedulePlan)
            .where(SchedulePlan.activity_id == activity_id)
            .order_by(SchedulePlan.version_number.desc())
        )
    )
    if summary:
        return [PlanSummary.model_validate(plan) for plan in plans]
    return [await plan_read(session, plan) for plan in plans]


@router.get("/plans/{plan_id}", response_model=PlanRead)
async def read_plan(
    plan_id: int,
    principal: ScopedAdmin,
    session: Session,
) -> PlanRead:
    return await plan_read(session, await get_plan_scoped(session, principal, plan_id))


@router.post("/plans/{plan_id}/copy", response_model=PlanRead, status_code=201)
async def duplicate_plan(
    plan_id: int,
    principal: ScopedAdmin,
    session: Session,
) -> PlanRead:
    source = await get_plan_scoped(session, principal, plan_id)
    return await plan_read(session, await copy_plan(session, source, principal))


@router.get("/plans/{plan_id}/compare/{other_plan_id}", response_model=PlanComparison)
async def compare_plan_versions(
    plan_id: int,
    other_plan_id: int,
    principal: ScopedAdmin,
    session: Session,
) -> PlanComparison:
    left = await get_plan_scoped(session, principal, plan_id)
    right = await get_plan_scoped(session, principal, other_plan_id)
    return await compare_plans(session, left, right)


@router.patch("/plans/{plan_id}/groups/{group_id}", response_model=PlanRead)
async def edit_group(
    plan_id: int,
    group_id: int,
    payload: GroupAdjustment,
    request: Request,
    principal: ScopedAdmin,
    session: Session,
) -> PlanRead:
    plan = await get_plan_scoped(session, principal, plan_id)
    return await plan_read(
        session,
        await adjust_group(session, plan, group_id, payload, principal, request.state.request_id),
    )


@router.post("/plans/{plan_id}/validate", response_model=PlanRead)
async def revalidate_plan(
    plan_id: int,
    principal: ScopedAdmin,
    session: Session,
) -> PlanRead:
    plan = await get_plan_scoped(session, principal, plan_id)
    return await plan_read(session, await validate_plan(session, plan))


@router.post("/plans/{plan_id}/publish", response_model=PlanRead)
async def publish_plan_version(
    plan_id: int,
    request: Request,
    principal: ScopedAdmin,
    session: Session,
) -> PlanRead:
    plan = await get_plan_scoped(session, principal, plan_id)
    published = await publish_plan(session, plan, principal, request.state.request_id)
    return await plan_read(session, published)


@router.post("/plans/{plan_id}/withdraw", response_model=PlanRead)
@router.post("/plans/{plan_id}/archive", response_model=PlanRead)
async def withdraw_plan_version(
    plan_id: int,
    request: Request,
    principal: ScopedAdmin,
    session: Session,
) -> PlanRead:
    plan = await get_plan_scoped(session, principal, plan_id)
    archived = await archive_plan(session, plan, principal, request.state.request_id)
    return await plan_read(session, archived)


@router.get("/teacher/schedule", response_model=list[TeacherScheduleItem])
async def read_teacher_schedule(
    principal: TeacherPrincipal,
    session: Session,
) -> list[TeacherScheduleItem]:
    return await teacher_schedule(session, principal)


@router.post(
    "/teacher/assignments/{panel_assignment_id}/confirm",
    response_model=ConfirmationRead,
)
async def confirm_assignment(
    panel_assignment_id: int,
    principal: TeacherPrincipal,
    session: Session,
) -> ConfirmationRead:
    return await confirm_teacher_assignment(session, principal, panel_assignment_id)


@router.get(
    "/teacher/assignments/{assignment_id}/reschedule-options", response_model=list[ResourceOption]
)
async def read_reschedule_options(
    assignment_id: int, principal: TeacherPrincipal, session: Session
) -> list[ResourceOption]:
    return await reschedule_options(session, principal, assignment_id)


@router.post(
    "/teacher/assignments/{assignment_id}/reschedule-requests",
    response_model=RescheduleRead,
    status_code=201,
)
async def submit_reschedule(
    assignment_id: int,
    payload: RescheduleCreate,
    request: Request,
    principal: TeacherPrincipal,
    session: Session,
) -> RescheduleRead:
    return await create_reschedule_request(
        session, principal, assignment_id, payload, request.state.request_id
    )


@router.get("/teacher/reschedule-requests", response_model=list[RescheduleRead])
async def teacher_reschedules(
    principal: TeacherPrincipal, session: Session
) -> list[RescheduleRead]:
    return await list_reschedule_requests(session, principal, own=True)


@router.get("/reschedule-requests", response_model=list[RescheduleRead])
async def academic_reschedules(
    principal: AcademicPrincipal, session: Session
) -> list[RescheduleRead]:
    return await list_reschedule_requests(session, principal, own=False)


@router.post("/reschedule-requests/{item_id}/review", response_model=RescheduleRead)
async def review_reschedule(
    item_id: int,
    payload: RescheduleReview,
    request: Request,
    principal: AcademicPrincipal,
    session: Session,
) -> RescheduleRead:
    return await review_reschedule_request(
        session, principal, item_id, payload, request.state.request_id
    )


@router.post("/reschedule-requests/{item_id}/draft", response_model=RescheduleRead)
async def draft_from_reschedule(
    item_id: int, request: Request, principal: AcademicPrincipal, session: Session
) -> RescheduleRead:
    return await start_reschedule(session, principal, item_id, request.state.request_id)
