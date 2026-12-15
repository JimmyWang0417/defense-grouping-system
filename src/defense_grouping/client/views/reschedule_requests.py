from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.arrangements import badge, group_name
from defense_grouping.client.components.view_state import (
    ViewFeedback,
    bind_api_error,
    person_label,
    set_busy,
    update_control,
)
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import BORDER, INK, MUTED, PRIMARY, TINT, WHITE, panel

STATUS_NAMES = {
    "pending": "待审批",
    "approved": "已批准，待调整发布",
    "rejected": "已驳回",
    "applied": "已调时",
    "superseded": "原方案已失效",
}


def reschedule_status(item: dict[str, Any]) -> str:
    return STATUS_NAMES.get(str(item.get("status")), "—")


def reschedule_times(item: dict[str, Any]) -> list[ft.Control]:
    lines: list[ft.Control] = [
        ft.Row(
            [
                ft.Text(f"原安排    {item['original_slot_label']}", color=MUTED),
                ft.Text(
                    f"期望时间    {item['requested_slot_label']}",
                    color=PRIMARY,
                    weight=ft.FontWeight.W_600,
                ),
            ],
            wrap=True,
            spacing=22,
            run_spacing=8,
        ),
        ft.Text(f"申请原因    {item['reason']}", color=INK, selectable=True),
    ]
    if item.get("review_note"):
        lines.append(ft.Text(f"教务意见    {item['review_note']}", color=INK, selectable=True))
    if item.get("applied_slot_label"):
        lines.append(
            ft.Text(
                f"最终安排    {item['applied_slot_label']}  ·  第 {item['draft_plan_version']} 版",
                color="#087450",
                weight=ft.FontWeight.BOLD,
            )
        )
    return lines


