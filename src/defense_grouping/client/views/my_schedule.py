from __future__ import annotations

from builtins import list as List
from collections.abc import Callable
from typing import Any

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.arrangements import (
    badge,
    date_title,
    group_name,
    location,
    people_row,
    roster,
    timetable_card,
)
from defense_grouping.client.components.scrolling import dialog_body
from defense_grouping.client.components.view_state import (
    ViewFeedback,
    bind_api_error,
    set_busy,
    update_control,
)
from defense_grouping.client.theme import INK, MUTED, PRIMARY, WHITE, panel
from defense_grouping.client.views.reschedule_requests import reschedule_status, reschedule_times


class MyScheduleWorkflow:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    async def list(self) -> List[dict[str, Any]]:
        return await self.client.request_list("GET", "/api/v1/teacher/schedule")

    async def confirm(self, panel_assignment_id: str) -> dict[str, Any]:
        return await self.client.request(
            "POST", f"/api/v1/teacher/assignments/{panel_assignment_id}/confirm"
        )

    async def reschedule_options(self, assignment_id: str) -> List[dict[str, Any]]:
        return await self.client.request_list(
            "GET", f"/api/v1/teacher/assignments/{assignment_id}/reschedule-options"
        )

    async def request_reschedule(
        self, assignment_id: str, slot_id: str, reason: str
    ) -> dict[str, Any]:
        return await self.client.request(
            "POST",
            f"/api/v1/teacher/assignments/{assignment_id}/reschedule-requests",
            json={"requested_slot_id": slot_id, "reason": reason},
        )

    async def reschedule_requests(self) -> List[dict[str, Any]]:
        return await self.client.request_list("GET", "/api/v1/teacher/reschedule-requests")


