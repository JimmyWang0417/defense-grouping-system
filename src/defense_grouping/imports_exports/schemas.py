from enum import StrEnum

from pydantic import BaseModel, Field

from defense_grouping.db.types import RecordID
from defense_grouping.models.governance import ImportStatus


class ImportKind(StrEnum):
    STUDENT = "student"
    TEACHER = "teacher"
    COURSE = "course"
    LEAVE = "leave"
    SLOT = "slot"
    ROOM = "room"


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class ImportIssue(BaseModel):
    sheet: str
    row: int
    field: str
    severity: Severity
    code: str
    message: str


class ImportPreview(BaseModel):
    id: RecordID
    kind: ImportKind
    status: ImportStatus
    progress: int
    creates: int
    updates: int
    unchanged: int
    issues: list[ImportIssue]
    changes: list[str] = Field(default_factory=list)


class ImportResult(BaseModel):
    id: RecordID
    status: ImportStatus
    creates: int
    updates: int
    unchanged: int
