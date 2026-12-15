from datetime import date, datetime, time
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from defense_grouping.db.types import PersonType, RecordID
from defense_grouping.models.availability import LeaveStatus
from defense_grouping.models.defense import ActivityStatus
from defense_grouping.sections import parse_sections


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page[T](BaseModel):
    items: list[T]
    page: int
    page_size: int
    total: int


class DepartmentCreate(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=120)


class DepartmentUpdate(BaseModel):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    is_active: bool | None = None


class DepartmentRead(ORMModel):
    id: RecordID
    code: str
    name: str
    is_active: bool
    version: int


class DepartmentChildCreate(BaseModel):
    department_id: RecordID
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=120)


class DepartmentChildUpdate(BaseModel):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    is_active: bool | None = None


class MajorRead(ORMModel):
    id: RecordID
    department_id: RecordID
    code: str
    name: str
    is_active: bool
    version: int


class DirectionUpdate(BaseModel):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)


class DirectionRead(ORMModel):
    id: RecordID
    department_id: RecordID
    code: str
    name: str
    version: int


class TeacherCreate(BaseModel):
    employee_number: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    department_id: RecordID
    title: str = Field(default="", max_length=80)
    title_rank: int = Field(ge=1, le=10)
    direction_ids: set[RecordID] = Field(default_factory=set)
    workload_limit: int = Field(ge=1, le=100)


class TeacherUpdate(BaseModel):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=80)
    title: str | None = Field(default=None, max_length=80)
    title_rank: int | None = Field(default=None, ge=1, le=10)
    direction_ids: set[RecordID] | None = None
    workload_limit: int | None = Field(default=None, ge=1, le=100)
    is_active: bool | None = None


class TeacherRead(ORMModel):
    id: RecordID
    employee_number: str
    name: str
    department_id: RecordID
    title: str
    title_rank: int
    direction_ids: list[RecordID]
    workload_limit: int
    is_active: bool
    version: int


class StudentCreate(BaseModel):
    student_number: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    department_id: RecordID
    major_id: RecordID
    grade: str = Field(min_length=1, max_length=20)
    direction_ids: set[RecordID] = Field(default_factory=set)
    advisor_id: RecordID | str
    number_only: bool = Field(
        default=False, exclude=True, description="仅按导师工号匹配，未找到时不回退到内部编号"
    )


class StudentUpdate(BaseModel):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=80)
    major_id: RecordID | None = None
    grade: str | None = Field(default=None, min_length=1, max_length=20)
    direction_ids: set[RecordID] | None = None
    advisor_id: RecordID | str | None = None
    number_only: bool = Field(
        default=False, exclude=True, description="仅按导师工号匹配，未找到时不回退到内部编号"
    )
    is_active: bool | None = None


class StudentRead(ORMModel):
    id: RecordID
    student_number: str
    name: str
    department_id: RecordID
    major_id: RecordID
    grade: str
    direction_ids: list[RecordID]
    advisor_id: RecordID
    advisor_number: str = ""
    advisor_name: str = ""
    is_active: bool
    version: int


def validate_section_table(value: dict[str, object]) -> dict[str, object]:
    parse_sections(value)
    return value


SectionTable = Annotated[dict[str, object], AfterValidator(validate_section_table)]


class AcademicTermCreate(BaseModel):
    department_id: RecordID
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=120)
    start_date: date
    end_date: date
    section_timetable: SectionTable = Field(default_factory=dict)

    @model_validator(mode="after")
    def dates_in_order(self) -> "AcademicTermCreate":
        if self.end_date < self.start_date:
            raise ValueError("end_date must be on or after start_date")
        return self


class AcademicTermUpdate(BaseModel):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    start_date: date | None = None
    end_date: date | None = None
    section_timetable: SectionTable | None = None


class AcademicTermRead(ORMModel):
    id: RecordID
    department_id: RecordID
    code: str
    name: str
    start_date: date
    end_date: date
    section_timetable: dict[str, object]
    version: int


class IntervalWrite(BaseModel):
    department_id: RecordID
    person_type: PersonType
    person_id: RecordID | str
    number_only: bool = Field(
        default=False, exclude=True, description="仅按工号或学号匹配，未找到时不回退到内部编号"
    )
    starts_at: datetime
    ends_at: datetime

    @model_validator(mode="after")
    def interval_in_order(self) -> "IntervalWrite":
        if self.starts_at.tzinfo is None or self.ends_at.tzinfo is None:
            raise ValueError("起止时间必须包含时区")
        if self.ends_at <= self.starts_at:
            raise ValueError("结束时间必须晚于开始时间")
        return self


class IntervalUpdate(BaseModel):
    version: int = Field(ge=1)
    department_id: RecordID | None = None
    person_type: PersonType | None = None
    person_id: RecordID | str | None = None
    number_only: bool = Field(default=True, exclude=True)
    starts_at: datetime | None = None
    ends_at: datetime | None = None

    @model_validator(mode="after")
    def required_values(self) -> "IntervalUpdate":
        for field in self.model_fields_set & {
            "department_id",
            "person_type",
            "person_id",
            "starts_at",
            "ends_at",
            "reason",
            "status",
        }:
            if getattr(self, field) is None:
                raise ValueError(f"{field} 不能为空")
        return self


