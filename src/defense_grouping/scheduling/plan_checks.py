"""The same independent checks run before saving edits, validating and publishing."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.models.defense import (
    PlanStatus,
    SchedulePlan,
)
from defense_grouping.scheduling.domain import (
    SchedulingInput,
    Violation,
)
from defense_grouping.scheduling.inputs import build_scheduling_input
from defense_grouping.scheduling.plan_queries import _integer_value, plan_solution
from defense_grouping.scheduling.validator import validate_solution


def _exception_snapshot(
    data: SchedulingInput,
    used_exception_ids: frozenset[str],
) -> list[dict[str, object]]:
    return [
        {
            "id": exception.id,
            "constraint_code": exception.constraint_code,
            "teacher_id": exception.teacher_id,
            "student_id": exception.student_id,
            "person_id": exception.person_id,
            "slot_id": exception.slot_id,
        }
        for exception in data.exceptions
        if exception.id in used_exception_ids
    ]


def _validation_error(violations: tuple[Violation, ...]) -> APIError:
    messages = list(dict.fromkeys(item.message for item in violations))
    description = "、".join(messages[:3])
    if len(messages) > 3:
        description += f"等 {len(messages)} 类冲突"
    return APIError(
        status_code=409,
        code="plan_validation_failed",
        message=f"请调整后再试。{description}",
        fields={f"violations.{index}": item.code for index, item in enumerate(violations)},
    )


async def check_persisted_plan(
    session: AsyncSession, plan: SchedulePlan, *, editing: bool = False
) -> list[dict[str, object]]:
    """Rebuild from current data so a change after validation cannot escape publication checks."""
    data = await build_scheduling_input(
        session,
        plan.activity_id,
        seed=_integer_value(plan.solver_parameters.get("seed")),
        plan_id=plan.id,
    )
    report = validate_solution(data, await plan_solution(session, plan))
    if not report.valid:
        if editing:
            await session.rollback()
        else:
            plan.status = PlanStatus.DRAFT
            plan.validated_at = None
            plan.version += 1
            await session.commit()
        raise _validation_error(report.violations)
    return _exception_snapshot(data, report.used_exception_ids)
