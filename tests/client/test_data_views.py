from __future__ import annotations

from io import BytesIO
from typing import Any

import flet as ft
from openpyxl import Workbook, load_workbook

from defense_grouping.client.components.lookup import all_records
from defense_grouping.client.views.activity_wizard import ActivityWizardView
from defense_grouping.client.views.availability import AvailabilityView
from defense_grouping.client.views.imports import ImportsView
from defense_grouping.client.views.master_data import MasterDataView
from defense_grouping.imports_exports.schemas import ImportKind
from defense_grouping.imports_exports.templates import generate_template, parse_workbook
from tests.client.test_interactive_views import (
    FakePage,
    RecordingClient,
    academic_session,
    client,
    page,
)


def records(*items: dict[str, Any], total: int | None = None) -> dict[str, Any]:
    return {"items": list(items), "total": len(items) if total is None else total}


DEPARTMENT = {"id": "internal-1", "code": "SE", "name": "软件学院"}


def test_export_recognized_by_contents_and_template_keeps_numeric_ids(tmp_path) -> None:
    book = Workbook()
    book.active.title = "分组总表"
    book.create_sheet("学生安排")
    book.create_sheet("方案信息")
    path = tmp_path / "名单.xlsx"
    book.save(path)
    parsed = parse_workbook(path, ImportKind.STUDENT)
    assert not parsed.rows
    _, _, code, message = parsed.structural_errors[0]
    assert code == "exported_plan"
    assert "学生信息" in message and "下载模板" in message
    template = load_workbook(BytesIO(generate_template(ImportKind.STUDENT)))
    assert template["学生信息"].column_dimensions["A"].number_format == "@"
    assert template["填写说明"]["C2"].value.isdecimal()


async def test_lookup_skips_no_pages() -> None:
    api = RecordingClient()
    api.queue(records(DEPARTMENT, total=2), records({"id": "internal-2"}, total=2))
    assert len(await all_records(client(api), "departments")) == 2
    assert api.requests[-1].kwargs["params"]["page"] == 2


async def test_category_or_department_change_invalidates_preview() -> None:
    api = RecordingClient()
    view = ImportsView(page(FakePage()), client(api))
    api.queue(records(DEPARTMENT), {"id": "b1"}, {"id": "b1", "status": "ready", "creates": 1})
    await view.load_departments()
    assert view.department_id.value == DEPARTMENT["id"]
    view.set_selected_file("名单.xlsx", b"workbook")
    await view.run_preflight()
    assert view._can_confirm()
    view.department_id.value = "internal-2"
    await view.confirm()
    assert api.requests[-1].method == "GET"
    view.kind.value = "teacher"
    view.context_changed()
    assert view.confirm_button.disabled
    assert view.batch_id is None and view.preview is None and view.filename is None


async def test_table_navigation_and_search_reset() -> None:
    api = RecordingClient()
    view = MasterDataView(page(FakePage()), client(api), academic_session())
    api.queue(records(DEPARTMENT, total=26), records(DEPARTMENT, total=26), records(DEPARTMENT))
    await view.load()
    assert not view.editor.visible and not view.add_button.visible
    view.start_create()
    assert not view.editor.visible
    await view.change_page(2)
    assert api.requests[-1].kwargs["params"]["page"] == 2
    view.search.value = "软件"
    await view.query()
    assert api.requests[-1].kwargs["params"]["page"] == 1
    assert api.requests[-1].kwargs["params"]["search"] == "软件"


def test_master_students_use_names_and_numbers_and_filter_deps() -> None:
    view = MasterDataView(page(FakePage()), client(RecordingClient()))
    view.resource = "students"
    view.lookups = {
        "departments": [DEPARTMENT],
        "teachers": [
            {
                "id": "t-id",
                "employee_number": "0012",
                "name": "张老师",
                "department_id": "internal-1",
            }
        ],
        "directions": [
            {"id": "dir-1", "code": "ML", "name": "机器学习", "department_id": "internal-1"}
        ],
        "majors": [
            {"id": "m-id", "code": "SE", "name": "软件工程", "department_id": "internal-1"},
            {"id": "hidden", "code": "CE", "name": "电子工程", "department_id": "internal-2"},
        ],
    }
    view._build_form()
    assert not view.editor.visible and view.add_button.visible
    view.start_create()
    assert view.editor.visible and not view.add_button.visible
    view.reset_form()
    assert not view.editor.visible and view.add_button.visible
    assert isinstance(view.form["major_id"], ft.Dropdown)
    assert [item.key for item in view.form["major_id"].options] == ["m-id"]
    view._select(
        {
            "student_number": "001",
            "name": "张同学",
            "department_id": "internal-1",
            "major_id": "m-id",
            "grade": "2024",
            "advisor_number": "0012",
            "direction_ids": ["dir-1"],
            "version": 2,
            "id": "s-id",
        }
    )
    assert view.editor.visible and not view.add_button.visible
    assert view.form["advisor_id"].value == "0012"
    assert view._payload(updating=True)["direction_ids"] == ["dir-1"]
    assert view._payload(updating=True)["number_only"] is True
    assert view.form["student_number"].disabled


