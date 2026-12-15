from datetime import date, datetime, time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from defense_grouping.db.types import RecordID
from defense_grouping.models.defense import (
    ConfirmationStatus,
    JobStatus,
    PlanStatus,
    RescheduleStatus,
)


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ScheduleJobCreate(BaseModel):
    seed: int = Field(default=20260918, ge=0, le=2_147_483_647)
    time_limit_seconds: float = Field(default=60, gt=0, le=600)


class ScheduleJobRead(ORMModel):
    id: RecordID
    activity_id: RecordID
    status: JobStatus
    stage: str
    progress: float
    random_seed: int
    plan_id: RecordID | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class PersonReference(BaseModel):
    id: RecordID
    number: str
    name: str


class ResourceOption(BaseModel):
    id: RecordID
    label: str


class GroupRead(BaseModel):
    id: RecordID
    code: str
    slot_id: RecordID
    room_id: RecordID
    student_ids: list[RecordID]
    teacher_ids: list[RecordID]
    chair_id: RecordID
    version: int
    students: list[PersonReference] = Field(default_factory=list)
    teachers: list[PersonReference] = Field(default_factory=list)
    chair: PersonReference | None = None
    slot_label: str = ""
    room_name: str = ""
    date: date
    start_time: time
    end_time: time
    custom_time: bool = False


class PlanSummary(ORMModel):
    id: RecordID
    activity_id: RecordID
    version_number: int
    source_plan_id: RecordID | None
    status: PlanStatus
    validated_at: datetime | None
    published_at: datetime | None
    version: int


class PlanRead(BaseModel):
    id: RecordID
    activity_id: RecordID
    version_number: int
    source_plan_id: RecordID | None
    status: PlanStatus
    solver_parameters: dict[str, object]
    quality_metrics: dict[str, object]
    exception_snapshot: list[dict[str, object]]
    validated_at: datetime | None
    published_at: datetime | None
    version: int
    groups: list[GroupRead]
    slots: list[ResourceOption] = Field(default_factory=list)
    rooms: list[ResourceOption] = Field(default_factory=list)


class ManualTime(BaseModel):
    date: date
    start_time: time
    end_time: time

    @model_validator(mode="after")
    def validate_interval(self) -> "ManualTime":
        if any(t.tzinfo or t.second or t.microsecond for t in (self.start_time, self.end_time)):
            raise ValueError("请使用本地时间，精确到分钟")
        if self.start_time >= self.end_time:
            raise ValueError("结束时间必须晚于开始时间")
        return self


class StudentExchange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outgoing: RecordID
    incoming: RecordID


class GroupAdjustment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    custom_time: ManualTime | None = None
    create_draft: bool = False
    number_only: bool = False
    exchange: StudentExchange | None = None
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    version: int = Field(ge=1)
    student_ids: set[RecordID | str] | None = None
    teacher_ids: set[RecordID | str] | None = None
    chair_id: RecordID | str | None = None
    slot_id: RecordID | None = None
    room_id: RecordID | None = None

    @model_validator(mode="after")
    def check_time_source(self) -> "GroupAdjustment":
        if self.exchange and self.student_ids is not None:
            raise ValueError("学生换组不能和整组名单替换同时提交")
        if self.custom_time is not None and self.slot_id is not None:
            raise ValueError("标准时段和自定义时间只能选择一种")
        if not any(
            value is not None
            for value in (
                self.student_ids,
                self.teacher_ids,
                self.chair_id,
                self.slot_id,
                self.room_id,
                self.custom_time,
                self.exchange,
            )
        ):
            raise ValueError("请选择需要修改的项目")
        return self


class PlanComparison(BaseModel):
    left_plan_id: RecordID
    right_plan_id: RecordID
    student_moves: list[dict[str, object]]
    teacher_changes: list[dict[str, object]]
    resource_changes: list[dict[str, object]]
    objective_deltas: dict[str, int | float]
    exception_use_delta: int


class TeacherScheduleItem(BaseModel):
    activity_id: RecordID
    activity_name: str
    version_number: int
    plan_id: RecordID
    group_id: RecordID
    group_code: str
    panel_assignment_id: RecordID
    student_ids: list[RecordID]
    fellow_teacher_ids: list[RecordID]
    date: date
    start_time: time
    end_time: time
    room_id: RecordID
    exception_marker: bool
    confirmation_status: ConfirmationStatus
    students: list[PersonReference] = Field(default_factory=list)
    fellow_teachers: list[PersonReference] = Field(default_factory=list)
    room_name: str = ""


class ConfirmationRead(BaseModel):
    panel_assignment_id: RecordID
    status: ConfirmationStatus
    confirmed_at: datetime | None
    version: int


ShortNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class RescheduleCreate(BaseModel):
    requested_slot_id: RecordID
    reason: Annotated[ShortNote, Field(min_length=1)]


class RescheduleReview(BaseModel):
    decision: Literal["approved", "rejected"]
    note: ShortNote = ""


class RescheduleRead(BaseModel):
    id: RecordID
    activity_id: RecordID
    activity_name: str
    source_plan_version: int
    group_code: str
    requester: PersonReference
    requester_id: RecordID
    original_slot_label: str
    requested_slot_id: RecordID | None
    requested_slot_label: str
    reason: str
    status: RescheduleStatus
    created_at: datetime
    reviewed_at: datetime | None
    review_note: str | None
    draft_plan_id: RecordID | None
    draft_plan_version: int | None
    draft_group_id: RecordID | None
    applied_slot_label: str | None
