from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import flet as ft
import pytest

from defense_grouping.client.api_client import ApiError
from defense_grouping.client.components.app_shell import app_shell
from defense_grouping.client.components.feedback import format_api_error
from defense_grouping.client.components.view_state import (
    ActivityContext,
    ActivityOption,
    ViewFeedback,
    bind_api_error,
    control_by_key,
)
from defense_grouping.client.main import ClientApplication
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import PRIMARY, TINT, build_theme
from defense_grouping.client.views.audit import AuditView, audit_time, object_label, summary_text
from defense_grouping.client.views.dashboard import DashboardView
from defense_grouping.client.views.login import login_view
from defense_grouping.client.views.scheduling import SchedulingView
from defense_grouping.client.views.system_admin import SystemAdminView


def academic() -> SessionState:
    return SessionState(
        user_id="1", username="教务", roles=frozenset({"academic_admin"}), selected_activity_id="11"
    )


def page():
    return SimpleNamespace(
        route="/plans?plan=10&group=3",
        width=1280,
        push_route=AsyncMock(),
        show_dialog=lambda dialog: setattr(dialog, "visible", True),
    )


@pytest.mark.asyncio
async def test_shell_activity_switch_discards_previous_deep_link_and_resize_keeps_content():
    session = academic()
    browser = page()
    app = ClientApplication(browser, AsyncMock(), session)
    app.activity_context.options = [
        ActivityOption("11", "秋季答辩"),
        ActivityOption("22", "春季答辩"),
    ]
    content = ft.Column([ft.TextField(key="editing", value="保留内容")], scroll=ft.ScrollMode.AUTO)
    shell = app_shell(
        browser,
        session,
        content,
        on_logout=AsyncMock(),
        activity_context=app.activity_context,
        on_activity_change=app._activity_changed,
    )
    selected = control_by_key(shell, "nav.plans")
    assert isinstance(selected, ft.TextButton) and selected.style.bgcolor == TINT
    assert selected.style.side[ft.ControlState.FOCUSED].color == PRIMARY
    assert ft.ControlState.HOVERED in selected.style.overlay_color
    assert control_by_key(shell, "shell.viewport").scroll == ft.ScrollMode.ALWAYS
    assert content.scroll is None
    assert content.horizontal_alignment == ft.CrossAxisAlignment.STRETCH
    assert control_by_key(shell, "shell.navigation").visible
    browser.width = 390
    browser.on_resize()
    assert control_by_key(shell, "shell.menu").visible
    assert not control_by_key(shell, "shell.navigation").visible
    assert control_by_key(shell, "editing").value == "保留内容"
    picker = control_by_key(shell, "shell.activity")
    picker.value = "22"
    await picker.on_select()
    assert session.selected_activity_id == "22"
    browser.push_route.assert_awaited_once_with("/plans")


@pytest.mark.asyncio
async def test_activity_error_is_retryable_and_paging_preserves_selection():
    session = academic()
    client = AsyncMock()
    client.request.side_effect = [
        ApiError("network_error", "服务不可用", "-"),
        {"items": [{"id": str(i + 20), "name": f"活动{i}"} for i in range(100)], "total": 101},
        {"items": [{"id": "11", "name": "12 月答辩"}], "total": 101},
    ]
    context = ActivityContext(session)
    await context.load(client)
    assert context.error == "服务不可用" and not context.loading
    assert session.selected_activity_id == "11"
    retry = AsyncMock()
    root = app_shell(
        page(),
        session,
        ft.Column(),
        on_logout=AsyncMock(),
        activity_context=context,
        on_retry=retry,
    )
    await control_by_key(root, "shell.retry").on_click()
    retry.assert_awaited_once()
    await context.load(client)
    assert context.error is None
    assert context.selected_name == "12 月答辩"
    assert len(context.options) == 101


@pytest.mark.asyncio
async def test_created_activity_selects_its_solver_parameters():
    client = AsyncMock()
    client.request.return_value = {"items": [{"id": "11", "name": "秋季答辩"}]}
    browser = page()
    app = ClientApplication(browser, client, academic())
    await app._activity_created(99, 12.5)
    browser.push_route.assert_awaited_once_with("/scheduling")
    root = app._workflow_content("/scheduling")
    assert control_by_key(root, "scheduling.seed").value == "99"
    assert control_by_key(root, "scheduling.time_limit").value == "12.5"