class RescheduleRequestsView:
    def __init__(self, page: ft.Page, client: ApiClient, session: SessionState) -> None:
        self.page = page
        self.client = client
        self.session = session
        self.selected: dict[str, Any] | None = None
        self.feedback = ViewFeedback(key="reschedule.feedback")
        self.items: list[dict[str, Any]] = []
        self.filter = ft.Dropdown(
            label="处理进度",
            value="all",
            options=[
                ft.DropdownOption(key="all", text="全部申请"),
                ft.DropdownOption(key="pending", text="待审批"),
                ft.DropdownOption(key="approved", text="已批准，待发布"),
                ft.DropdownOption(key="closed", text="已处理"),
            ],
            on_select=self.filter_changed,
            width=210,
        )
        self.count = ft.Text("", color=MUTED)
        self.list_host = ft.Column(
            key="reschedule.requests", horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        self.detail_host = ft.Column(
            key="reschedule.detail", horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        self.note = ft.TextField(
            label="审批意见（驳回时必填）", max_length=500, multiline=True, min_lines=2
        )
        self.refresh_button = ft.Button("刷新申请", icon=ft.Icons.REFRESH, on_click=self.load)
        self.approve_button = ft.Button(
            "批准调时",
            icon=ft.Icons.CHECK,
            on_click=self.approve,
            style=ft.ButtonStyle(bgcolor=PRIMARY, color=WHITE),
        )
        self.reject_button = ft.Button(
            "驳回申请",
            icon=ft.Icons.CLOSE,
            on_click=self.reject,
            style=ft.ButtonStyle(color="#AB2B21"),
        )
        self.draft_button = ft.Button(
            "生成或打开调时草稿", icon=ft.Icons.EDIT_CALENDAR, on_click=self.open_draft
        )
        self.root = ft.Column(
            controls=[
                ft.Text("调时审批", size=27, weight=ft.FontWeight.BOLD, color=INK),
                ft.Text(
                    "批准后，请打开调时草稿，核对时间并重新校验。发布新版后，教师才会看到修改。",
                    color=MUTED,
                ),
                ft.Row([self.filter, self.refresh_button, self.count], wrap=True, run_spacing=10),
                self.feedback.control,
                self.list_host,
                self.detail_host,
            ],
            key="reschedule.root",
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=14,
        )

    async def load(self) -> None:
        set_busy((self.refresh_button,), True)
        self.feedback.clear()
        update_control(self.root)
        try:
            items = await self.client.request_list("GET", "/api/v1/reschedule-requests")
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        else:
            self.render_list(items)
        finally:
            set_busy((self.refresh_button,), False)
            update_control(self.root)

    def filter_changed(self) -> None:
        self.note.error = None
        self.feedback.clear()
        self.render_list(self.items)
        update_control(self.root)

    def render_list(self, items: list[dict[str, Any]]) -> None:
        current = self.session.selected_activity_id
        self.items = [i for i in items if not current or str(i.get("activity_id")) == current]
        status = self.filter.value
        filtered = [
            i
            for i in self.items
            if status == "all"
            or i["status"] == status
            or (status == "closed" and i["status"] not in {"pending", "approved"})
        ]
        filtered.sort(key=lambda item: {"pending": 0, "approved": 1}.get(item["status"], 2))
        self.count.value = f"共 {len(filtered)} 条  ·  待审批 {sum(i['status'] == 'pending' for i in self.items)} 条"
        selected_id = (self.selected or {}).get("id")
        selected = next(
            (i for i in filtered if i["id"] == selected_id), filtered[0] if filtered else None
        )
        if not selected or selected["id"] != selected_id:
            self.note.value = ""
            self.note.error = None
        self.list_host.controls = [
            ft.Container(
                ft.Row(
                    [
                        badge(reschedule_status(item), color="#8D4F03", background="#FFF1D8")
                        if item["status"] == "pending"
                        else badge(reschedule_status(item)),
                        ft.Text(
                            person_label(item["requester"]),
                            size=16,
                            weight=ft.FontWeight.W_600,
                            color=INK,
                        ),
                        ft.Text(
                            f"{group_name(item['group_code'])}  ·  {item['activity_name']}",
                            color=MUTED,
                        ),
                        ft.Text(f"希望改至 {item['requested_slot_label']}", color=PRIMARY),
                    ],
                    wrap=True,
                    spacing=19,
                    run_spacing=8,
                ),
                padding=15,
                border_radius=10,
                bgcolor=TINT if item == selected else WHITE,
                border=ft.Border.all(1, PRIMARY if item == selected else BORDER),
                on_click=self._selection_handler(item),
            )
            for item in filtered
        ] or [panel(ft.Text("当前活动没有符合条件的调时申请。", color=MUTED))]
        self.select(selected)

    def _selection_handler(self, item: dict[str, Any]) -> Callable[[], None]:
        def select() -> None:
            self.feedback.clear()
            if self.selected != item:
                self.note.value = ""
                self.note.error = None
            self.selected = item
            self.render_list(self.items)
            update_control(self.root)

        return select

    def select(self, item: dict[str, Any] | None) -> None:
        self.selected = item
        if not item:
            self.detail_host.controls = []
            return
        actions: list[ft.Control] = []
        if item.get("requester_id") == self.session.user_id:
            actions.append(ft.Text("本人提交的申请须由其他教务人员审批。", color=MUTED))
        elif item.get("status") == "pending":
            actions.extend(
                [self.note, ft.Row([self.approve_button, self.reject_button], wrap=True)]
            )
        elif item.get("status") == "approved":
            actions.append(self.draft_button)
        self.detail_host.controls = [
            panel(
                ft.Row(
                    [
                        ft.Text(
                            f"{group_name(item['group_code'])}  ·  第 {item['source_plan_version']} 版",
                            size=19,
                            weight=ft.FontWeight.BOLD,
                            color=INK,
                        ),
                        badge(reschedule_status(item)),
                    ],
                    wrap=True,
                ),
                *reschedule_times(item),
                *actions,
            )
        ]

    async def approve(self) -> None:
        await self._review("approved")

    async def reject(self) -> None:
        await self._review("rejected")

    async def _review(self, decision: str) -> None:
        if self.selected is None:
            return
        if self.approve_button.disabled:
            return
        if decision == "rejected" and not (self.note.value or "").strip():
            self.note.error = "请填写驳回原因，方便教师了解处理结果。"
            update_control(self.root)
            return
        buttons = (self.approve_button, self.reject_button)
        set_busy(buttons, True)
        self.note.error = None
        update_control(self.root)
        try:
            updated = await self.client.request(
                "POST",
                f"/api/v1/reschedule-requests/{self.selected['id']}/review",
                json={"decision": decision, "note": (self.note.value or "").strip()},
            )
        except ApiError as error:
            bind_api_error(error, {"note": self.note}, self.feedback)
        else:
            self.selected = updated
            self.filter.value = "all"
            self.note.value = ""
            await self.load()
            self.feedback.show(f"申请{reschedule_status(updated)}")
        finally:
            set_busy(buttons, False)
            update_control(self.root)

    async def open_draft(self) -> None:
        if self.selected is None:
            return
        set_busy((self.draft_button,), True)
        update_control(self.root)
        try:
            item = await self.client.request(
                "POST", f"/api/v1/reschedule-requests/{self.selected['id']}/draft"
            )
            self.session.selected_activity_id = str(item["activity_id"])
            query = urlencode(
                {
                    "plan": item["draft_plan_id"],
                    "group": item["draft_group_id"],
                    "slot": item["requested_slot_id"] or "",
                }
            )
            await self.page.push_route(f"/plans?{query}")
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        finally:
            set_busy((self.draft_button,), False)
            update_control(self.root)


def reschedule_requests_view(page: ft.Page, client: ApiClient, session: SessionState) -> ft.Control:
    view = RescheduleRequestsView(page, client, session)
    page.run_task(view.load)
    return view.root
