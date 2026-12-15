from datetime import date, datetime

import pytest
from sqlalchemy import select

from defense_grouping.client.campus import reference
from defense_grouping.db.base import as_utc
from defense_grouping.imports_exports.course_times import SHANGHAI, CourseCalendar, CourseTimeError
from defense_grouping.models.availability import CourseOccupancy
from defense_grouping.models.master import AcademicTerm
from defense_grouping.sections import parse_sections
from tests.integration.test_imports import (
    counts,
    preflight_and_confirm,
    prepare_student_dependencies,
    wait_for_import,
    workbook_bytes,
)

COLUMNS = ["人员编号", "人员类型", "日期或教学周", "星期", "开始节次", "结束节次"]


def term(season: str, *, code: str = "202601") -> AcademicTerm:
    return AcademicTerm(
        id=int(code),
        code=code,
        start_date=date(2026, 9, 7),
        end_date=date(2027, 1, 24),
        section_timetable=reference().schedules[season],
    )


@pytest.mark.parametrize(
    ("season", "start", "end"), [("冬季", "14:00", "15:50"), ("夏季", "14:30", "16:20")]
)
def test_calendar_matches_week_and_excel_date(season, start, end):
    calendar = CourseCalendar([term(season)])
    for source in ("202601-第16周", "2026-12-21", datetime(2026, 12, 21, tzinfo=SHANGHAI)):
        row = dict(zip(COLUMNS, ["1001", "教师", source, 1, 5, 6], strict=True))
        time = calendar.resolve(row)
        assert (time.week, time.weekday) == (16, 1)
        assert time.start.astimezone(SHANGHAI).strftime("%H:%M") == start
        assert time.end.astimezone(SHANGHAI).strftime("%H:%M") == end


@pytest.mark.parametrize(
    ("raw_date", "weekday", "first", "last", "field"),
    [
        ("202601-第0周", 1, 1, 2, "日期或教学周"),
        ("202601-第21周", 7, 1, 2, "日期或教学周"),
        ("202601-第3周", 8, 1, 2, "星期"),
        ("202601-第3周", 1, 1.5, 2, "开始节次"),
        ("别院-第3周", 1, 2, 3, "日期或教学周"),
        ("2026-12-21", 1, 11, 12, "结束节次"),
        ("2026-12-21", 1, 6, 5, "结束节次"),
    ],
)
def test_invalid_periods_are_not_silently_replaced(raw_date, weekday, first, last, field):
    calendar = CourseCalendar([term("冬季")])
    with pytest.raises(CourseTimeError) as result:
        calendar.resolve(
            dict(zip(COLUMNS, ["1001", "教师", raw_date, weekday, first, last], strict=True))
        )
    assert result.value.field == field


def test_overlapping_calendars_require_explicit_code():
    calendar = CourseCalendar([term("冬季"), term("夏季", code="202602")])
    with pytest.raises(CourseTimeError, match="多个学期"):
        calendar.resolve({"日期或教学周": "2026-12-21", "开始节次": 5, "结束节次": 5})
    actual = calendar.resolve(
        {"日期或教学周": "202602-第16周", "星期": 1, "开始节次": 5, "结束节次": 5}
    )
    assert actual.start.astimezone(SHANGHAI).strftime("%H:%M") == "14:30"


def test_partial_and_overlapping_section_tables():
    item = term("冬季")
    item.section_timetable = {k: v for k, v in item.section_timetable.items() if k != "5"}
    with pytest.raises(CourseTimeError, match="没有第 5 节"):
        CourseCalendar([item]).resolve({"日期或教学周": "2026-12-21", "开始节次": 4, "结束节次": 6})
    with pytest.raises(ValueError, match="重叠"):
        parse_sections(
            {"1": {"start": "08:00", "end": "08:50"}, "2": {"start": "08:45", "end": "09:00"}}
        )


@pytest.mark.asyncio
async def test_preflight_term_change_requires_new_review_and_keeps_week(master_harness):
    h = master_harness
    headers = await h.headers()
    await prepare_student_dependencies(h, headers)
    resp = await h.client.post(
        "/api/v1/terms",
        headers=headers,
        json={
            "code": "202601",
            "name": "示例学期",
            "department_id": str(h.department_id),
            "start_date": "2026-09-07",
            "end_date": "2027-01-24",
            "section_timetable": reference().schedules["夏季"],
        },
    )
    assert resp.status_code == 201, resp.text
    item = resp.json()
    data = workbook_bytes("课程占用", COLUMNS, [["T001", "教师", "202601-第16周", 1, 5, 6]])
    created = await h.client.post(
        "/api/v1/imports/course/preflight",
        headers=headers,
        files={
            "file": (
                "课表.xlsx",
                data,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert created.status_code == 202, created.text
    preview = await wait_for_import(h, created.json()["id"])
    assert preview["status"] == "ready", preview
    change = await h.client.patch(
        f"/api/v1/terms/{item['id']}",
        headers=headers,
        json={"version": item["version"], "section_timetable": reference().schedules["冬季"]},
    )
    assert change.status_code == 200, change.text
    stale = await h.client.post(f"/api/v1/imports/{preview['id']}/confirm", headers=headers)
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["code"] == "import_preview_changed"
    current = await preflight_and_confirm(h, headers, "course", "课表.xlsx", data)
    assert counts(current) == (1, 0, 0)
    duplicate = workbook_bytes("课程占用", COLUMNS, [["T001", "教师", "2026-12-21", 1, 5, 6]])
    assert counts(await preflight_and_confirm(h, headers, "course", "课表.xlsx", duplicate)) == (
        0,
        0,
        1,
    )
    async with h.database.session() as session:
        row = (await session.scalars(select(CourseOccupancy))).one()
        assert row.academic_term_id == int(item["id"])
        assert (row.teaching_week, row.weekday, row.start_section, row.end_section) == (16, 1, 5, 6)
        assert as_utc(row.starts_at).astimezone(SHANGHAI).strftime("%H:%M") == "14:00"
        assert as_utc(row.ends_at).astimezone(SHANGHAI).strftime("%H:%M") == "15:50"
