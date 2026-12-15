from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.arrangements import (
    badge,
    date_title,
    group_name,
    location,
    roster,
    timetable_card,
)
from defense_grouping.client.components.scrolling import dialog_body, reveal_top
from defense_grouping.client.components.view_state import (
    ViewFeedback,
    bind_api_error,
    people_label,
    split_values,
    update_control,
)
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import BORDER, INK, MUTED, PRIMARY, panel
from defense_grouping.client.views.plan_workbook import PlanWorkbookDialog


def summarize_comparison(comparison: dict[str, Any]) -> dict[str, int | float]:
    return {
        "student_moves": len(comparison.get("student_moves", [])),
        "teacher_changes": len(comparison.get("teacher_changes", [])),
        "resource_changes": len(comparison.get("resource_changes", [])),
        "score_deltas": len(comparison.get("objective_deltas", {})),
        "exception_use_delta": int(comparison.get("exception_use_delta", 0)),
    }


class PlanWorkflow:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    async def list(self, activity_id: str) -> list[dict[str, Any]]:
        return await self.client.request_list(
            "GET", f"/api/v1/activities/{activity_id}/plans", params={"summary": True}
        )

    async def detail(self, plan_id: str) -> dict[str, Any]:
        return await self.client.request("GET", f"/api/v1/plans/{plan_id}")

    async def copy(self, plan_id: str) -> dict[str, Any]:
        return await self.client.request("POST", f"/api/v1/plans/{plan_id}/copy")

    async def compare(self, left_id: str, right_id: str) -> dict[str, Any]:
        return await self.client.request("GET", f"/api/v1/plans/{left_id}/compare/{right_id}")

    async def adjust_group(
        self, plan_id: str, group_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return await self.client.request(
            "PATCH", f"/api/v1/plans/{plan_id}/groups/{group_id}", json=payload
        )

    async def validate(self, plan_id: str) -> dict[str, Any]:
        return await self.client.request("POST", f"/api/v1/plans/{plan_id}/validate")

    async def publish(self, plan_id: str) -> dict[str, Any]:
        return await self.client.request("POST", f"/api/v1/plans/{plan_id}/publish")

    async def withdraw(self, plan_id: str) -> dict[str, Any]:
        return await self.client.request("POST", f"/api/v1/plans/{plan_id}/withdraw")

    async def export(self, plan_id: str) -> bytes:
        return await self.client.request_bytes("GET", f"/api/v1/plans/{plan_id}/export")


PLAN_STATES = {
    "draft": ("草稿", "保存调整后请重新校验，通过后才能发布。"),
    "ready": ("待发布", "校验已通过。继续调整会让本版本回到草稿状态。"),
    "published": ("已发布", "教师正在查看此版。调整时会另存为草稿，发布新版后才会生效。"),
    "archived": ("已归档", "此版本仅供查阅。可以与其他版本对比，或复制为新草稿。"),
    "validating": ("校验中", "正在检查答辩安排。"),
}
CONSTRAINTS = {
    "advisor_conflict": "导师回避",
    "course_conflict": "课表冲突",
    "leave_conflict": "请假冲突",
    "workload_limit": "教师工作量",
}


def version_label(plan: dict[str, Any]) -> str:
    label = PLAN_STATES.get(str(plan.get("status")), ("未知状态", ""))[0]
    return f"第 {plan.get('version_number', '—')} 版  ·  {label}"


class PlansView:
    def __init__(
        self, page: ft.Page, client: ApiClient, session: SessionState, *, route: str = ""
    ) -> None:
        self.page = page
        self.session = session
        self.workflow = PlanWorkflow(client)
        self.file_picker = ft.FilePicker()
        self.plans: list[dict[str, Any]] = []
        self.selected_plan: dict[str, Any] | None = None
        self.selected_group: dict[str, Any] | None = None
        self.activity_id = session.selected_activity_id
        self.query = parse_qs(urlsplit(route).query)
        self.busy = False
        self.feedback = ViewFeedback(key="plans.feedback")
        self.plan_picker = ft.Dropdown(
            label="方案版本", key="plans.plan", width=240, on_select=self.select_plan_from_picker
        )
        self.load_button = ft.Button(
            "刷新", icon=ft.Icons.REFRESH, key="plans.load", on_click=self.load
        )
        self.copy_button = ft.Button(
            "复制为草稿", icon=ft.Icons.CONTENT_COPY, key="plans.copy", on_click=self.copy
        )
        self.validate_button = ft.Button(
            "重新校验", icon=ft.Icons.RULE, key="plans.validate", on_click=self.validate
        )
        self.publish_button = ft.Button(
            "发布方案",
            icon=ft.Icons.PUBLISH,
            key="plans.publish",
            on_click=self.ask_publish,
            style=ft.ButtonStyle(bgcolor=PRIMARY, color="#FFFFFF"),
        )
        self.withdraw_button = ft.Button(
            "撤回发布",
            icon=ft.Icons.UNPUBLISHED,
            key="plans.withdraw",
            on_click=self.ask_withdraw,
            style=ft.ButtonStyle(color="#B42318"),
        )
        self.export_button = ft.Button(
            "导出 Excel", icon=ft.Icons.DOWNLOAD, key="plans.export", on_click=self.export
        )
        self.excel_button = ft.Button(
            "上传修改版",
            icon=ft.Icons.UPLOAD_FILE,
            key="plans.excel",
            on_click=self.edit_excel,
            tooltip="上传改好的方案 Excel，先预检，再另存为草稿",
        )
        self.status_text = ft.Text(
            "正在读取方案…" if self.activity_id else "请先在顶部选择答辩活动。",
            color=MUTED,
            key="plans.status",
        )
        self.metrics = ft.ResponsiveRow(spacing=12, run_spacing=10)
        self.detail_host = ft.Column(
            spacing=14, key="plans.detail", horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        self.search = ft.TextField(
            label="查找答辩安排",
            hint_text="输入组号、姓名、学号、工号或教室",
            prefix_icon=ft.Icons.SEARCH,
            on_change=self._filter,
            key="plans.search",
            dense=True,
        )
        self.other_plan_id = ft.Dropdown(label="对比版本", width=240, key="plans.compare_id")
        self.compare_button = ft.Button(
            "查看差异", icon=ft.Icons.COMPARE_ARROWS, key="plans.compare", on_click=self.compare
        )
        self.comparison_host = ft.Column(key="plans.comparison")
        self.comparison_panel = panel(
            ft.Row([self.other_plan_id, self.compare_button], wrap=True), self.comparison_host
        )
        self.actions = ft.Row(
            [
                self.plan_picker,
                self.load_button,
                self.validate_button,
                self.publish_button,
                self.export_button,
                self.excel_button,
                self.copy_button,
                self.withdraw_button,
            ],
            wrap=True,
            run_spacing=12,
        )
        self.search.col = {"xs": 12, "md": 5}
        self.status_text.col = {"xs": 12, "md": 7}
        self.search.filled = True
        self.search.fill_color = "#FFFFFF"
        self.filter_bar = ft.ResponsiveRow(
            [self.status_text, self.search],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            run_spacing=10,
        )
        self.root = ft.Column(
            [
                ft.Text("方案管理", size=27, weight=ft.FontWeight.BOLD, color=INK),
                self.actions,
                self.metrics,
                self.feedback.control,
                self.filter_bar,
                self.detail_host,
                self.comparison_panel,
            ],
            key="plans.root",
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=14,
        )
        self.dialog: ft.AlertDialog | None = None
        self.edit_feedback = ViewFeedback(key="plans.edit.feedback")
        self.slot_picker = ft.Dropdown(
            label="选用标准时段", width=568, key="plans.adjust.slot", on_select=self.use_slot
        )
        self.room_picker = ft.Dropdown(label="答辩教室", width=568, key="plans.adjust.room")
        self.day = ft.TextField(
            label="答辩日期",
            hint_text="YYYY-MM-DD",
            key="plans.adjust.date",
            col={"xs": 12, "sm": 5},
        )
        self.start = ft.TextField(
            label="开始时间", hint_text="08:15", key="plans.adjust.start", col={"xs": 6, "sm": 3}
        )
        self.end = ft.TextField(
            label="结束时间", hint_text="10:15", key="plans.adjust.end", col={"xs": 6, "sm": 4}
        )
        for time_field in (self.day, self.start, self.end):
            time_field.on_change = self.clear_slot
        self.note = ft.TextField(label="调整说明（选填）", key="plans.adjust.note", max_length=500)
        self.adjust_fields = {
            "teacher_ids": ft.TextField(label="评委工号，用逗号分隔", key="plans.adjust.teachers"),
            "chair_id": ft.TextField(label="组长工号", key="plans.adjust.chair"),
        }
        self.outgoing = ft.Dropdown(
            label="本组换出学生", width=520, editable=True, enable_filter=True, key="plans.swap.out"
        )
        self.incoming = ft.Dropdown(
            label="从其他组换入的学生",
            width=520,
            editable=True,
            enable_filter=True,
            key="plans.swap.in",
        )
        self.adjust_button = ft.Button(
            "保存调整",
            icon=ft.Icons.SAVE,
            key="plans.adjust",
            on_click=self.adjust_group,
            style=ft.ButtonStyle(bgcolor=PRIMARY, color="#FFFFFF"),
        )
        self._sync_actions()

    def _sync_actions(self) -> None:
        status = (self.selected_plan or {}).get("status")
        self.actions.disabled = self.busy
        self.detail_host.disabled = self.busy
        self.comparison_panel.disabled = self.busy
        self.load_button.disabled = not self.activity_id
        self.plan_picker.disabled = not self.plans
        self.validate_button.visible = status in ("draft", "ready")
        self.publish_button.visible = status == "ready"
        self.withdraw_button.visible = self.export_button.visible = status == "published"
        self.excel_button.visible = status == "published"
        self.copy_button.visible = status in ("published", "archived", "ready", "draft")
        self.comparison_panel.visible = len(self.plans) > 1 and bool(self.selected_plan)
        self.metrics.visible = self.search.visible = bool(self.selected_plan)

    def _busy(self, state: bool) -> None:
        self.busy = state
        self._sync_actions()
        update_control(self.root)

    def _refresh_plan_picker(self) -> None:
        self.plan_picker.options = [
            ft.DropdownOption(key=str(p["id"]), text=version_label(p)) for p in self.plans
        ]
        self.other_plan_id.options = [
            ft.DropdownOption(key=str(p["id"]), text=version_label(p))
            for p in self.plans
            if str(p["id"]) != self.plan_picker.value
        ]
        source = (self.selected_plan or {}).get("source_plan_id")
        others = [str(opt.key) for opt in self.other_plan_id.options]
        self.other_plan_id.value = source if source in others else (others[0] if others else None)

    async def load(self) -> None:
        if not self.activity_id or self.busy:
            return
        self._busy(True)
        self.feedback.clear()
        try:
            self.plans = await self.workflow.list(self.activity_id)
            ids = [str(item["id"]) for item in self.plans]
            target = self.query.get("plan", [self.plan_picker.value])[0]
            if not ids:
                self.selected_plan = None
                self.plan_picker.value = None
                self._refresh_plan_picker()
                self.status_text.value = "当前活动暂无方案，请先到「自动排组」生成第一版。"
                self.detail_host.controls = []
                return
            via_excel = self.query.get("excel") == ["1"]
            if via_excel:
                target = next(
                    (str(p["id"]) for p in self.plans if p["status"] == "published"), None
                )
                if not target:
                    self.feedback.show(
                        "本活动尚无已发布的方案，发布后才能导出和上传修改版。", error=True
                    )
            await self._load_detail(target if target in ids else ids[0])
            if via_excel and target:
                self.edit_excel()
            requested = self.query.get("group", [""])[0]
            if requested and target == self.plan_picker.value and self.selected_plan:
                group = next(
                    (g for g in self.selected_plan["groups"] if g["id"] == requested), None
                )
                if group and self.selected_plan.get("status") in ("draft", "ready"):
                    self.open_editor(group, self.query.get("slot", [""])[0])
            self.query = {}
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        finally:
            self._busy(False)

    async def select_plan_from_picker(self) -> None:
        if self.busy or not self.plan_picker.value:
            return
        self._busy(True)
        self.feedback.clear()
        try:
            await self._load_detail(self.plan_picker.value)
        except ApiError as error:
            self.plan_picker.value = (self.selected_plan or {}).get("id")
            bind_api_error(error, {}, self.feedback)
        finally:
            self._busy(False)

    async def _load_detail(self, plan_id: str) -> None:
        plan = await self.workflow.detail(plan_id)
        self.select_plan(plan)

    def select_plan(self, plan: dict[str, Any]) -> None:
        self.selected_plan = plan
        self.selected_group = None
        self.plan_picker.value = str(plan["id"])
        self.plans = [p for p in self.plans if p["id"] != plan["id"]]
        if plan.get("status") == "published":
            for previous in self.plans:
                if previous.get("status") == "published":
                    previous["status"] = "archived"
        self.plans.append(plan)
        self.plans.sort(key=lambda p: int(p.get("version_number", 0)), reverse=True)
        self._refresh_plan_picker()
        self.comparison_host.controls = []
        self.search.value = ""
        groups = plan.get("groups", [])
        status = PLAN_STATES.get(str(plan.get("status")), ("", ""))
        self.status_text.value = status[1]
        teachers = {p["id"] for g in groups for p in g.get("teachers", []) if "id" in p}
        numbers = [
            ("答辩组", len(groups), ft.Icons.GROUPS_OUTLINED, PRIMARY, "#EBF0FF"),
            (
                "答辩学生",
                sum(len(g.get("students", [])) for g in groups),
                ft.Icons.SCHOOL_OUTLINED,
                "#007E70",
                "#E1F6F0",
            ),
            ("参与评委", len(teachers), ft.Icons.PEOPLE_OUTLINE, "#824ACB", "#F1EAFE"),
            (
                "使用教室",
                len({g.get("room_id") for g in groups}),
                ft.Icons.MEETING_ROOM_OUTLINED,
                "#AC5C11",
                "#FFF1DF",
            ),
        ]
        self.metrics.controls = [
            ft.Container(
                ft.Row(
                    [
                        ft.Container(
                            ft.Icon(icon, color=color, size=23),
                            padding=11,
                            bgcolor=bg,
                            border_radius=12,
                        ),
                        ft.Column(
                            [
                                ft.Text(label, size=14, color=MUTED),
                                ft.Text(str(num), size=25, weight=ft.FontWeight.BOLD, color=INK),
                            ],
                            spacing=0,
                            tight=True,
                        ),
                    ],
                    spacing=14,
                ),
                col={"xs": 6, "md": 3},
                padding=ft.Padding.symmetric(horizontal=16, vertical=13),
                bgcolor="#FFFFFF",
                border=ft.Border.all(1, BORDER),
                border_radius=14,
            )
            for label, num, icon, color, bg in numbers
        ]
        if plan.get("exception_snapshot"):
            self.status_text.value += f" 本版使用 {len(plan['exception_snapshot'])} 项例外。"
        self._sync_actions()
        self._filter()

    def _card(self, group: dict[str, Any]) -> ft.Control:
        def edit() -> None:
            self.open_editor(group)

        actions: list[ft.Control] = (
            [
                ft.Button(
                    "调整时间",
                    icon=ft.Icons.EDIT_CALENDAR,
                    style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=10, vertical=9)),
                    on_click=edit,
                    key=f"plans.edit.{group['code']}",
                )
            ]
            if (self.selected_plan or {}).get("status") in {"draft", "ready", "published"}
            else []
        )
        chair = group.get("chair") or {}
        members = [t for t in group.get("teachers", []) if t.get("id") != chair.get("id")]
        students = group.get("students", [])

        def named(person: dict[str, Any]) -> str:
            return f"{person.get('name', '—')}  {person.get('number', '')}"

        teachers = ["组长   " + named(chair)]
        if members:
            teachers.append("评委   " + "、".join(named(t) for t in members))
        return timetable_card(
            group.get("start_time", "")[:5],
            group.get("end_time", "")[:5],
            [
                ft.Row(
                    [
                        ft.Text(
                            group_name(group.get("code")),
                            size=20,
                            weight=ft.FontWeight.BOLD,
                            color=INK,
                        ),
                        location(group.get("room_name") or "教室待定"),
                    ],
                    spacing=18,
                    wrap=True,
                ),
                ft.Row(
                    [ft.Text(name, color=INK, size=15, selectable=True) for name in teachers],
                    wrap=True,
                    spacing=22,
                    run_spacing=5,
                ),
                roster(f"答辩学生  ·  {len(students)} 人", students),
            ],
            custom=group.get("custom_time", False),
            actions=actions,
        )

    def _filter(self) -> None:
        query = (self.search.value or "").strip().casefold()
        groups = (self.selected_plan or {}).get("groups", [])
        matches = [
            g
            for g in groups
            if query
            in " ".join(
                [
                    g.get("code", ""),
                    group_name(g.get("code")),
                    g.get("slot_label", ""),
                    g.get("room_name", ""),
                    people_label(g.get("teachers", [])),
                    people_label(g.get("students", [])),
                ]
            ).casefold()
        ]
        by_day: dict[str, list[dict[str, Any]]] = {}
        for group in sorted(
            matches,
            key=lambda r: (r.get("date", ""), r.get("start_time", ""), r.get("room_name", "")),
        ):
            by_day.setdefault(group.get("date", ""), []).append(group)
        self.detail_host.controls = []
        for day, rows in by_day.items():
            self.detail_host.controls.append(
                ft.Row(
                    [
                        ft.Icon(ft.Icons.CALENDAR_TODAY_OUTLINED, size=19, color=PRIMARY),
                        ft.Text(date_title(day), size=17, weight=ft.FontWeight.W_600, color=INK),
                        badge(f"{len(rows)} 组"),
                    ],
                    wrap=True,
                    spacing=10,
                )
            )
            self.detail_host.controls.extend(self._card(g) for g in rows)
        if not matches:
            self.detail_host.controls = [ft.Text("没有匹配的答辩组，请更换关键词。", color=MUTED)]
        update_control(self.root)

    def _show_confirmation(
        self, title: str, message: str, handler: Callable[[], Awaitable[None]]
    ) -> None:
        # Flet passes the click event whenever a handler declares any parameters,
        # including keyword-only options such as confirmed.
        async def confirm() -> None:
            await handler()

        self.page.show_dialog(
            ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=title,
                content=ft.Text(message),
                actions=[
                    ft.Button("取消", on_click=self.page.pop_dialog),
                    ft.Button("确定", on_click=confirm),
                ],
            )
        )

    def ask_publish(self) -> None:
        self._show_confirmation(
            "确认发布",
            f"将发布第 {(self.selected_plan or {}).get('version_number')} 版。当前生效的版本将归档，教师需重新确认安排。",
            self.publish,
        )

    def ask_withdraw(self) -> None:
        self._show_confirmation(
            "确认撤回", "撤回后教师将无法继续查看该版本，未完成的调时申请也会失效。", self.withdraw
        )

    async def publish(self, *, confirmed: bool = True) -> None:
        if confirmed:
            self.page.pop_dialog()
            await self._apply_plan_action("publish", "方案已发布，教师现在可以查看新安排。")

    async def withdraw(self, *, confirmed: bool = True) -> None:
        if confirmed:
            self.page.pop_dialog()
            await self._apply_plan_action("withdraw", "方案已撤回。")

    async def copy(self) -> None:
        await self._apply_plan_action("copy", "已复制为新草稿，点击答辩组旁的「调整时间」继续。")

    async def validate(self) -> None:
        await self._apply_plan_action("validate", "校验通过，现在可以发布。")

    async def _apply_plan_action(self, action: str, message: str) -> None:
        if self.selected_plan is None or self.busy:
            return
        plan_id = str(self.selected_plan["id"])
        self._busy(True)
        try:
            result = await getattr(self.workflow, action)(plan_id)
            self.select_plan(result)
            self.feedback.show(message)
        except ApiError as error:
            if error.code in {
                "plan_validation_failed",
                "invalid_plan_transition",
                "optimistic_lock_conflict",
            }:
                try:
                    await self._load_detail(plan_id)
                except ApiError:
                    pass
            bind_api_error(error, {}, self.feedback)
        finally:
            self._busy(False)

    async def compare(self) -> None:
        if not self.selected_plan or not self.other_plan_id.value or self.busy:
            return
        self._busy(True)
        try:
            comparison = await self.workflow.compare(
                str(self.other_plan_id.value), str(self.selected_plan["id"])
            )
            summary = summarize_comparison(comparison)
            self.comparison_host.controls = [
                ft.Text(
                    f"学生换组 {summary['student_moves']} 人  ·  评委变化 {summary['teacher_changes']} 组  ·  时间或教室变化 {summary['resource_changes']} 组  ·  例外增减 {summary['exception_use_delta']:+}",
                    weight=ft.FontWeight.W_600,
                )
            ]
            for row in comparison.get("resource_changes", []):
                self.comparison_host.controls.append(
                    ft.Text(
                        f"{group_name(row['group_code'])}    {row.get('before', '—')}  →  {row.get('after', '—')}",
                        selectable=True,
                    )
                )
            for row in comparison.get("student_moves", []):
                self.comparison_host.controls.append(
                    ft.Text(
                        f"{row.get('student_label', '学生')}    {row.get('from_group') or '新增'}  →  {row.get('to_group') or '移出'}"
                    )
                )
            for row in comparison.get("teacher_changes", []):
                self.comparison_host.controls.append(
                    ft.Text(
                        f"{group_name(row['group_code'])}    新增 {row.get('added_names') or '—'}    移出 {row.get('removed_names') or '—'}"
                    )
                )
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        finally:
            self._busy(False)

    @staticmethod
    def _group_form_values(group: dict[str, Any]) -> dict[str, str]:
        return {
            "teacher_ids": ", ".join(p["number"] for p in group.get("teachers", [])),
            "chair_id": str((group.get("chair") or {}).get("number") or ""),
        }

    def open_editor(self, group: dict[str, Any], proposed: str = "") -> None:
        if not self.selected_plan:
            return
        self.selected_group = group
        self.outgoing.value = self.incoming.value = None
        self.outgoing.options = [
            ft.DropdownOption(key=p["id"], text=f"{p['name']}   {p['number']}")
            for p in group.get("students", [])
        ]
        self.incoming.options = [
            ft.DropdownOption(
                key=p["id"], text=f"{p['name']}   {p['number']}  ·  {group_name(g['code'])}"
            )
            for g in self.selected_plan["groups"]
            if g["id"] != group["id"]
            for p in g.get("students", [])
        ]
        self.outgoing.visible = self.incoming.visible = bool(self.incoming.options)
        self.edit_feedback.clear()
        self.note.value = ""
        for name, raw in self._group_form_values(group).items():
            self.adjust_fields[name].value = raw
            self.adjust_fields[name].error = None
        for control in (self.day, self.start, self.end):
            control.error = None
        self.day.value = group["date"]
        self.start.value = group["start_time"][:5]
        self.end.value = group["end_time"][:5]
        self.slot_picker.options = [
            ft.DropdownOption(key=s["id"], text=s["label"])
            for s in self.selected_plan.get("slots", [])
        ]
        self.room_picker.options = [
            ft.DropdownOption(key=r["id"], text=r["label"])
            for r in self.selected_plan.get("rooms", [])
        ]
        self.room_picker.value = group["room_id"]
        self.slot_picker.value = None
        if proposed and any(opt.key == proposed for opt in self.slot_picker.options):
            self.slot_picker.value = proposed
            self.use_slot()
        separate = self.selected_plan.get("status") == "published"
        self.adjust_button.content = "另存为新草稿" if separate else "保存到草稿"
        self.adjust_button.disabled = False
        self.dialog = ft.AlertDialog(
            modal=True,
            inset_padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            title=ft.Text(
                f"调整时间 · {group_name(group['code'])}", weight=ft.FontWeight.BOLD, size=21
            ),
            content=dialog_body(
                width=586,
                form=ft.Column(
                    [
                        ft.Text(
                            f"原安排    {group['slot_label']}    {group['room_name']}",
                            weight=ft.FontWeight.W_600,
                            color=INK,
                        ),
                        ft.Text(
                            "已填入教师申请的期望时段，可继续微调。"
                            if proposed
                            else "可以直接改日期和起止时间，或从标准时段中选择。",
                            color=MUTED,
                            size=14,
                        ),
                        ft.ResponsiveRow(
                            [self.day, self.start, self.end], columns=12, spacing=10, run_spacing=10
                        ),
                        ft.Row(
                            [
                                ft.Button(
                                    "提前 15 分钟",
                                    icon=ft.Icons.REMOVE,
                                    on_click=self.earlier,
                                    key="plans.earlier",
                                ),
                                ft.Button(
                                    "推迟 15 分钟",
                                    icon=ft.Icons.ADD,
                                    on_click=self.later,
                                    key="plans.later",
                                ),
                            ],
                            wrap=True,
                        ),
                        self.slot_picker,
                        self.room_picker,
                        self.note,
                        ft.ExpansionTile(
                            title=ft.Text("同时调整成员或组长"),
                            controls=[
                                ft.Column(
                                    [*self.adjust_fields.values(), self.outgoing, self.incoming],
                                    tight=True,
                                    spacing=14,
                                )
                            ],
                            controls_padding=ft.Padding.all(8),
                        ),
                        ft.Text(
                            "保存后请重新校验并发布。发布前教师仍看到原安排。", size=13, color=MUTED
                        ),
                        self.edit_feedback.control,
                    ],
                    spacing=13,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            ),
            actions=[ft.Button("取消", on_click=self.cancel_edit), self.adjust_button],
        )
        self.page.show_dialog(self.dialog)

    def cancel_edit(self) -> None:
        if not self.adjust_button.disabled:
            self.page.pop_dialog()
            self.dialog = None
            self.selected_group = None

    def clear_slot(self) -> None:
        if self.slot_picker.value:
            self.slot_picker.value = None
            update_control(self.slot_picker)

    def use_slot(self) -> None:
        for option in self.slot_picker.options:
            if option.key == self.slot_picker.value and option.text:
                day, interval = option.text.split(" ", 1)
                self.day.value = day
                self.start.value, self.end.value = interval.split("–")
                self.edit_feedback.clear()
                if self.dialog:
                    update_control(self.dialog)
                return

    def _times(self) -> dict[str, str] | None:
        for field in (self.day, self.start, self.end):
            field.error = None
        try:
            day = date.fromisoformat((self.day.value or "").strip())
        except ValueError:
            self.day.error = "请按年-月-日填写"
            return None
        values = []
        for field in (self.start, self.end):
            try:
                value = time.fromisoformat((field.value or "").strip())
                if value.tzinfo or value.second or value.microsecond:
                    raise ValueError
            except ValueError:
                field.error = "请填写时:分"
                return None
            values.append(value.strftime("%H:%M"))
        if values[0] >= values[1]:
            self.end.error = "应晚于开始时间"
            return None
        return {"date": day.isoformat(), "start_time": values[0], "end_time": values[1]}

    def earlier(self) -> None:
        self._shift(-15)

    def later(self) -> None:
        self._shift(15)

    def _shift(self, minutes: int) -> None:
        times = self._times()
        if times:
            values = [
                datetime.fromisoformat(f"{times['date']}T{times[k]}") + timedelta(minutes=minutes)
                for k in ("start_time", "end_time")
            ]
            if values[0].date() != values[1].date():
                self.edit_feedback.show("答辩不能跨天，请分别填写开始和结束时间。", error=True)
            else:
                self.edit_feedback.clear()
                self.day.value = values[0].date().isoformat()
                self.start.value, self.end.value = [value.strftime("%H:%M") for value in values]
                self.slot_picker.value = None
        if self.dialog:
            update_control(self.dialog)

    async def adjust_group(self) -> None:
        if not self.selected_plan or not self.selected_group or self.adjust_button.disabled:
            return
        group, plan = self.selected_group, self.selected_plan
        times = self._times()
        if not times or not self.room_picker.value:
            self.edit_feedback.show("请核对日期、时间和教室。", error=True)
            if self.dialog:
                update_control(self.dialog)
            return
        payload: dict[str, Any] = {}
        label = f"{times['date']} {times['start_time']}–{times['end_time']}"
        if label != group["slot_label"]:
            slot = next((s for s in plan.get("slots", []) if s["label"] == label), None)
            if slot:
                payload["slot_id"] = slot["id"]
            else:
                payload["custom_time"] = times
        if self.room_picker.value != group["room_id"]:
            payload["room_id"] = self.room_picker.value
        if self.incoming.value or self.outgoing.value:
            if not (self.incoming.value and self.outgoing.value):
                self.edit_feedback.show("换组时请同时选择换出和换入的学生。", error=True)
                if self.dialog:
                    update_control(self.dialog)
                return
            payload["exchange"] = {"outgoing": self.outgoing.value, "incoming": self.incoming.value}
        original = self._group_form_values(group)
        for name, control in self.adjust_fields.items():
            raw = (control.value or "").strip()
            if raw != original[name]:
                payload[name] = split_values(raw) if name.endswith("_ids") else raw
        if "teacher_ids" in payload:
            payload.setdefault("chair_id", (self.adjust_fields["chair_id"].value or "").strip())
        if not payload:
            self.edit_feedback.show("请先修改时间、教室或成员。", error=True)
            if self.dialog:
                update_control(self.dialog)
            return
        payload.update(
            version=plan["version"],
            create_draft=plan["status"] == "published",
            number_only=True,
            note=(self.note.value or "").strip(),
        )
        self.adjust_button.disabled = True
        if self.dialog:
            update_control(self.dialog)
        try:
            result = await self.workflow.adjust_group(str(plan["id"]), str(group["id"]), payload)
        except ApiError as error:
            bind_api_error(
                error,
                {**self.adjust_fields, "room_id": self.room_picker, "slot_id": self.slot_picker},
                self.edit_feedback,
            )
            self.adjust_button.disabled = False
            if self.dialog:
                update_control(self.dialog)
        else:
            self.page.pop_dialog()
            self.dialog = None
            self.select_plan(result)
            self.feedback.show(
                f"{group_name(group['code'])} 已保存到第 {result['version_number']} 版草稿，请重新校验后发布。"
            )
            update_control(self.root)
            await reveal_top(self.root)

    def edit_excel(self) -> None:
        if not self.selected_plan or self.selected_plan["status"] != "published":
            return
        dialog = PlanWorkbookDialog(
            self.page,
            self.workflow.client,
            self.file_picker,
            self.selected_plan,
            self._open_excel_draft,
        )
        self.page.show_dialog(dialog.dialog)

    async def _open_excel_draft(self, plan_id: str, version: int) -> None:
        self._busy(True)
        try:
            await self._load_detail(plan_id)
            self.feedback.show(f"Excel 修改已存为第 {version} 版草稿。核对后请重新校验并发布。")
        except ApiError:
            self.feedback.show(
                f"第 {version} 版草稿已保存。请点「刷新」查看，无需重复上传。", error=True
            )
        finally:
            self._busy(False)
        await reveal_top(self.root)

    async def export(self) -> None:
        if not self.selected_plan or self.busy:
            return
        self._busy(True)
        try:
            content = await self.workflow.export(str(self.selected_plan["id"]))
            target = await self.file_picker.save_file(
                dialog_title="导出答辩方案",
                file_name=f"已发布方案-v{self.selected_plan.get('version_number', '-')}.xlsx",
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["xlsx"],
                src_bytes=content,
            )
            if target:
                self.feedback.show(f"方案已导出到 {target}")
            elif self.page.web:
                self.feedback.show("已请求浏览器下载，请在下载记录中查看。")
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        finally:
            self._busy(False)


def plans_view(page: ft.Page, client: ApiClient, session: SessionState) -> ft.Control:
    view = PlansView(page, client, session, route=page.route)
    if session.selected_activity_id:
        page.run_task(view.load)
    return view.root
