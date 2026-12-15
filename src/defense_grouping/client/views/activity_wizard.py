from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, ClassVar

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.lookup import Row, all_records, set_options
from defense_grouping.client.components.view_state import (
    FormControl,
    ViewFeedback,
    bind_api_error,
    parse_float,
    parse_int,
    set_busy,
    update_control,
)
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import MUTED, PRIMARY, TINT, WHITE, panel
from defense_grouping.client.views.activity_resources import ActivityResourcesView, read_slot

BEIJING = timezone(timedelta(hours=8))
CreatedHandler = Callable[[int, float], Awaitable[None]]


def current_year() -> str:
    today = datetime.now(BEIJING).date()
    start = today.year if today.month >= 8 else today.year - 1
    return f"{start}-{start + 1}"


@dataclass
class ActivityWizardState:
    step_titles: tuple[str, ...] = ("范围", "答辩组规则", "时段", "教室", "求解参数")
    current_step: int = 0
    values: dict[str, Any] = field(
        default_factory=lambda: {
            "academic_year": current_year(),
            "semester": "春" if 2 <= datetime.now(BEIJING).date().month < 8 else "秋",
            "students_per_group": 25,
            "teachers_per_group": 3,
            "chair_min_title_rank": 4,
            "teacher_workload_limit": 10,
            "balance_students_weight": 100,
            "balance_teacher_load_weight": 50,
            "direction_match_weight": 30,
            "compact_schedule_weight": 20,
            "exception_use_weight": 500,
            "slots": [],
            "room_ids": [],
            "seed": 20260918,
            "time_limit_seconds": 60,
        }
    )
    field_errors: dict[str, str] = field(default_factory=dict)

    def _required_for_current_step(self) -> tuple[tuple[str, str], ...]:
        return (
            (("department_id", "请选择院系"), ("name", "请输入活动名称")),
            (
                ("students_per_group", "请输入每组学生数"),
                ("teachers_per_group", "请输入每组教师数"),
                ("chair_min_title_rank", "请输入组长职称门槛"),
            ),
            (("slots", "请至少添加一个时段"),),
            (("room_ids", "请至少选择一间教室"),),
            (
                ("seed", "请输入随机种子"),
                ("time_limit_seconds", "请输入求解时限"),
            ),
        )[self.current_step]

    def validate_current_step(self) -> bool:
        self.field_errors = {
            name: message
            for name, message in self._required_for_current_step()
            if self.values.get(name) in (None, "", [], ())
        }
        return not self.field_errors

    def next_step(self) -> bool:
        if not self.validate_current_step():
            return False
        self.current_step = min(len(self.step_titles) - 1, self.current_step + 1)
        return True

    def previous_step(self) -> None:
        self.current_step = max(0, self.current_step - 1)


class ActivityWizardWorkflow:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    async def submit(self, values: dict[str, Any]) -> dict[str, Any]:
        activity = await self.client.request(
            "POST",
            "/api/v1/activities",
            json={
                key: values.get(key)
                for key in (
                    "department_id",
                    "name",
                    "academic_year",
                    "semester",
                    "academic_term_id",
                )
                if key in values
            },
        )
        activity_id = str(activity["id"])
        for slot in values.get("slots", []):
            await self.client.request("POST", f"/api/v1/activities/{activity_id}/slots", json=slot)
        rule_keys = (
            "students_per_group",
            "teachers_per_group",
            "chair_min_title_rank",
            "teacher_workload_limit",
            "balance_students_weight",
            "balance_teacher_load_weight",
            "direction_match_weight",
            "compact_schedule_weight",
            "exception_use_weight",
        )
        await self.client.request(
            "PUT",
            f"/api/v1/activities/{activity_id}/rules",
            json={key: values[key] for key in rule_keys},
        )
        await self.client.request_list(
            "PUT",
            f"/api/v1/activities/{activity_id}/rooms",
            json={"room_ids": values.get("room_ids", [])},
        )
        return activity


