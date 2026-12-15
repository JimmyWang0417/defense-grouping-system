"""Public entry points for scheduling. Each workflow owns its transaction boundary."""

from defense_grouping.scheduling.adjustments import adjust_group
from defense_grouping.scheduling.drafts import copy_plan, start_reschedule
from defense_grouping.scheduling.inputs import build_scheduling_input
from defense_grouping.scheduling.jobs import (
    cancel_schedule_job,
    create_schedule_job,
    get_activity_scoped,
    get_job_scoped,
    get_plan_scoped,
    job_read,
    persist_solve_outcome,
)
from defense_grouping.scheduling.plan_queries import (
    compare_plans,
    person_reference,
    plan_read,
    plan_solution,
    room_label,
)
from defense_grouping.scheduling.publication import archive_plan, publish_plan, validate_plan
from defense_grouping.scheduling.teacher_portal import confirm_teacher_assignment, teacher_schedule

__all__ = [
    "adjust_group",
    "archive_plan",
    "build_scheduling_input",
    "cancel_schedule_job",
    "compare_plans",
    "confirm_teacher_assignment",
    "copy_plan",
    "create_schedule_job",
    "get_activity_scoped",
    "get_job_scoped",
    "get_plan_scoped",
    "job_read",
    "persist_solve_outcome",
    "person_reference",
    "plan_read",
    "plan_solution",
    "publish_plan",
    "room_label",
    "start_reschedule",
    "teacher_schedule",
    "validate_plan",
]
