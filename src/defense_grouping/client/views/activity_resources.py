"""Manage the standard time slots and classrooms of a single existing activity."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, time

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.lookup import Row
from defense_grouping.client.components.view_state import (
    ViewFeedback,
    bind_api_error,
    clear_field_errors,
    parse_int,
    update_control,
)
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import ACCENT, INK, MUTED, PRIMARY, TINT, panel


def clock_time(raw: str) -> str:
    raw = raw.strip()
    if len(raw) not in (4, 5) or raw[-3] != ":":
        raise ValueError("Expected HH:MM")
    return time.fromisoformat(raw.zfill(5)).strftime("%H:%M")


def read_slot(
    day_field: ft.TextField,
    start_field: ft.TextField,
    end_field: ft.TextField,
    limit_field: ft.TextField,
    feedback: ViewFeedback,
    slots: list[Row],
    editing: Row | None = None,
) -> Row | None:
    """Use the same input checks for the creation wizard and the maintenance form."""
    day_field.error = start_field.error = end_field.error = None
    feedback.clear()
    limit = parse_int(limit_field, "最多答辩组数")
    try:
        day = date.fromisoformat(day_field.value.strip()).isoformat()
        start = clock_time(start_field.value)
        end = clock_time(end_field.value)
    except ValueError:
        feedback.show("请按 2026-12-20、08:00、10:00 的格式填写有效日期和时间。", error=True)
        return None
    if limit is None or not 1 <= limit <= 200:
        limit_field.error = "请输入 1 至 200 的整数"
    elif end <= start:
        end_field.error = "结束时间必须晚于开始时间"
    elif any(
        (not editing or row["id"] != editing["id"])
        and row["date"] == day
        and start < row["end_time"][:5]
        and end > row["start_time"][:5]
        for row in slots
    ):
        feedback.show("该时间与已添加的时段重叠，请调整起止时间。", error=True)
    else:
        return {"date": day, "start_time": start, "end_time": end, "max_groups": limit}
    return None


def slot_label(row: Row) -> str:
    return f"{row['date']}   {row['start_time'][:5]}–{row['end_time'][:5]}"


class ActivityResourcesView:
    def __init__(
        self, page: ft.Page, client: ApiClient, session: SessionState, close: Callable[[], None]
    ) -> None:
        self.page = page
        self.client = client
        self.session = session
        self.activity_id: str | None = None
        self.busy = False
        self.slots: list[Row] = []
        self.editing: Row | None = None
        self.room_boxes: dict[str, ft.Checkbox] = {}
        self.selected: set[str] = set()
        self.feedback = ViewFeedback(key="resources.feedback")
        self.room_feedback = ViewFeedback(key="resources.room_feedback")
        self.slot_feedback = ViewFeedback(key="resources.slot_feedback")
        self.heading = ft.Text(size=26, weight=ft.FontWeight.BOLD, color=INK)
        self.slot_list = ft.Column(spacing=6, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.rooms = ft.ResponsiveRow(run_spacing=6)
        self.search = ft.TextField(
            label="按校区、楼名或教室名查找",
            prefix_icon=ft.Icons.SEARCH,
            on_change=self.filter_rooms,
            key="resources.search",
        )
        self.room_count = ft.Text(color=MUTED)
        self.room_save = ft.FilledButton(
            "保存教室选择",
            icon=ft.Icons.CHECK,
            key="resources.save_rooms",
            on_click=self.save_rooms,
        )
        self.day = ft.TextField(label="日期（YYYY-MM-DD）", key="resources.day")
        self.start = ft.TextField(
            label="开始时间（HH:MM）", col={"xs": 12, "sm": 6}, key="resources.start"
        )
        self.end = ft.TextField(
            label="结束时间（HH:MM）", col={"xs": 12, "sm": 6}, key="resources.end"
        )
        self.max_groups = ft.TextField(label="最多答辩组数（1–200）", key="resources.limit")
        self.fields = {
            "date": self.day,
            "start_time": self.start,
            "end_time": self.end,
            "max_groups": self.max_groups,
        }
        self.dialog = ft.AlertDialog()
        self.content = ft.Column(
            [
                panel(
                    ft.Row(
                        [
                            ft.Text("标准时段", size=19, weight=ft.FontWeight.BOLD),
                            ft.FilledButton(
                                "新增时段",
                                icon=ft.Icons.ADD,
                                on_click=lambda: self.edit_slot(),
                                key="resources.add",
                            ),
                        ],
                        wrap=True,
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    ),
                    self.slot_list,
                ),
                panel(
                    ft.Row(
                        [ft.Text("可用教室", size=19, weight=ft.FontWeight.BOLD), self.room_count],
                        wrap=True,
                    ),
                    ft.Text(
                        "已排入方案的教室不能取消。要限制某间教室的使用时间，请到「可用性管理」登记「教室开放时段」。",
                        color=MUTED,
                    ),
                    self.search,
                    self.rooms,
                    self.room_feedback.control,
                    ft.Row([self.room_save]),
                ),
            ],
            spacing=16,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            visible=False,
        )
        self.root = ft.Column(
            [
                ft.Row(
                    [
                        self.heading,
                        ft.Row(
                            [
                                ft.Button(
                                    "刷新",
                                    icon=ft.Icons.REFRESH,
                                    on_click=self.load,
                                    key="resources.reload",
                                ),
                                ft.Button(
                                    "返回新建向导",
                                    icon=ft.Icons.ARROW_BACK,
                                    on_click=close,
                                    key="resources.back",
                                ),
                            ],
                            wrap=True,
                        ),
                    ],
                    wrap=True,
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                ft.Container(
                    ft.Row(
                        [
                            ft.Text(
                                "这里设置自动排组可选的时间和教室。已排好的答辩组要改期，请在「方案管理」中点击「调整时间」，另存草稿。",
                                expand=True,
                                color=PRIMARY,
                            ),
                            ft.TextButton(
                                "去方案管理", icon=ft.Icons.ARROW_FORWARD, on_click=self.open_plans
                            ),
                        ]
                    ),
                    bgcolor=TINT,
                    border_radius=10,
                    padding=14,
                ),
                self.feedback.control,
                self.content,
            ],
            spacing=14,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            visible=False,
            key="resources.root",
        )

    async def open_plans(self) -> None:
        await self.page.push_route("/plans")

    @property
    def path(self) -> str:
        return f"/api/v1/activities/{self.activity_id}"

    async def load(self) -> None:
        if self.busy or not self.session.selected_activity_id:
            return
        self.busy = True
        self.activity_id = self.session.selected_activity_id
        self.heading.value = "正在读取当前活动…"
        self.content.visible = False
        self.feedback.clear()
        self.room_feedback.clear()
        update_control(self.root)
        try:
            data = await self.client.request("GET", f"{self.path}/resources")
        except ApiError as error:
            self.heading.value = "维护当前活动"
            bind_api_error(error, {}, self.feedback)
        else:
            if self.session.selected_activity_id != self.activity_id:
                return
            self.heading.value = data["activity"]["name"]
            self.slots = data["slots"]
            self._render_slots()
            self.selected = set(data["selected_room_ids"])
            used = set(data["used_room_ids"])
            self.room_boxes = {}
            for room in data["rooms"]:
                key = str(room["id"])
                label = (
                    f"{room['campus']} · {room['building']} {room['name']}（{room['capacity']} 座）"
                )
                self.room_boxes[key] = ft.Checkbox(
                    label=label + (" · 方案已用" if key in used else ""),
                    value=key in self.selected,
                    disabled=key in used,
                    col={"xs": 12, "md": 6, "xl": 4},
                    on_change=self.room_selection_changed,
                    key=f"resources.room.{key}",
                )
            self.search.visible = len(self.room_boxes) > 6
            self.search.value = ""
            self.rooms.controls = list(self.room_boxes.values()) or [
                ft.Text("本院暂无教室，请先到「基础数据」中添加教室。", color=MUTED)
            ]
            self.room_selection_changed()
            self.content.visible = True
        finally:
            self.busy = False
            update_control(self.root)

    def _slot_row(self, row: Row) -> ft.Container:
        reason = row.get("lock_reason", "")
        actions: list[ft.Control] = (
            [ft.Text(reason.partition("。")[0], color=MUTED, size=13, tooltip=reason)]
            if reason
            else [
                ft.TextButton(
                    "编辑",
                    icon=ft.Icons.EDIT_OUTLINED,
                    on_click=lambda: self.edit_slot(row),
                    key=f"resources.edit.{row['id']}",
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE,
                    icon_color=ACCENT,
                    tooltip="删除时段",
                    on_click=lambda: self.ask_delete(row),
                    key=f"resources.delete.{row['id']}",
                ),
            ]
        )
        return ft.Container(
            ft.Row(
                [
                    ft.Row(
                        [
                            ft.Icon(
                                ft.Icons.LOCK_OUTLINE
                                if reason
                                else ft.Icons.EVENT_AVAILABLE_OUTLINED,
                                color=MUTED if reason else PRIMARY,
                                size=19,
                            ),
                            ft.Text(slot_label(row), weight=ft.FontWeight.W_600, color=INK),
                            ft.Text(f"最多 {row['max_groups']} 组", color=MUTED),
                        ],
                        wrap=True,
                    ),
                    ft.Row(actions, spacing=4, wrap=True),
                ],
                wrap=True,
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            padding=10,
            border_radius=8,
            bgcolor="#F6F8FC",
        )

    def _render_slots(self) -> None:
        self.slots.sort(key=lambda row: (row["date"], row["start_time"]))
        self.slot_list.controls = [self._slot_row(row) for row in self.slots] or [
            ft.Text("还没有标准时段。点击「新增时段」填写日期和起止时间。", color=MUTED)
        ]

    def edit_slot(self, row: Row | None = None) -> None:
        if self.busy or row and row.get("lock_reason"):
            return
        self.editing = row
        self.slot_feedback.clear()
        clear_field_errors(self.fields)
        self.day.value = row["date"] if row else self.slots[-1]["date"] if self.slots else ""
        self.start.value = row["start_time"][:5] if row else ""
        self.end.value = row["end_time"][:5] if row else ""
        self.max_groups.value = str(row["max_groups"]) if row else "1"
        self.dialog = ft.AlertDialog(
            title=ft.Text("编辑标准时段" if row else "新增标准时段"),
            modal=True,
            scrollable=True,
            content=ft.Column(
                [
                    self.slot_feedback.control,
                    self.day,
                    ft.ResponsiveRow([self.start, self.end]),
                    self.max_groups,
                    ft.Text(
                        "例如，填写 2 表示同一时间最多能安排 2 组答辩，每组需要一间教室。",
                        color=MUTED,
                    ),
                ],
                spacing=14,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                width=520,
            ),
            actions=[
                ft.TextButton("取消", on_click=self.cancel_dialog),
                ft.FilledButton("保存时段", on_click=self.save_slot, key="resources.save_slot"),
            ],
        )
        self.page.show_dialog(self.dialog)

    def cancel_dialog(self) -> None:
        if not self.busy:
            self.page.pop_dialog()

    def ask_delete(self, row: Row) -> None:
        if self.busy or row.get("lock_reason"):
            return
        self.editing = row
        self.slot_feedback.clear()
        self.dialog = ft.AlertDialog(
            title=ft.Text("删除这个时段？"),
            modal=True,
            scrollable=True,
            content=ft.Column(
                [
                    ft.Text(slot_label(row)),
                    ft.Text("删除后，自动排组将无法选择这个时段。"),
                    self.slot_feedback.control,
                ],
                tight=True,
            ),
            actions=[
                ft.TextButton("取消", on_click=self.cancel_dialog),
                ft.FilledButton(
                    "确认删除",
                    bgcolor=ACCENT,
                    on_click=self.delete_slot,
                    key="resources.confirm_delete",
                ),
            ],
        )
        self.page.show_dialog(self.dialog)

    async def save_slot(self) -> None:
        payload = read_slot(
            self.day,
            self.start,
            self.end,
            self.max_groups,
            self.slot_feedback,
            self.slots,
            self.editing,
        )
        if payload is None:
            update_control(self.dialog)
            return
        await self._write_slot(payload)

    async def delete_slot(self) -> None:
        if self.editing:
            await self._write_slot(None)

    async def _write_slot(self, payload: Row | None) -> None:
        if self.busy or self.session.selected_activity_id != self.activity_id:
            return
        self.busy = True
        original = self.editing
        path = f"{self.path}/slots"
        if original:
            path += f"/{original['id']}"
        try:
            if payload is None and original:
                await self.client.request("DELETE", path, params={"version": original["version"]})
                message = f"已删除 {slot_label(original)}。"
            else:
                if original and payload:
                    payload["version"] = original["version"]
                saved = await self.client.request("PUT" if original else "POST", path, json=payload)
                self.slots.append(saved)
                message = f"已保存 {slot_label(saved)}，最多可安排 {saved['max_groups']} 组。"
        except ApiError as error:
            bind_api_error(error, self.fields, self.slot_feedback)
            update_control(self.dialog)
        else:
            if original:
                self.slots.remove(original)
            self._render_slots()
            self.feedback.show(message)
            self.page.pop_dialog()
            update_control(self.root)
        finally:
            self.busy = False

    def filter_rooms(self) -> None:
        query = self.search.value.strip().casefold()
        for box in self.room_boxes.values():
            box.visible = query in str(box.label).casefold()
        update_control(self.rooms)

    def _chosen(self) -> set[str]:
        return {key for key, box in self.room_boxes.items() if box.value}

    def room_selection_changed(self) -> None:
        chosen = self._chosen()
        self.room_feedback.clear()
        self.room_count.value = f"已选 {len(chosen)} / {len(self.room_boxes)} 间"
        self.room_save.disabled = not chosen or self.selected == chosen
        if not chosen and self.room_boxes:
            self.room_feedback.show("请至少选择一间教室。", error=True)
        elif self.selected != chosen:
            self.room_feedback.show("教室选择尚未保存，刷新或离开前请点击「保存教室选择」。")
        update_control(self.root)

    async def save_rooms(self) -> None:
        chosen = self._chosen()
        if self.busy or self.session.selected_activity_id != self.activity_id or not chosen:
            return
        self.busy = True
        self.rooms.disabled = self.room_save.disabled = True
        update_control(self.root)
        try:
            await self.client.request_list(
                "PUT",
                f"{self.path}/rooms",
                json={
                    "room_ids": sorted(chosen),
                    "expected_room_ids": sorted(self.selected),
                },
            )
        except ApiError as error:
            bind_api_error(error, {}, self.room_feedback)
        else:
            self.selected = chosen
            self.room_feedback.show(f"已保存 {len(chosen)} 间教室。下次自动排组将使用这份名单。")
        finally:
            self.rooms.disabled = self.busy = False
            self.room_save.disabled = self.selected == self._chosen()
            update_control(self.root)
