from enum import StrEnum
from typing import Annotated

from pydantic import Field, PlainSerializer


class PersonType(StrEnum):
    STUDENT = "student"
    TEACHER = "teacher"


class RecordStatus(StrEnum):
    ACTIVE = "active"
    INACTIVE = "inactive"


# Numeric in the database and Python. Keep API identifiers as strings so that
# browser controls and older clients do not need to coerce identity fields.
RecordID = Annotated[
    int, Field(gt=0, le=2147483647), PlainSerializer(str, return_type=str, when_used="json")
]
