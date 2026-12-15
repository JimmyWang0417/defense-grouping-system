from __future__ import annotations

import httpx

from defense_grouping.client.api_client import ApiClient
from defense_grouping.client.session import MemoryRefreshTokenStore
from defense_grouping.client.views.activity_wizard import ActivityWizardView
from defense_grouping.client.views.availability import AvailabilityView
from defense_grouping.client.views.imports import ImportsView
from defense_grouping.client.views.master_data import MasterDataView
from tests.client.test_interactive_views import FakePage, page
from tests.integration.conftest import INTEGRATION_PASSWORD


async def test_data_entry_controllers_with_real_scoped_api(
    master_harness, configured_schedule
) -> None:
    api = ApiClient(
        "http://testserver",
        token_store=MemoryRefreshTokenStore(),
        transport=httpx.ASGITransport(app=master_harness.app),
    )
    root = page(FakePage())
    try:
        session = await api.login("academic-admin", INTEGRATION_PASSWORD)
        master = MasterDataView(root, api, session)
        master.resource_picker.value = "students"
        await master.switch_resource()
        assert len(master.state.rows) == 2
        assert master.form["department_id"].value == str(master_harness.department_id)
        assert master._cell(master.state.rows[0], "major_id") == "排组软件工程"
        master._select(master.state.rows[0])
        master.form["name"].value = "学生甲"
        await master.update()
        assert not master.feedback.error
        assert master.state.rows[0]["name"] == "学生甲"

        imports = ImportsView(root, api)
        await imports.load_departments()
        assert imports.department_id.value == str(master_harness.department_id)

        availability = AvailabilityView(root, api)
        await availability.load()
        availability.form["person_id"].value = "排组教师一"
        await availability.find_person()
        assert len(availability.matches.controls) == 1
        availability.matches.controls[0].on_click()
        assert availability.form["person_id"].value == "SCHED-T001"
        availability.form["starts_at"].value = "2026-12-21 10:30"
        availability.form["ends_at"].value = "2026-12-21 12:00"
        await availability.create()
        assert not availability.feedback.error
        assert availability._cell(availability.state.rows[0], "starts_at") == "2026-12-21 10:30"
        assert availability.state.rows[0]["person_name"] == "排组教师一"

        wizard = ActivityWizardView(root, api, session)
        await wizard.load_rooms()
        assert len(wizard.room_list.controls) == 2
        wizard.name.value = "冬季答辩"
        wizard.next()
        wizard.next()
        wizard.slot_date.value = "2026-12-21"
        wizard.slot_start.value = "13:30"
        wizard.slot_end.value = "15:30"
        wizard.add_slot()
        wizard.next()
        wizard.state.values["room_ids"] = [str(configured_schedule.room_ids[0])]
        wizard.next()
        assert wizard.state.current_step == 4
        await wizard.submit()
        assert wizard.complete and not wizard.feedback.error
        assert session.selected_activity_id != str(configured_schedule.activity_id)
        slots = await api.request_list(
            "GET", f"/api/v1/activities/{session.selected_activity_id}/slots"
        )
        assert len(slots) == 1 and slots[0]["start_time"].startswith("13:30")
    finally:
        await api.close()