def test_local_intervals_accept_beijing_clock_and_reject_reversed_times() -> None:
    view = AvailabilityView(page(FakePage()), client(RecordingClient()))
    view.form["department_id"].value = "internal-1"
    view.form["person_id"].value = "0002"
    view.form["starts_at"].value = "2026-12-20 09:15"
    view.form["ends_at"].value = "2026-12-20 10:30"
    assert view._payload()["starts_at"] == "2026-12-20T09:15:00+08:00"
    assert view._payload()["number_only"] is True
    view.form["ends_at"].value = "2026-12-20 08:30"
    assert view._payload() is None
    assert view.form["ends_at"].error


def test_wizard_validates_and_removes_time_slots() -> None:
    view = ActivityWizardView(page(FakePage()), client(RecordingClient()), academic_session())
    view.slot_date.value = "2026-12-20"
    view.slot_start.value = "08:00"
    view.slot_end.value = "10:00"
    view.add_slot()
    view.slot_start.value = "09:00"
    view.slot_end.value = "11:00"
    view.add_slot()
    assert len(view.state.values["slots"]) == 1 and view.feedback.error
    view.slot_start.value = "10:00"
    view.add_slot()
    assert len(view.state.values["slots"]) == 2
    view.remove_slot(0)
    assert view.state.values["slots"][0]["start_time"] == "10:00"


async def test_wizard_passes_run_options_after_success() -> None:
    api = RecordingClient()
    session = academic_session()
    created = []

    async def complete(seed: int, limit: float) -> None:
        created.append((session.selected_activity_id, seed, limit))

    view = ActivityWizardView(page(FakePage()), client(api), session, on_created=complete)
    view.state.current_step = 4
    view.state.values.update(
        {
            "department_id": "d1",
            "name": "秋季答辩",
            "slots": [
                {"date": "2026-12-20", "start_time": "08:00", "end_time": "10:00", "max_groups": 1}
            ],
            "room_ids": ["room-1"],
        }
    )
    view.seed.value = "17"
    view.time_limit.value = "25.5"
    api.queue({"id": "activity-1"}, {}, {}, [])
    await view.submit()
    assert created == [("activity-1", 17, 25.5)]
    await view.submit()
    assert len(api.requests) == 4


def test_reloaded_form_fields_remain_editable_after_flet_reconciliation() -> None:
    # Exercise the same keyed-control reconciliation used by a mounted Flet page.
    from flet.controls.base_control import BaseControl
    from flet.controls.object_patch import ObjectPatch

    master = MasterDataView(page(FakePage()), client(RecordingClient()))
    ObjectPatch.from_diff(None, master.root, BaseControl)
    master.resource = "students"
    master.lookups = {"departments": [DEPARTMENT]}
    for _ in range(2):
        master._build_form()
        ObjectPatch.from_diff(master.root, master.root, BaseControl)
    master._select(
        {
            "id": "10",
            "student_number": "0012",
            "name": "学生甲",
            "department_id": DEPARTMENT["id"],
            "grade": "2026",
            "direction_ids": [],
        }
    )
    ObjectPatch.from_diff(master.root, master.root, BaseControl)
    master.form["name"].value = "学生乙"
    assert master.form["name"].value == "学生乙"

    availability = AvailabilityView(page(FakePage()), client(RecordingClient()))
    ObjectPatch.from_diff(None, availability.root, BaseControl)
    availability.kind = "leaves"
    for _ in range(2):
        availability._build_form()
        ObjectPatch.from_diff(availability.root, availability.root, BaseControl)
    availability.form["reason"].value = "课程考试"
    assert availability.form["reason"].value == "课程考试"