class ActivityWizardView:
    RULE_FIELDS = (
        "students_per_group",
        "teachers_per_group",
        "chair_min_title_rank",
        "teacher_workload_limit",
        "balance_students_weight",
        "balance_teacher_load_weight",
        "direction_match_weight",
        "compact_schedule_weight",
        "exception_use_weight",
    )
    RULE_LABELS: ClassVar[dict[str, str]] = {
        "students_per_group": "每组学生数",
        "teachers_per_group": "每组教师数",
        "chair_min_title_rank": "组长最低职称等级",
        "teacher_workload_limit": "教师工作量上限",
        "balance_students_weight": "学生数量均衡权重",
        "balance_teacher_load_weight": "教师工作量均衡权重",
        "direction_match_weight": "研究方向匹配权重",
        "compact_schedule_weight": "紧凑排期权重",
        "exception_use_weight": "使用例外惩罚权重",
    }

    def __init__(
        self,
        page: ft.Page,
        client: ApiClient,
        session: SessionState,
        *,
        on_created: CreatedHandler | None = None,
    ) -> None:
        self.page = page
        self.on_created = on_created
        self.complete = False
        self.submitting = False
        self.rooms: list[Row] = []
        self.terms: list[Row] = []
        self.client = client
        self.session = session
        self.workflow = ActivityWizardWorkflow(client)
        self.state = ActivityWizardState()
        self.feedback = ViewFeedback(key="activity.feedback")
        self.step_title = ft.Text(size=20, weight=ft.FontWeight.BOLD, key="activity.step")
        self.step_host = ft.Column(
            key="activity.step_content", horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        self.department_id = ft.Dropdown(
            width=980,
            expanded_insets=ft.Padding.all(0),
            label="所属院系",
            key="activity.department_id",
            on_select=self.change_department,
            menu_height=300,
            hint_text="请选择院系",
        )
        self.name = ft.TextField(label="活动名称", key="activity.name")
        self.academic_year = ft.TextField(
            label="学年", value=str(self.state.values["academic_year"]), key="activity.year"
        )
        self.semester = ft.TextField(
            label="学期", value=str(self.state.values["semester"]), key="activity.semester"
        )
        self.academic_term_id = ft.Dropdown(
            width=980,
            expanded_insets=ft.Padding.all(0),
            label="关联学期（可选）",
            key="activity.term_id",
            menu_height=300,
        )
        self.steps = ft.Row(wrap=True, spacing=8)
        self.rule_fields = {
            name: ft.TextField(
                label=self.RULE_LABELS[name],
                value=str(self.state.values[name]),
                key=f"activity.rule.{name}",
                col={"xs": 12, "md": 6, "lg": 4},
            )
            for name in self.RULE_FIELDS
        }
        self.slot_date = ft.TextField(label="日期（YYYY-MM-DD）", key="activity.slot.date")
        self.slot_start = ft.TextField(label="开始时间（HH:MM）", key="activity.slot.start")
        self.slot_end = ft.TextField(label="结束时间（HH:MM）", key="activity.slot.end")
        self.slot_max_groups = ft.TextField(
            label="最多答辩组数", value="1", key="activity.slot.max_groups"
        )
        self.slot_list = ft.Column(key="activity.slot.list")
        self.room_list = ft.Column(controls=[ft.Text("正在读取教室……")], key="activity.rooms")
        self.seed = ft.TextField(
            label="随机种子", value=str(self.state.values["seed"]), key="activity.seed"
        )
        self.time_limit = ft.TextField(
            label="求解时限（秒）",
            value=str(self.state.values["time_limit_seconds"]),
            key="activity.time_limit",
        )
        self.previous_button = ft.Button(
            "上一步",
            icon=ft.Icons.ARROW_BACK,
            key="activity.previous",
            on_click=self.previous,
        )
        self.next_button = ft.FilledButton(
            "下一步",
            icon=ft.Icons.ARROW_FORWARD,
            key="activity.next",
            on_click=self.next,
        )
        self.submit_button = ft.FilledButton(
            "完成配置",
            icon=ft.Icons.CHECK,
            key="activity.submit",
            on_click=self.submit,
        )
        for control in (
            self.department_id,
            self.name,
            self.seed,
            self.time_limit,
        ):
            control.col = {"xs": 12, "md": 6}
        for control in (self.academic_year, self.semester, self.academic_term_id):
            control.col = {"xs": 12, "md": 4}
        for field_control in (self.slot_date, self.slot_start, self.slot_end, self.slot_max_groups):
            field_control.col = {"xs": 12, "sm": 6, "lg": 3}
        self.manage = ft.Button(
            "维护当前活动",
            icon=ft.Icons.EDIT_CALENDAR,
            key="activity.manage",
            visible=bool(session.selected_activity_id),
            on_click=self.open_resources,
        )
        self.creation = ft.Column(
            controls=[
                ft.Row(
                    [
                        ft.Text("新建答辩活动", size=26, weight=ft.FontWeight.BOLD),
                        self.manage,
                    ],
                    wrap=True,
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                ft.Text("先配置答辩规则与资源，完成后进入自动排组。", color=MUTED),
                panel(
                    self.steps,
                    ft.Divider(),
                    self.feedback.control,
                    self.step_title,
                    self.step_host,
                    ft.Row([self.previous_button, self.next_button, self.submit_button], wrap=True),
                ),
            ],
            spacing=15,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            key="activity.create",
        )
        self.resources = ActivityResourcesView(page, client, session, self.close_resources)
        self.root = ft.Column(
            [self.creation, self.resources.root],
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            key="activity.root",
        )
        self._render_step()

    async def open_resources(self) -> None:
        if self.submitting or not self.session.selected_activity_id:
            return
        self.creation.visible = False
        self.resources.root.visible = True
        update_control(self.root)
        await self.resources.load()

    def close_resources(self) -> None:
        if self.resources.busy:
            return
        self.creation.visible = True
        self.resources.root.visible = False
        update_control(self.root)

    def _render_step(self) -> None:
        step = self.state.current_step
        self.step_title.value = self.state.step_titles[step]
        self.steps.controls = [
            ft.Container(
                ft.Text(
                    f"{index + 1}   {label}",
                    size=14,
                    weight=ft.FontWeight.W_600,
                    color=WHITE if index == step else PRIMARY if index < step else MUTED,
                ),
                bgcolor=PRIMARY if index == step else TINT if index < step else "#F2F4F7",
                padding=ft.Padding.symmetric(horizontal=14, vertical=9),
                border_radius=9,
            )
            for index, label in enumerate(self.state.step_titles)
        ]
        if step == 0:
            controls: list[ft.Control] = [
                ft.ResponsiveRow(
                    [
                        self.department_id,
                        self.name,
                        self.academic_year,
                        self.semester,
                        self.academic_term_id,
                    ],
                    run_spacing=14,
                ),
            ]
        elif step == 1:
            fields: list[ft.Control] = list(self.rule_fields.values())
            controls = [
                ft.ResponsiveRow(fields[:4], run_spacing=14),
                ft.ExpansionTile(
                    title=ft.Text("高级选项 · 优化权重"),
                    maintain_state=True,
                    controls=[
                        ft.ResponsiveRow(fields[4:], run_spacing=14, margin=ft.Margin.only(top=8))
                    ],
                ),
            ]
        elif step == 2:
            controls = [
                ft.ResponsiveRow(
                    controls=[
                        self.slot_date,
                        self.slot_start,
                        self.slot_end,
                        self.slot_max_groups,
                    ]
                ),
                ft.Row([ft.Button("添加时段", icon=ft.Icons.ADD, on_click=self.add_slot)]),
                self.slot_list,
            ]
        elif step == 3:
            controls = [ft.Text("勾选本次活动可使用的教室"), self.room_list]
        else:
            values = self.state.values
            controls = [
                ft.Text(
                    f"{values.get('name', '')}   ·   {len(values['slots'])} 个时段   ·   {len(values['room_ids'])} 间教室",
                    weight=ft.FontWeight.W_600,
                ),
                ft.Text(
                    f"每组至多 {values['students_per_group']} 名学生，安排 {values['teachers_per_group']} 位评委。",
                    color=MUTED,
                ),
                ft.ResponsiveRow([self.seed, self.time_limit], run_spacing=14),
                ft.Text(
                    "使用相同随机种子可复现实验结果。提交后可在自动排组页继续调整参数。",
                    color=MUTED,
                    size=13,
                ),
            ]
        self.step_host.controls = controls
        self.previous_button.disabled = step == 0
        self.next_button.visible = step < len(self.state.step_titles) - 1
        self.submit_button.visible = step == len(self.state.step_titles) - 1

    def _sync_current_step(self) -> bool:
        step = self.state.current_step
        self.state.field_errors = {}
        self.feedback.clear()
        if step == 0:
            self.department_id.error_text = None
            self.name.error = self.academic_year.error = self.semester.error = None
            if not self.academic_year.value.strip() or not self.semester.value.strip():
                self.feedback.show("请填写学年和学期。", error=True)
                return False
            self.state.values.update(
                {
                    "department_id": (self.department_id.value or "").strip(),
                    "name": self.name.value.strip(),
                    "academic_year": self.academic_year.value.strip(),
                    "semester": self.semester.value.strip(),
                    "academic_term_id": (self.academic_term_id.value or "").strip() or None,
                }
            )
        elif step == 1:
            valid = True
            for name, control in self.rule_fields.items():
                value = parse_int(control, self.RULE_LABELS[name])
                minimum, maximum = {
                    "students_per_group": (1, 100),
                    "teachers_per_group": (1, 20),
                    "chair_min_title_rank": (1, 10),
                    "teacher_workload_limit": (1, 100),
                }.get(name, (0, 1000))
                if value is None or not minimum <= value <= maximum:
                    control.error = f"请输入 {minimum} 至 {maximum} 的整数"
                    self.feedback.show(
                        f"{self.RULE_LABELS[name]}应在 {minimum} 至 {maximum} 之间。", error=True
                    )
                    valid = False
                else:
                    self.state.values[name] = value
            if not valid:
                return False
        elif step == 4:
            seed = parse_int(self.seed, "随机种子")
            limit = parse_float(self.time_limit, "求解时限")
            if seed is None or not 0 <= seed <= 2_147_483_647:
                self.seed.error = "随机种子应为 0 至 2147483647 的整数"
                return False
            if limit is None or not 0 < limit <= 600:
                self.time_limit.error = "求解时限应大于 0 且不超过 600 秒"
                return False
            self.state.values["seed"] = seed
            self.state.values["time_limit_seconds"] = limit
        return self.state.validate_current_step()

    def _show_state_errors(self) -> None:
        controls = {
            "department_id": self.department_id,
            "name": self.name,
            "slots": self.slot_date,
            "room_ids": self.room_list,
            "seed": self.seed,
            "time_limit_seconds": self.time_limit,
        }
        for name, message in self.state.field_errors.items():
            control = controls.get(name)
            if isinstance(control, ft.TextField):
                control.error = message
            elif isinstance(control, ft.Dropdown):
                control.error_text = message
            else:
                self.feedback.show(message, error=True)

    def next(self) -> None:
        if not self._sync_current_step():
            self._show_state_errors()
            update_control(self.root)
            return
        self.state.current_step += 1
        self._render_step()
        update_control(self.root)

    def previous(self) -> None:
        self.feedback.clear()
        self.state.previous_step()
        self._render_step()
        update_control(self.root)

    def add_slot(self) -> None:
        slots = self.state.values["slots"]
        payload = read_slot(
            self.slot_date,
            self.slot_start,
            self.slot_end,
            self.slot_max_groups,
            self.feedback,
            slots,
        )
        if payload:
            slots.append(payload)
            slots.sort(key=lambda slot: (slot["date"], slot["start_time"]))
            self._render_slots()
            self.slot_start.value = payload["end_time"]
            self.slot_end.value = ""
        update_control(self.root)

    def _remove_handler(self, index: int) -> Callable[[], None]:
        return lambda: self.remove_slot(index)

    def remove_slot(self, index: int) -> None:
        del self.state.values["slots"][index]
        self._render_slots()
        self.feedback.clear()
        update_control(self.root)

    def _render_slots(self) -> None:
        self.slot_list.controls = [
            ft.Row(
                [
                    ft.Text(
                        f"{item['date']}   {item['start_time']}–{item['end_time']}   ·   最多 {item['max_groups']} 组",
                        expand=True,
                    ),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        tooltip="移除此时段",
                        on_click=self._remove_handler(index),
                    ),
                ]
            )
            for index, item in enumerate(self.state.values["slots"])
        ]

    async def load_rooms(self) -> None:
        try:
            departments = await all_records(self.client, "departments")
            self.terms = await all_records(self.client, "terms")
            self.rooms = await all_records(self.client, "rooms")
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        else:
            set_options(self.department_id, departments, auto_select=True)
            if not self.department_id.options:
                self.feedback.show("没有可用院系，请先联系系统管理员。", error=True)
            self.change_department()
        update_control(self.root)

    def change_department(self) -> None:
        department = self.department_id.value or ""
        self.department_id.error_text = None
        set_options(self.academic_term_id, self.terms, department=department, optional=True)
        rooms = [room for room in self.rooms if room["department_id"] == department]
        available_ids = {room["id"] for room in rooms}
        self.state.values["room_ids"] = [
            uid for uid in self.state.values["room_ids"] if uid in available_ids
        ]
        self.room_list.controls = [
            ft.Checkbox(
                label=f"{room['campus']} · {room['building']} {room['name']} （{room['capacity']} 人）",
                key=f"activity.room.{room['id']}",
                value=room["id"] in self.state.values["room_ids"],
                on_change=self._room_handler(str(room["id"])),
            )
            for room in rooms
        ] or [ft.Text("此院系暂无可用教室，请先在基础数据中添加。", color=MUTED)]
        update_control(self.root)

    def _room_handler(self, room_id: str) -> Any:
        def select(event: ft.Event[ft.Checkbox]) -> None:
            room_ids = self.state.values["room_ids"]
            if not isinstance(room_ids, list):
                return
            if event.control.value and room_id not in room_ids:
                room_ids.append(room_id)
            elif not event.control.value and room_id in room_ids:
                room_ids.remove(room_id)

        return select

    def load_values(self, values: dict[str, Any]) -> None:
        self.state.values.update(values)
        for name, control in self.rule_fields.items():
            control.value = str(self.state.values[name])
        self.department_id.value = str(self.state.values.get("department_id", ""))
        self.academic_term_id.value = self.state.values.get("academic_term_id")
        self._render_slots()
        self.name.value = str(self.state.values.get("name", ""))
        self.academic_year.value = str(self.state.values.get("academic_year", ""))
        self.semester.value = str(self.state.values.get("semester", ""))
        self.seed.value = str(self.state.values.get("seed", ""))
        self.time_limit.value = str(self.state.values.get("time_limit_seconds", ""))

    async def submit(self) -> None:
        if self.complete or self.submitting or self.state.current_step != 4:
            return
        if not self._sync_current_step():
            self._show_state_errors()
            update_control(self.root)
            return
        self.submitting = True
        set_busy((self.previous_button, self.next_button, self.submit_button), True)
        self.feedback.clear()
        update_control(self.root)
        try:
            activity = await self.workflow.submit(self.state.values)
        except ApiError as error:
            fields: dict[str, FormControl] = {
                "department_id": self.department_id,
                "name": self.name,
                **self.rule_fields,
            }
            bind_api_error(error, fields, self.feedback)
        else:
            self.complete = True
            self.session.selected_activity_id = str(activity["id"])
            self.manage.visible = True
            self.feedback.show(f"活动“{activity.get('name', self.name.value)}”已创建并完成配置")
            if self.on_created is not None:
                await self.on_created(
                    self.state.values["seed"], self.state.values["time_limit_seconds"]
                )
        finally:
            self.submitting = False
            set_busy((self.previous_button, self.next_button, self.submit_button), self.complete)
            update_control(self.root)


def activity_wizard_view(
    page: ft.Page,
    client: ApiClient,
    session: SessionState,
    *,
    on_created: CreatedHandler | None = None,
) -> ft.Control:
    view = ActivityWizardView(page, client, session, on_created=on_created)
    page.run_task(view.load_rooms)
    return view.root
