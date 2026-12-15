from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import flet as ft
import pytest

from defense_grouping.client.components.app_shell import app_shell
from defense_grouping.client.components.scrolling import dialog_body
from defense_grouping.client.components.view_state import control_by_key
from defense_grouping.client.views.imports import ImportsView
from defense_grouping.client.views.plan_workbook import PlanWorkbookDialog
from tests.client.test_interactive_views import (
    FakePage,
    RecordingClient,
    academic_session,
    client,
    page,
)


@pytest.mark.asyncio
async def test_two_independent_scrollbars_and_fallback_navigation():
    browser = SimpleNamespace(route="/plans", width=1030, height=440)
    shell = app_shell(browser, academic_session(), ft.Column(), on_logout=AsyncMock())
    body = control_by_key(shell, "shell.viewport")
    navigation = control_by_key(shell, "shell.navigation.scroll")
    assert navigation.scroll == body.scroll == ft.ScrollMode.ALWAYS
    content = body.controls[0]
    content.on_size_change(SimpleNamespace(control=content, height=610))
    body.on_size_change(SimpleNamespace(control=body, height=370))
    assert control_by_key(shell, "shell.jumps").visible
    with patch.object(ft.Column, "scroll_to", new_callable=AsyncMock) as scroll:
        await control_by_key(shell, "shell.bottom").on_click()
        await control_by_key(shell, "shell.top").on_click()
        assert [c.kwargs["offset"] for c in scroll.await_args_list] == [-1, 0]
    content.on_size_change(SimpleNamespace(control=content, height=160))
    assert not control_by_key(shell, "shell.jumps").visible


def test_form_height_can_shrink_without_losing_scroll_on_expansion():
    dialog = dialog_body(ft.Column(), width=530)
    view = dialog.content
    assert view.scroll == ft.ScrollMode.ALWAYS
    for height in [170, 980.5, 94]:
        view.controls[0].on_size_change(SimpleNamespace(height=height))
        assert height <= dialog.height < height + 1


@pytest.mark.asyncio
async def test_plan_excel_uses_the_previewed_file_and_rejects_previous_file_after_bad_input():
    fake = FakePage()
    api = RecordingClient()
    cb = AsyncMock()
    picker = SimpleNamespace(
        pick_files=AsyncMock(
            side_effect=[
                [SimpleNamespace(name="可行.xlsx", bytes=b"valid")],
                [SimpleNamespace(name="冲突.xlsx", bytes=b"conflict")],
                [SimpleNamespace(name="修正.xlsx", bytes=b"repaired")],
            ]
        )
    )
    dialog = PlanWorkbookDialog(
        page(fake), client(api), picker, {"id": "69", "version_number": 2}, cb
    )
    api.queue(
        {"changes": ["时间"]},
        {"changes": ["时间"], "issues": ["教室已占用"]},
        {"changes": ["10:30"]},
        {"draft_id": "78", "version_number": 3, "changes": ["10:30"]},
    )
    await dialog.choose_file()
    assert not dialog.confirm.disabled
    await dialog.choose_file()
    await dialog.create_draft()
    assert dialog.confirm.disabled and len(api.requests) == 2 and not fake.dialog_closed
    await dialog.choose_file()
    await dialog.create_draft()
    cb.assert_awaited_once_with("78", 3)
    assert fake.dialog_closed and api.requests[-1].path == "/api/v1/plans/69/excel/confirm"
    assert api.requests[-1].kwargs["files"] == api.requests[-2].kwargs["files"]
    assert api.requests[-1].kwargs["files"]["file"][1] == b"repaired"


@pytest.mark.asyncio
async def test_download_existing_data_and_edit_plan_have_distinct_destinations():
    fake = FakePage()
    fake.push_route = AsyncMock()
    api = RecordingClient()
    api.byte_responses.append(b"file")
    view = ImportsView(page(fake), client(api))
    view.department_id.value = "101"
    view.file_picker = SimpleNamespace(save_file=AsyncMock(return_value="修改学生.xlsx"))
    await view.save_records()
    assert api.requests[-1].path == "/api/v1/imports/records/student"
    assert api.requests[-1].kwargs["params"] == {"department_id": "101"}
    await view.go_to_plans()
    fake.push_route.assert_awaited_once_with("/plans?excel=1")
