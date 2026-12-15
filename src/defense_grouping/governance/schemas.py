from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from defense_grouping.db.types import RecordID
from defense_grouping.models.governance import ApprovalStatus


class ExceptionRequest(BaseModel):
    activity_id: RecordID
    constraint_code: Literal[
        "advisor_conflict",
        "course_conflict",
        "leave_conflict",
        "workload_limit",
    ]
    subject_type: Literal["teacher_student", "person_slot", "teacher"]
    teacher_id: RecordID | None = None
    student_id: RecordID | None = None
    person_id: RecordID | None = None
    slot_id: RecordID | None = None
    reason: str = Field(min_length=10, max_length=1000)
    expires_at: datetime

    @model_validator(mode="after")
    def exact_scope(self) -> "ExceptionRequest":
        if self.constraint_code == "advisor_conflict":
            valid = (
                self.subject_type == "teacher_student"
                and self.teacher_id is not None
                and self.student_id is not None
                and self.person_id is None
                and self.slot_id is None
            )
        elif self.constraint_code in {"course_conflict", "leave_conflict"}:
            valid = (
                self.subject_type == "person_slot"
                and self.person_id is not None
                and self.slot_id is not None
                and self.teacher_id is None
                and self.student_id is None
            )
        else:
            valid = (
                self.subject_type == "teacher"
                and self.teacher_id is not None
                and self.student_id is None
                and self.person_id is None
                and self.slot_id is None
            )
        if not valid:
            raise ValueError("exception subject IDs must exactly match the constraint scope")
        return self


class ExceptionRead(BaseModel):
    requester_name: str | None = None
    model_config = ConfigDict(from_attributes=True)

    id: RecordID
    activity_id: RecordID
    constraint_code: str
    subject_type: str
    teacher_id: RecordID | None
    student_id: RecordID | None
    person_id: RecordID | None
    slot_id: RecordID | None
    reason: str
    requester_id: RecordID
    approver_id: RecordID | None
    expires_at: datetime
    status: ApprovalStatus
    decided_at: datetime | None
    revoked_at: datetime | None
    version: int


class ExceptionListItem(ExceptionRead):
    """Current viewer's departmental authority, independent of the requester's identity."""

    can_approve_exceptions: bool = False


class AuditRead(BaseModel):
    actor_name: str | None = None
    model_config = ConfigDict(from_attributes=True)

    id: RecordID
    actor_id: RecordID | None
    action: str
    object_type: str
    object_id: RecordID | None
    request_id: str
    before_summary: dict[str, object] | None
    after_summary: dict[str, object] | None
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditRead]
    page: int
    page_size: int
    total: int
