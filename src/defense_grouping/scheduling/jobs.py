"""Create and persist scheduling runs. Retrieve records within the caller’s department."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.auth.permissions import Principal
from defense_grouping.db.base import utc_now
from defense_grouping.master_data.service import (
    require_department_scope,
)
from defense_grouping.models.defense import (
    DefenseActivity,
    DefenseGroup,
    JobStatus,
    PanelAssignment,
    PlanStatus,
    ScheduleJob,
    SchedulePlan,
    StudentAssignment,
)
from defense_grouping.models.identity import Role, RoleAssignment
from defense_grouping.scheduling.domain import (
    SchedulingInput,
)
from defense_grouping.scheduling.drafts import _next_plan_version
from defense_grouping.scheduling.inputs import build_scheduling_input
from defense_grouping.scheduling.plan_checks import _exception_snapshot
from defense_grouping.scheduling.reschedule import (
    lock_activity,
)
from defense_grouping.scheduling.schemas import (
    ScheduleJobCreate,
    ScheduleJobRead,
)
from defense_grouping.scheduling.solver import SolveOutcome
from defense_grouping.scheduling.validator import validate_solution


async def get_activity_scoped(
    session: AsyncSession,
    principal: Principal,
    activity_id: int,
) -> DefenseActivity:
    activity = await session.get(DefenseActivity, activity_id)
    if activity is None:
        raise APIError(status_code=404, code="activity_not_found", message="答辩活动不存在")
    require_department_scope(principal, activity.department_id)
    if Role.SYSTEM_ADMIN not in principal.roles:
        assignment = await session.scalar(
            select(RoleAssignment.id).where(
                RoleAssignment.user_id == principal.user_id,
                RoleAssignment.role == Role.ACADEMIC_ADMIN,
                RoleAssignment.department_id == activity.department_id,
            )
        )
        if assignment is None:
            raise APIError(
                status_code=403, code="department_scope_denied", message="无权管理该院系的答辩活动"
            )
    return activity


async def get_job_scoped(
    session: AsyncSession,
    principal: Principal,
    job_id: int,
) -> ScheduleJob:
    job = await session.get(ScheduleJob, job_id)
    if job is None:
        raise APIError(status_code=404, code="schedule_job_not_found", message="排组任务不存在")
    await get_activity_scoped(session, principal, job.activity_id)
    return job


async def get_plan_scoped(
    session: AsyncSession,
    principal: Principal,
    plan_id: int,
) -> SchedulePlan:
    plan = await session.get(SchedulePlan, plan_id)
    if plan is None:
        raise APIError(status_code=404, code="plan_not_found", message="排组方案不存在")
    await get_activity_scoped(session, principal, plan.activity_id)
    return plan


def job_read(job: ScheduleJob) -> ScheduleJobRead:
    return ScheduleJobRead(
        id=job.id,
        activity_id=job.activity_id,
        status=job.status,
        stage=job.stage,
        progress=job.progress,
        random_seed=job.random_seed,
        plan_id=job.result_plan_id,
        error_code=job.error_code,
        error_message=job.error_message,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


async def create_schedule_job(
    session: AsyncSession,
    principal: Principal,
    activity_id: int,
    payload: ScheduleJobCreate,
    idempotency_key: str,
) -> tuple[ScheduleJob, SchedulingInput | None]:
    await get_activity_scoped(session, principal, activity_id)
    existing = await session.scalar(
        select(ScheduleJob).where(
            ScheduleJob.created_by_id == principal.user_id,
            ScheduleJob.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        if existing.activity_id != activity_id:
            raise APIError(
                status_code=409,
                code="idempotency_key_conflict",
                message="幂等键已用于其他答辩活动",
            )
        return existing, None
    data = await build_scheduling_input(session, activity_id, seed=payload.seed)
    job = ScheduleJob(
        activity_id=activity_id,
        created_by_id=principal.user_id,
        status=JobStatus.PENDING,
        stage="pending",
        progress=0,
        input_summary={
            "students": len(data.students),
            "teachers": len(data.teachers),
            "slots": len(data.slots),
            "rooms": len(data.rooms),
            "time_limit_seconds": payload.time_limit_seconds,
        },
        random_seed=payload.seed,
        idempotency_key=idempotency_key,
    )
    session.add(job)
    await session.commit()
    return job, data


async def cancel_schedule_job(session: AsyncSession, job: ScheduleJob) -> ScheduleJob:
    if job.status == JobStatus.CANCELLED:
        return job
    if job.status in {JobStatus.SUCCEEDED, JobStatus.FAILED}:
        raise APIError(status_code=409, code="job_already_finished", message="任务已经结束")
    job.status = JobStatus.CANCELLED
    job.stage = "cancelled"
    job.error_code = "cancelled_by_user"
    job.error_message = "任务已由用户取消"
    job.finished_at = utc_now()
    job.version += 1
    await session.commit()
    return job


async def persist_solve_outcome(
    session: AsyncSession,
    job_id: int,
    data: SchedulingInput,
    outcome: SolveOutcome,
) -> None:
    job = await session.get(ScheduleJob, job_id)
    if job is None or job.status == JobStatus.CANCELLED:
        return
    if outcome.solution is None or outcome.status not in {"feasible", "optimal"}:
        job.status = JobStatus.FAILED
        job.stage = "failed"
        job.progress = 1
        job.error_code = outcome.status
        job.error_message = "; ".join(item.message for item in outcome.diagnostics)[:2000]
        job.finished_at = utc_now()
        job.version += 1
        await session.commit()
        return

    report = validate_solution(data, outcome.solution)
    if not report.valid:
        codes = ", ".join(item.code for item in report.violations)
        raise RuntimeError(f"solver result failed persistence validation: {codes}")
    await lock_activity(session, job.activity_id)
    job = await session.get(ScheduleJob, job_id, populate_existing=True)
    if job is None or job.status == JobStatus.CANCELLED:
        return
    plan = SchedulePlan(
        activity_id=job.activity_id,
        version_number=await _next_plan_version(session, job.activity_id),
        created_by_id=job.created_by_id,
        status=PlanStatus.READY,
        solver_parameters={
            "seed": data.seed,
            "time_limit_seconds": job.input_summary.get("time_limit_seconds", 60),
            "status": outcome.status,
            "elapsed_seconds": outcome.elapsed_seconds,
        },
        quality_metrics=dict(outcome.solution.objective_components),
        exception_snapshot=_exception_snapshot(data, report.used_exception_ids),
        validated_at=utc_now(),
    )
    session.add(plan)
    await session.flush()
    for group_solution in outcome.solution.groups:
        group = DefenseGroup(
            plan_id=plan.id,
            code=group_solution.id,
            slot_id=int(group_solution.slot_id),
            room_id=int(group_solution.room_id),
        )
        session.add(group)
        await session.flush()
        session.add_all(
            [
                StudentAssignment(
                    plan_id=plan.id,
                    group_id=group.id,
                    student_id=int(student_id),
                )
                for student_id in group_solution.student_ids
            ]
        )
        session.add_all(
            [
                PanelAssignment(
                    plan_id=plan.id,
                    group_id=group.id,
                    teacher_id=int(teacher_id),
                    is_chair=teacher_id == group_solution.chair_id,
                )
                for teacher_id in group_solution.teacher_ids
            ]
        )
    job.status = JobStatus.SUCCEEDED
    job.stage = "completed"
    job.progress = 1
    job.result_plan_id = plan.id
    job.finished_at = utc_now()
    job.error_code = None
    job.error_message = None
    job.version += 1
    await session.commit()
