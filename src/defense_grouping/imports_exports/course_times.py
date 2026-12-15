"""Resolve course periods against the importing department's own term calendar."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.models.master import AcademicTerm
from defense_grouping.sections import parse_sections

SHANGHAI = ZoneInfo("Asia/Shanghai")
# Keep the former clock exclusively for imports with no configured timetable.
LEGACY_SECTIONS: dict[int, tuple[time, time]] = {
    1: (time(8, 0), time(8, 45)),
    2: (time(8, 55), time(9, 40)),
    3: (time(10, 0), time(10, 45)),
    4: (time(10, 55), time(11, 40)),
    5: (time(14, 0), time(14, 45)),
    6: (time(14, 55), time(15, 40)),
    7: (time(16, 0), time(16, 45)),
    8: (time(16, 55), time(17, 40)),
    9: (time(19, 0), time(19, 45)),
    10: (time(19, 55), time(20, 40)),
    11: (time(20, 50), time(21, 35)),
    12: (time(21, 45), time(22, 30)),
}


class CourseTimeError(ValueError):
    def __init__(self, message: str, field: str = "日期或教学周"):
        self.field = field
        super().__init__(message)


def _integer(row: dict[str, Any], field: str, max_value: int) -> int:
    raw = str(row.get(field, "")).strip()
    if not re.fullmatch(r"[0-9]{1,2}", raw) or not 1 <= int(raw) <= max_value:
        raise CourseTimeError(f"{field}请填写 1 至 {max_value} 的整数", field)
    return int(raw)


@dataclass(frozen=True)
class ResolvedCourse:
    start: datetime
    end: datetime
    source: str
    term_id: int | None
    week: int | None
    weekday: int
    first: int
    last: int

    def metadata(self) -> dict[str, object]:
        return {
            "calendar_source": self.source,
            "academic_term_id": self.term_id,
            "teaching_week": self.week,
            "weekday": self.weekday,
            "start_section": self.first,
            "end_section": self.last,
        }


class CourseCalendar:
    def __init__(self, terms: list[AcademicTerm]):
        self.terms = {t.code: t for t in terms}
        self._clocks: dict[int, dict[int, tuple[time, time]]] = {}

    @classmethod
    async def load(cls, session: AsyncSession, department_id: int) -> CourseCalendar:
        terms = await session.scalars(
            select(AcademicTerm).where(AcademicTerm.department_id == department_id)
        )
        return cls(list(terms))

    def _calendar_date(self, row: dict[str, Any]) -> tuple[date, AcademicTerm | None, str]:
        raw = row.get("日期或教学周")
        if isinstance(raw, datetime):
            raw = raw.date()
        spec = str(raw).strip()
        week_match = re.fullmatch(r"(.+)-第([0-9]{1,3})周", spec)
        if week_match:
            term = self.terms.get(week_match[1])
            if term is None:
                raise CourseTimeError("当前院系没有这个学期，请核对编号或先在基础数据中创建学期")
            weekday = _integer(row, "星期", 7)
            week = int(week_match[2])
            offset = (week - 1) * 7 + weekday - term.start_date.isoweekday()
            if week == 0 or not 0 <= offset <= (term.end_date - term.start_date).days:
                raise CourseTimeError("所填教学周和星期超出学期起止日期")
            return term.start_date + timedelta(days=offset), term, spec
        try:
            day = date.fromisoformat(spec)
        except ValueError:
            raise CourseTimeError("请填日期或教学周，例如 2026-12-21 或 202601-第16周") from None
        matches = [t for t in self.terms.values() if t.start_date <= day <= t.end_date]
        if len(matches) > 1:
            raise CourseTimeError(
                "该日期对应多个学期，请填写具体学期编号和教学周，例如 202601-第16周"
            )
        return day, matches[0] if matches else None, day.isoformat()

    def resolve(self, row: dict[str, Any]) -> ResolvedCourse:
        first, last = _integer(row, "开始节次", 30), _integer(row, "结束节次", 30)
        if last < first:
            raise CourseTimeError("结束节次不能早于开始节次", "结束节次")
        day, term, source = self._calendar_date(row)
        slots = LEGACY_SECTIONS
        if term is not None and term.section_timetable:
            if term.id not in self._clocks:
                try:
                    self._clocks[term.id] = parse_sections(term.section_timetable)
                except ValueError as exc:
                    raise CourseTimeError(f"请先修正学期 {term.code} 的节次表。{exc}") from exc
            slots = self._clocks[term.id]
        for section in range(first, last + 1):
            if section not in slots:
                raise CourseTimeError(
                    f"节次表没有第 {section} 节，请核对学期或补齐上课时间",
                    "开始节次" if section == first else "结束节次",
                )
        week = ((day - term.start_date).days + term.start_date.weekday()) // 7 + 1 if term else None
        return ResolvedCourse(
            datetime.combine(day, slots[first][0], SHANGHAI).astimezone(UTC),
            datetime.combine(day, slots[last][1], SHANGHAI).astimezone(UTC),
            source,
            term.id if term else None,
            week,
            day.isoweekday(),
            first,
            last,
        )

    def matches_preview(self, command: dict[str, Any]) -> bool:
        if "calendar_source" not in command:
            return False
        try:
            actual = self.resolve(
                {
                    "日期或教学周": command["calendar_source"],
                    "星期": command["weekday"],
                    "开始节次": command["start_section"],
                    "结束节次": command["end_section"],
                }
            )
        except CourseTimeError:
            return False
        return (
            actual.start.isoformat() == command["starts_at"]
            and actual.end.isoformat() == command["ends_at"]
            and all(command[k] == v for k, v in actual.metadata().items())
        )