class CourseSections(BaseModel):
    academic_term_id: RecordID | None = None
    teaching_week: int | None = Field(default=None, ge=1, le=60)
    weekday: int | None = Field(default=None, ge=1, le=7)
    start_section: int | None = Field(default=None, ge=1, le=30)
    end_section: int | None = Field(default=None, ge=1, le=30)


class OccupancyCreate(IntervalWrite, CourseSections):
    pass


class OccupancyRead(ORMModel, CourseSections):
    id: RecordID
    department_id: RecordID
    person_type: PersonType
    person_id: RecordID
    person_number: str = ""
    person_name: str = ""
    starts_at: datetime
    ends_at: datetime
    version: int


class OccupancyUpdate(IntervalUpdate, CourseSections):
    pass


class LeaveCreate(IntervalWrite):
    reason: str = Field(min_length=2, max_length=1000)


class LeaveUpdate(IntervalUpdate):
    reason: str | None = Field(default=None, min_length=2, max_length=1000)
    status: LeaveStatus | None = None


class LeaveRead(ORMModel):
    id: RecordID
    department_id: RecordID
    person_type: PersonType
    person_id: RecordID
    person_number: str = ""
    person_name: str = ""
    starts_at: datetime
    ends_at: datetime
    reason: str
    status: LeaveStatus
    version: int


class RoomAvailabilityCreate(BaseModel):
    department_id: RecordID
    room_id: RecordID
    available_date: date
    start_time: time
    end_time: time


class RoomAvailabilityUpdate(BaseModel):
    updated_at: datetime
    department_id: RecordID | None = None
    room_id: RecordID | None = None
    available_date: date | None = None
    start_time: time | None = None
    end_time: time | None = None

    @model_validator(mode="after")
    def required_values(self) -> "RoomAvailabilityUpdate":
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("教室和开放时段不能为空")
        return self


class RoomAvailabilityRead(RoomAvailabilityCreate):
    id: RecordID
    updated_at: datetime
    campus: str
    building: str
    name: str


class RoomCreate(BaseModel):
    department_id: RecordID
    campus: str = Field(min_length=1, max_length=120)
    building: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=120)
    capacity: int = Field(ge=1, le=10000)


class RoomUpdate(BaseModel):
    version: int = Field(ge=1)
    campus: str | None = Field(default=None, min_length=1, max_length=120)
    building: str | None = Field(default=None, min_length=1, max_length=120)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    capacity: int | None = Field(default=None, ge=1, le=10000)


class RoomRead(ORMModel):
    id: RecordID
    department_id: RecordID
    campus: str
    building: str
    name: str
    capacity: int
    version: int


class ActivityCreate(BaseModel):
    department_id: RecordID
    name: str = Field(min_length=1, max_length=200)
    academic_year: str = Field(min_length=1, max_length=20)
    semester: str = Field(min_length=1, max_length=20)
    academic_term_id: RecordID | None = None


class ActivityUpdate(BaseModel):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    status: ActivityStatus | None = None


class ActivityRead(ORMModel):
    id: RecordID
    department_id: RecordID
    name: str
    academic_year: str
    semester: str
    academic_term_id: RecordID | None
    status: ActivityStatus
    current_rule_version: int
    version: int


class ActivityRulesWrite(BaseModel):
    students_per_group: int = Field(ge=1, le=100)
    teachers_per_group: int = Field(ge=1, le=20)
    chair_min_title_rank: int = Field(ge=1, le=10)
    teacher_workload_limit: int = Field(ge=1, le=100)
    balance_students_weight: int = Field(ge=0, le=1000)
    balance_teacher_load_weight: int = Field(ge=0, le=1000)
    direction_match_weight: int = Field(ge=0, le=1000)
    compact_schedule_weight: int = Field(ge=0, le=1000)
    exception_use_weight: int = Field(ge=0, le=1000)


class ActivityRulesRead(ActivityRulesWrite):
    id: RecordID
    activity_id: RecordID
    rule_version: int


class SlotWrite(BaseModel):
    date: date
    start_time: time
    end_time: time
    max_groups: int = Field(ge=1, le=200)

    @model_validator(mode="after")
    def times_in_order(self) -> "SlotWrite":
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be after start_time")
        return self


class SlotUpdate(SlotWrite):
    version: int = Field(ge=1)


class SlotRead(ORMModel):
    id: RecordID
    activity_id: RecordID
    date: date
    start_time: time
    end_time: time
    max_groups: int
    version: int
    lock_reason: str = ""


class ActivityRoomsWrite(BaseModel):
    room_ids: set[RecordID]
    expected_room_ids: set[RecordID] | None = None


class ActivityResourcesRead(BaseModel):
    activity: ActivityRead
    slots: list[SlotRead]
    rooms: list[RoomRead]
    selected_room_ids: list[RecordID]
    used_room_ids: list[RecordID]
