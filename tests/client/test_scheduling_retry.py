from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from defense_grouping.client.session import SessionState
from defense_grouping.client.views.scheduling import SchedulingView


def schedule_view(client: AsyncMock) -> SchedulingView:
    return SchedulingView(
        AsyncMock(),
        client,
        SessionState(user_id="5", roles=frozenset({"academic_admin"}), selected_activity_id="12"),
    )


async def test_correcting_invalid_options_does_not_disable_or_replace_text_fields() -> None:
    client = AsyncMock()
    view = schedule_view(client)
    view.time_limit.value = "601"
    view.seed.value = "?"
    await view.start()
    assert view.seed.error and view.time_limit.error
    client.request.assert_not_called()

    # Editing one field must not clear warnings on the other field.
    view.time_limit.value = "60"
    view.time_limit.on_change(SimpleNamespace(control=view.time_limit))
    assert not view.time_limit.error and view.seed.error
    view.seed.value = "11"
    view.seed.on_change(SimpleNamespace(control=view.seed))
    assert not view.seed.error

    async def send(method, path, **kwargs):
        assert view.start_button.disabled
        assert view.time_limit.read_only and not view.time_limit.disabled
        assert view.seed.read_only and not view.seed.disabled
        if method == "POST":
            assert kwargs["json"] == {"seed": 11, "time_limit_seconds": 60.0}
            return {"id": "1", "status": "pending"}
        return {"id": "1", "status": "succeeded", "progress": 1, "plan_id": "100"}

    client.request.side_effect = send
    await view.start()
    assert not view.start_button.disabled and not view.time_limit.read_only
    assert not view.seed.read_only
    assert view.plan_id == "100" and view.open_button.visible


async def test_retry_replaces_capacity_diagnostic_with_current_result() -> None:
    client = AsyncMock()
    view = schedule_view(client)
    message = "时段、教室或容量不足以安排全部学生"
    client.request.side_effect = [
        {"id": "11", "status": "pending"},
        {"id": "11", "status": "failed", "progress": 1, "error_message": message},
        {"id": "12", "status": "pending"},
        {"id": "12", "status": "succeeded", "progress": 1, "plan_id": "101"},
    ]
    await view.start()
    assert view.diagnostics.visible and message in view.diagnostics.controls[0].value
    assert not view.open_button.visible and not view.start_button.disabled
    assert not view.seed.read_only and not view.time_limit.read_only

    await view.start()
    assert not view.diagnostics.visible and not view.diagnostics.controls
    assert view.stage.value == "排组完成" and view.open_button.visible
    assert view.plan_id == "101" and not view.feedback.error
    assert [call.args[0] for call in client.request.await_args_list] == ["POST", "GET"] * 2


async def test_immediately_complete_submission_retains_result_without_repolling() -> None:
    client = AsyncMock()
    client.request.return_value = {
        "id": "2",
        "status": "succeeded",
        "progress": 1,
        "plan_id": "103",
    }
    view = schedule_view(client)
    await view.start()
    assert client.request.await_count == 1
    assert view.stage.value == "排组完成" and view.progress.value == 1
    assert view.open_button.visible and view.plan_id == "103"
    assert not view.start_button.disabled and view.cancel_button.disabled