class MyScheduleView:
    def __init__(self, page: ft.Page, client: ApiClient) -> None:
        self.page = page
        self.workflow = MyScheduleWorkflow(client)
        self.rows: list[dict[str, Any]] = []
        self.selected: dict[str, Any] | None = None
        self.feedback = ViewFeedback(key="schedule.feedback")
        self.history_feedback = ViewFeedback(key="schedule.reschedule.history_feedback")
        self.history: list[dict[str, Any]] = []
        self.busy = False
        self.table_host = ft.Column(
            key="schedule.table", horizontal_alignment=ft.CrossAxisAlignment.STRETCH, spacing=14
        )
        self.history_host = ft.Column(
            key="schedule.reschedule.history", horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        self.refresh_button = ft.Button(
            "刷新", icon=ft.Icons.REFRESH, key="schedule.refresh", on_click=self.load
        )
        self.confirm_button = ft.Button(
            "确认收到安排",
            icon=ft.Icons.CHECK_CIRCLE,
            disabled=True,
            key="schedule.confirm",
            on_click=self.confirm,
            style=ft.ButtonStyle(bgcolor=PRIMARY, color=WHITE),
        )
        self.request_button = ft.Button(
            "申请调时",
            icon=ft.Icons.EDIT_CALENDAR,
            disabled=True,
            key="schedule.reschedule",
            on_click=self.ask_reschedule,
        )
        self.root = ft.Column(
            controls=[
                ft.Row(
                    [
                        ft.Text("我的答辩安排", size=27, weight=ft.FontWeight.BOLD, color=INK),
                        self.refresh_button,
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    wrap=True,
                ),
                ft.Text("请核对时间、地点和学生名单。如有冲突，可向教务申请调整。", color=MUTED),
                self.feedback.control,
                self.table_host,
                ft.Text("我的调时申请", size=20, weight=ft.FontWeight.BOLD, color=INK),
                self.history_feedback.control,
                self.history_host,
            ],
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=14,
            key="schedule.root",
        )
        self._render_rows()

    def _select_handler(self, row: dict[str, Any]) -> Callable[[], None]:
        return lambda: self.select(row)

    def select(self, assignment: dict[str, Any]) -> None:
        if self.busy:
            return
        self.selected = assignment
        self.feedback.clear()
        self._render_rows()
        update_control(self.root)

    def _has_open_request(self, row: dict[str, Any]) -> bool:
        return any(
            item["status"] in {"pending", "approved"}
            and item.get("activity_id") == row.get("activity_id")
            and item.get("source_plan_version") == row.get("version_number")
            and item.get("group_code") == row.get("group_code")
            for item in self.history
        )

    def _render_rows(self) -> None:
        self.confirm_button.disabled = (
            self.busy or not self.selected or self.selected.get("confirmation_status") != "pending"
        )
        self.request_button.disabled = (
            self.busy or not self.selected or self._has_open_request(self.selected)
        )
        self.table_host.controls = [self._card(row) for row in self.rows] or [
            panel(
                ft.Text("暂时没有已发布的安排", size=18, weight=ft.FontWeight.W_600, color=INK),
                ft.Text("教务发布方案后，您的答辩时间和学生名单会显示在这里。", color=MUTED),
            )
        ]

    def _card(self, row: dict[str, Any]) -> ft.Control:
        active = self.selected is not None and self.selected.get("panel_assignment_id") == row.get(
            "panel_assignment_id"
        )
        pending = row.get("confirmation_status") == "pending"
        waiting = self._has_open_request(row)
        students = row.get("students", [])
        controls: list[ft.Control] = [
            ft.Row(
                [
                    ft.Text(
                        group_name(row.get("group_code")),
                        size=21,
                        weight=ft.FontWeight.BOLD,
                        color=INK,
                    ),
                    location(row.get("room_name") or "教室待定"),
                    badge("待确认", color="#935211", background="#FFF3DC")
                    if pending
                    else badge("已确认", color="#087450", background="#E2F6ED"),
                ],
                wrap=True,
                spacing=14,
                run_spacing=6,
            ),
            people_row("同组教师", row.get("fellow_teachers", [])),
            roster(f"答辩学生  ·  {len(students)} 人", students),
        ]
        if row.get("exception_marker"):
            controls.append(ft.Text("本方案包含经审批的例外安排。", color=MUTED))
        if active:
            actions: list[ft.Control] = []
            if pending:
                actions.append(self.confirm_button)
            if waiting:
                actions.append(ft.Text("调时申请处理中，请按当前已发布的时间准备。", color=PRIMARY))
            else:
                actions.append(self.request_button)
            controls.append(ft.Row(actions, wrap=True))
        else:
            controls.append(ft.Button("处理此安排", on_click=self._select_handler(row)))
        return ft.Column(
            [
                ft.Row(
                    [
                        ft.Icon(ft.Icons.CALENDAR_TODAY_OUTLINED, size=19, color=PRIMARY),
                        ft.Text(
                            date_title(str(row.get("date", ""))),
                            size=17,
                            weight=ft.FontWeight.W_600,
                            color=INK,
                        ),
                        ft.Text(
                            f"{row.get('activity_name', '')}  ·  第 {row.get('version_number', '—')} 版",
                            color=MUTED,
                            size=15,
                        ),
                    ],
                    spacing=13,
                    wrap=True,
                    run_spacing=5,
                ),
                timetable_card(
                    str(row.get("start_time", ""))[:5], str(row.get("end_time", ""))[:5], controls
                ),
            ],
            spacing=12,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    async def load(self) -> None:
        if self.busy:
            return
        self.busy = True
        self.refresh_button.disabled = True
        self.feedback.clear()
        update_control(self.root)
        selected_id = (self.selected or {}).get("panel_assignment_id")
        try:
            self.rows = await self.workflow.list()
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        else:
            self.selected = next(
                (r for r in self.rows if r["panel_assignment_id"] == selected_id),
                self.rows[0] if self.rows else None,
            )
            await self.load_history()
        finally:
            self.busy = False
            self.refresh_button.disabled = False
            self._render_rows()
            update_control(self.root)

    async def confirm(self) -> None:
        if self.selected is None or self.confirm_button.disabled or self.busy:
            return
        assignment = self.selected
        self.busy = True
        set_busy((self.confirm_button, self.request_button, self.refresh_button), True)
        update_control(self.root)
        try:
            result = await self.workflow.confirm(str(assignment["panel_assignment_id"]))
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        else:
            assignment["confirmation_status"] = result.get("status", "confirmed")
            self.feedback.show(f"已确认收到{group_name(assignment.get('group_code'))}的答辩安排。")
        finally:
            self.busy = False
            self.refresh_button.disabled = False
            self._render_rows()
            update_control(self.root)

    async def load_history(self) -> None:
        self.history_feedback.clear()
        try:
            self.history = await self.workflow.reschedule_requests()
        except ApiError as error:
            bind_api_error(error, {}, self.history_feedback)
        else:
            self.history_host.controls = [
                panel(
                    ft.Row(
                        [
                            ft.Text(
                                f"{item['activity_name']} · {group_name(item['group_code'])}",
                                weight=ft.FontWeight.BOLD,
                                color=INK,
                                size=16,
                            ),
                            badge(reschedule_status(item)),
                        ],
                        wrap=True,
                    ),
                    *reschedule_times(item),
                )
                for item in self.history
            ] or [
                panel(
                    ft.Text("还没有调时申请。提交后可在这里查看审批结果和最终时段。", color=MUTED)
                )
            ]
            self._render_rows()

    async def ask_reschedule(self) -> None:
        if self.selected is None or self.request_button.disabled or self.busy:
            return
        assignment_id = str(self.selected["panel_assignment_id"])
        self.request_button.disabled = True
        update_control(self.root)
        try:
            options = await self.workflow.reschedule_options(assignment_id)
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
            update_control(self.root)
            return
        finally:
            self.request_button.disabled = False
            update_control(self.root)
        if not options:
            self.feedback.show("当前活动还没有其他时段，请联系教务添加候选时段。", error=True)
            update_control(self.root)
            return
        slot = ft.Dropdown(
            label="期望时段",
            options=[
                ft.DropdownOption(key=option["id"], text=option["label"]) for option in options
            ],
            width=440,
        )
        reason = ft.TextField(
            label="申请原因", width=440, multiline=True, min_lines=2, max_length=500
        )
        feedback = ViewFeedback()

        async def submit() -> None:
            if submit_button.disabled:
                return
            if not slot.value or not (reason.value or "").strip():
                feedback.show("请选择期望时段并填写申请原因", error=True)
                update_control(form)
                return
            set_busy((submit_button,), True)
            update_control(dialog)
            try:
                await self.workflow.request_reschedule(
                    assignment_id, slot.value, reason.value.strip()
                )
            except ApiError as error:
                bind_api_error(error, {"requested_slot_id": slot, "reason": reason}, feedback)
                set_busy((submit_button,), False)
                update_control(dialog)
            else:
                self.page.pop_dialog()
                self.feedback.show("申请已提交，等待教务审批。当前答辩时间保持有效。")
                await self.load_history()
                update_control(self.root)

        form = ft.Column(
            [
                ft.Text(
                    f"{group_name(self.selected.get('group_code'))}    {self.selected.get('date', '')}    {str(self.selected.get('start_time', ''))[:5]}–{str(self.selected.get('end_time', ''))[:5]}",
                    weight=ft.FontWeight.W_600,
                    color=INK,
                ),
                ft.Text("教务审批并发布新版前，原安排仍然有效。", color=MUTED),
                slot,
                reason,
                feedback.control,
            ],
            tight=True,
            spacing=15,
        )
        submit_button = ft.Button(
            "提交调时申请", on_click=submit, style=ft.ButtonStyle(bgcolor=PRIMARY, color=WHITE)
        )
        dialog = ft.AlertDialog(
            modal=True,
            inset_padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            title="申请调时",
            content=dialog_body(form, width=460),
            actions=[ft.Button("取消", on_click=self.page.pop_dialog), submit_button],
        )
        self.page.show_dialog(dialog)


def my_schedule_view(page: ft.Page, client: ApiClient) -> ft.Control:
    view = MyScheduleView(page, client)
    page.run_task(view.load)
    return view.root