@pytest.mark.asyncio
async def test_dashboard_uses_published_version_and_scoped_pending_counts():
    session = academic()
    client = AsyncMock()
    client.request_list.side_effect = [
        [
            {"id": "90", "version_number": 4, "status": "draft"},
            {"id": "89", "version_number": 3, "status": "published"},
        ],
        [
            {"activity_id": "11", "status": "pending"},
            {"activity_id": "22", "status": "pending"},
            {"activity_id": "11", "status": "approved"},
        ],
        [],
    ]
    client.request.return_value = {
        "groups": [
            {
                "code": "第二组",
                "slot_label": "2026-12-21 14:00–16:00",
                "room_id": "1",
                "room_name": "汇报楼 102",
                "student_ids": ["4"],
                "teacher_ids": ["7", "8"],
            },
            {
                "code": "第一组",
                "slot_label": "2026-12-21 08:00–10:00",
                "room_id": "1",
                "room_name": "汇报楼 102",
                "student_ids": ["2", "3"],
                "teacher_ids": ["7", "8"],
            },
        ]
    }
    view = DashboardView(session, page(), client, ActivityContext(session))
    await view.load()
    client.request.assert_awaited_once_with("GET", "/api/v1/plans/89")
    assert (
        control_by_key(view.root, "dashboard.group_summary").value
        == "2 组  ·  3 名学生  ·  2 名评委  ·  1 间教室"
    )
    assert control_by_key(view.root, "dashboard.group.0").value == "汇报楼 102   ·   2 名学生"
    assert control_by_key(view.root, "dashboard.published").value == "第 3 版"
    assert control_by_key(view.root, "dashboard.pending").value == "1"
    assert control_by_key(view.root, "dashboard.approved").value == "1"
    assert client.request_list.await_args_list[0].kwargs["params"] == {"summary": "true"}
    assert client.request_list.await_args_list[-1].kwargs["params"] == {"activity_id": "11"}


@pytest.mark.asyncio
async def test_teacher_dashboard_uses_only_personal_schedule_and_history():
    session = SessionState(user_id="2", roles=frozenset({"teacher"}))
    client = AsyncMock()
    client.request_list.side_effect = [
        [
            {
                "group_code": "第一组",
                "date": "2026-12-14",
                "start_time": "08:00:00",
                "end_time": "10:00:00",
                "room_name": "汇报楼 102",
                "confirmation_status": "pending",
            }
        ],
        [{"status": "applied"}, {"status": "approved"}],
    ]
    view = DashboardView(session, page(), client, ActivityContext(session))
    await view.load()
    assert (
        control_by_key(view.root, "dashboard.teacher_summary").value
        == "共 1 场答辩  ·  1 场待确认  ·  1 条调时申请处理中"
    )
    assert all(
        c.args[1].startswith("/api/v1/teacher/") for c in client.request_list.await_args_list
    )


@pytest.mark.asyncio
async def test_resume_polling_does_not_create_a_duplicate_job_and_opens_result():
    client = AsyncMock()
    browser = page()
    view = SchedulingView(browser, client, academic())
    view.time_limit.value = "NaN"
    await view.start()
    assert view.time_limit.error and not client.request.called
    view.time_limit.value = "30"
    client.request.side_effect = [
        {"id": "88", "status": "pending"},
        ApiError("network_error", "网络中断", "-"),
        {"id": "88", "status": "succeeded", "progress": 1, "plan_id": "245"},
    ]
    await view.start()
    assert view.retry_button.visible and view.start_button.disabled
    await view.resume()
    assert not view.start_button.disabled
    assert [c.args[0] for c in client.request.await_args_list] == ["POST", "GET", "GET"]
    assert "245" not in view.feedback.message
    assert view.stage.value == "排组完成"
    await view.open_plan()
    browser.push_route.assert_awaited_once_with("/plans?plan=245")


