from typing import cast

import flet as ft
import httpx
import pytest

from defense_grouping.client.api_client import ApiClient
from defense_grouping.client.session import MemoryRefreshTokenStore
from defense_grouping.client.views.my_schedule import MyScheduleView
from defense_grouping.client.views.plans import PlansView
from tests.e2e.test_flet_control_flow import FakePage, invoke
from tests.integration.conftest import INTEGRATION_PASSWORD
from tests.integration.test_reschedule_requests import published_assignment


@pytest.mark.asyncio
async def test_registrar_edits_and_teacher_refreshes(master_harness, configured_schedule):
    h = master_harness
    await published_assignment(h, configured_schedule)
    api = ApiClient(
        "http://testserver",
        token_store=MemoryRefreshTokenStore(),
        transport=httpx.ASGITransport(app=h.app),
    )
    ui = FakePage()
    page = cast(ft.Page, ui)
    try:
        session = await api.login("academic-admin", INTEGRATION_PASSWORD)
        session.selected_activity_id = str(configured_schedule.activity_id)
        plans = PlansView(page, api, session)
        await plans.load()
        before = plans.selected_plan
        assert before and before["status"] == "published"
        plans.open_editor(before["groups"][0])
        plans.end.value = "00:00"
        await invoke(plans.adjust_button.on_click)
        assert ui.dialog and plans.end.error
        plans.cancel_edit()
        plans.open_editor(before["groups"][0])
        plans.later()
        wanted = plans.start.value
        await invoke(plans.adjust_button.on_click)
        assert ui.dialog is None and plans.selected_plan["status"] == "draft"
        assert not plans.publish_button.visible
        await invoke(plans.validate_button.on_click)
        assert plans.publish_button.visible
        await invoke(plans.publish_button.on_click)
        await invoke(ui.dialog.actions[-1].on_click)
        assert plans.selected_plan["status"] == "published"
        await api.logout()
        await api.login("teacher-user", INTEGRATION_PASSWORD)
        teacher = MyScheduleView(page, api)
        await teacher.load()
        assert teacher.selected["version_number"] == before["version_number"] + 1
        assert teacher.selected["start_time"][:5] == wanted
        assert not teacher.confirm_button.disabled
        await invoke(teacher.confirm_button.on_click)
        assert teacher.confirm_button.disabled
    finally:
        await api.close()