@pytest.mark.asyncio
async def test_system_role_edit_preserves_other_roles_and_requires_explicit_unlink():
    client = AsyncMock()
    browser = page()
    session = SessionState(user_id="42", roles=frozenset({"system_admin"}))
    view = SystemAdminView(browser, client, session)
    original = {
        "id": "42",
        "username": "管理",
        "is_active": True,
        "roles": [
            {"role": "system_admin", "department_id": None},
            {"role": "teacher", "department_id": "2"},
        ],
        "teacher_number": "00101",
        "teacher_name": "白老师",
    }
    view.select(original)
    assert view.status_button.disabled
    assert not view.teacher_number.visible and not view.bind_button.visible
    view.role.value = "teacher"
    view.department_id.value = "2"
    assert not view._valid_role()
    assert view.assignment.visible
    view.assignment.value = "1"
    view._change_assignment()
    view.department_id.value = "3"
    assert view._role_payload()[0] == original["roles"][0]
    assert view._role_payload()[1]["department_id"] == "3"
    assert original["roles"][1]["department_id"] == "2"
    assert "00101" in view.teacher_info.value
    view.teacher_number.value = ""
    view.ask_bind()
    assert view.teacher_number.error and not client.request.called
    client.request.return_value = {**original, "teacher_number": None, "teacher_name": None}
    await view.bind_teacher(None)
    client.request.assert_awaited_once_with(
        "PUT", "/api/v1/users/42/teacher-profile", json={"employee_number": None}
    )
    assert view.unbind_button.visible is False
    assert view.teacher_number.visible and view.bind_button.visible


@pytest.mark.asyncio
async def test_audit_date_range_includes_local_evening_and_filters_use_real_numbers():
    client = AsyncMock()
    client.request.return_value = {"items": [], "page": 1, "page_size": 20, "total": 0}
    view = AuditView(page(), client)
    view.fields["created_from"].value = "2026-10-10"
    view.fields["created_to"].value = "2026-10-10"
    view.fields["object_id"].value = "123"
    view.fields["actor_id"].value = "45"
    await view.load()
    params = client.request.await_args.kwargs["params"]
    assert params["created_from"] == datetime(2026, 10, 9, 16, tzinfo=UTC).isoformat()
    assert params["created_to"] == "2026-10-10T15:59:59.999999+00:00"
    assert params["object_id"] == "123" and params["actor_id"] == "45"
    assert audit_time("2026-10-10T06:30:00") == "2026-10-10 14:30:00"
    assert (
        object_label({"object_type": "/api/v1/users/{user_id}/teacher-profile"}) == "教师档案关联"
    )
    assert (
        summary_text({"version": 2, "group": "第一组", "time": "09:15–10:15"})
        == "第 2 版 · 第一组 · 09:15–10:15"
    )
    assert build_theme(web=True).button_theme.style.text_style.font_family == "Defense Sans"


@pytest.mark.parametrize(
    "trace", ["690ec830-5044-4c0a-9b14-27719838292f", "690ec83050444c0a9b1427719838292f", "-"]
)
def test_internal_trace_stays_out_of_login_and_form_errors(trace):
    feedback = ViewFeedback()
    error = ApiError("invalid", "请检查工号", trace)
    bind_api_error(error, {}, feedback)
    assert feedback.message == format_api_error(error) == "请检查工号"
    assert error.request_id == trace


def test_login_illustration_collapses_without_resetting_form():
    browser = page()
    login = login_view(browser, AsyncMock(), SessionState(), lambda: None)
    assert control_by_key(login, "entry.artwork").visible
    assert control_by_key(login, "entry.campus").src == "illustrations/campus.png"
    assert not control_by_key(login, "entry.brand").visible
    wordmark = control_by_key(login, "entry.desktop.name")
    assert wordmark.src == "identity/xjtu-name.png"
    assert wordmark.width / wordmark.height == pytest.approx(714 / 181)
    username = control_by_key(login, "login.username")
    assert username.autofocus
    username.value = "账号未提交"
    browser.width = 375
    browser.on_resize()
    assert not control_by_key(login, "entry.artwork").visible
    assert control_by_key(login, "entry.brand").visible
    assert control_by_key(login, "login.username").value == "账号未提交"


@pytest.mark.asyncio
async def test_teacher_shell_displays_service_and_keyboard_navigation():
    browser = page()
    browser.route = "/dashboard"
    shell = app_shell(
        browser, SessionState(roles=frozenset({"teacher"})), ft.Column(), on_logout=AsyncMock()
    )
    assert control_by_key(shell, "shell.service").visible
    assert control_by_key(shell, "shell.university.badge").src == "identity/xjtu-badge.png"
    schedule_button = control_by_key(shell, "nav.my-schedule")
    assert isinstance(schedule_button, ft.TextButton)
    await schedule_button.on_click()
    browser.push_route.assert_awaited_once_with("/my-schedule")


@pytest.mark.parametrize(("flag", "shown"), [(None, False), ("0", False), ("1", True)])
def test_course_badge_is_only_displayed_by_the_demo_launcher(monkeypatch, flag, shown):
    if flag is None:
        monkeypatch.delenv("DEFENSE_DEMO", raising=False)
    else:
        monkeypatch.setenv("DEFENSE_DEMO", flag)
    browser = page()
    login = login_view(browser, AsyncMock(), SessionState(), lambda: None)
    assert control_by_key(login, "entry.desktop.demo").visible is shown
    assert control_by_key(login, "entry.mobile.demo").visible is shown
    shell = app_shell(
        browser, SessionState(roles=frozenset({"teacher"})), ft.Column(), on_logout=AsyncMock()
    )
    assert control_by_key(shell, "shell.demo").visible is shown
    assert control_by_key(shell, "shell.service").value == (
        "软件系统分析与设计综合训练" if shown else "教师服务"
    )
    browser.width = 375
    browser.on_resize()
    assert not control_by_key(shell, "shell.demo").visible
    browser.width = 1440
    browser.on_resize()
    assert control_by_key(shell, "shell.demo").visible is shown


@pytest.mark.asyncio
@pytest.mark.parametrize(("path", "code"), [("/system", 403), ("/not-here", 404)])
async def test_teacher_error_page_retains_only_authorized_navigation(path, code):
    browser = page()
    browser.route = path
    client = AsyncMock()
    app = ClientApplication(
        browser, client, SessionState(user_id="2", roles=frozenset({"teacher"}))
    )
    view = app._protected_view(path)
    assert control_by_key(view, f"status.{code}").visible
    assert control_by_key(view, "nav.my-schedule").visible
    with pytest.raises(KeyError):
        control_by_key(view, "nav.system")
    client.request.assert_not_called()
    browser.push_route.assert_not_awaited()
    await control_by_key(view, "status.return").on_click()
    browser.push_route.assert_awaited_once_with("/dashboard")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("uid", "pending", "expected"),
    [(None, False, "/login"), ("3", True, "/change-password"), ("3", False, "/login")],
)
async def test_unknown_path_recovers_even_without_a_dashboard_role(uid, pending, expected):
    browser = page()
    browser.route = "/unknown"
    client = AsyncMock()
    session = SessionState(user_id=uid, must_change_password=pending)
    app = ClientApplication(browser, client, session)
    view = app._not_found()
    assert control_by_key(view, "status.404").visible
    with pytest.raises(KeyError):
        control_by_key(view, "shell.navigation")
    browser.push_route.assert_not_awaited()
    await control_by_key(view, "status.return").on_click()
    browser.push_route.assert_awaited_once_with(expected)
    if uid and not pending:
        client.logout.assert_awaited_once()
        assert not session.authenticated
    else:
        client.logout.assert_not_awaited()


@pytest.mark.asyncio
async def test_roleless_account_can_exit_without_a_dashboard_redirect_loop():
    browser = page()
    browser.route = "/dashboard"
    session = SessionState(user_id="4")
    app = ClientApplication(browser, AsyncMock(), session)
    view = app._protected_view(browser.route)
    assert control_by_key(view, "status.403").visible
    browser.push_route.assert_not_awaited()
    await control_by_key(view, "status.return").on_click()
    browser.push_route.assert_awaited_once_with("/login")
    assert not session.authenticated
