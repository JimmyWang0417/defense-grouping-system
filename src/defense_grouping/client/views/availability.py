from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Any, Literal, cast

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.data_table import DataTableState
from defense_grouping.client.components.lookup import (
    Row,
    all_records,
    option_name,
    page_controls,
    set_options,
    wide_table,
)
from defense_grouping.client.components.scrolling import reveal_top
from defense_grouping.client.components.view_state import (
    FormControl,
    ViewFeedback,
    bind_api_error,
    parse_int,
    set_busy,
    set_field_error,
    update_control,
)
from defense_grouping.client.theme import MUTED, panel

AvailabilityKind = Literal["occupancies", "leaves", "room-availabilities"]
KINDS: dict[AvailabilityKind, str] = {
    "occupancies": "课程占用",
    "leaves": "请假记录",
    "room-availabilities": "教室开放时段",
}
AVAILABILITY_FIELDS: dict[AvailabilityKind, tuple[str, ...]] = {
    "occupancies": (
        "department_id",
        "person_type",
        "person_id",
        "starts_at",
        "ends_at",
        "academic_term_id",
        "teaching_week",
        "weekday",
        "start_section",
        "end_section",
    ),
    "leaves": (
        "department_id",
        "person_type",
        "person_id",
        "starts_at",
        "ends_at",
        "reason",
    ),
    "room-availabilities": ("department_id", "room_id", "available_date", "start_time", "end_time"),
}
FIELD_LABELS = {
    "department_id": "所属院系",
    "person_type": "人员类型",
    "person_id": "工号或学号",
    "starts_at": "开始时间",
    "ends_at": "结束时间",
    "academic_term_id": "关联学期（可选）",
    "teaching_week": "教学周（可空）",
    "weekday": "星期（1-7，可空）",
    "start_section": "开始节次（可空）",
    "end_section": "结束节次（可空）",
    "reason": "请假原因",
    "status": "请假状态",
    "room_id": "教室",
    "available_date": "开放日期",
    "start_time": "开始时间",
    "end_time": "结束时间",
}
OPTIONAL_INTEGER_FIELDS = {"teaching_week", "weekday", "start_section", "end_section"}


BEIJING = timezone(timedelta(hours=8))
STATUS_LABELS = {
    "pending": "待审批",
    "approved": "已批准",
    "rejected": "已驳回",
    "revoked": "已撤销",
}


def local_time(raw: str, *, from_server: bool = False) -> datetime:
    if ":" not in raw:
        raise ValueError("missing time")
    value = datetime.fromisoformat(raw)
    if value.tzinfo is None:
        # SQLite can return a naive UTC timestamp. Form fields are local school time.
        value = value.replace(tzinfo=UTC if from_server else BEIJING)
    return value.astimezone(BEIJING)


def room_label(row: Row) -> str:
    return f"{row['campus']} · {row['building']} {row['name']}"


def clock_text(raw: str) -> str:
    value = time.fromisoformat(raw)
    return value.isoformat(timespec="auto" if value.second or value.microsecond else "minutes")


class AvailabilityWorkflow:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    async def list(
        self,
        kind: AvailabilityKind,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        return await self.client.request(
            "GET", f"/api/v1/{kind}", params={"page": page, "page_size": page_size}
        )

    async def create(self, kind: AvailabilityKind, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.client.request("POST", f"/api/v1/{kind}", json=payload)

    async def update(self, kind: AvailabilityKind, row_id: str, payload: Row) -> Row:
        return await self.client.request("PATCH", f"/api/v1/{kind}/{row_id}", json=payload)


class AvailabilityView:
    def __init__(self, page: ft.Page, client: ApiClient) -> None:
        self.page = page
        self.workflow = AvailabilityWorkflow(client)
        self.kind: AvailabilityKind = "occupancies"
        self.state = DataTableState()
        self.kind_picker = ft.Dropdown(
            label="记录类型",
            value=self.kind,
            options=[ft.DropdownOption(key=k, text=v) for k, v in KINDS.items()],
            width=192,
            key="availability.kind",
            on_select=self.switch_kind,
        )
        self.form: dict[str, FormControl] = {}
        self.departments: list[Row] = []
        self.terms: list[Row] = []
        self.rooms: list[Row] = []
        self.selected: Row | None = None
        self.saving = False
        self.total = 0
        self.instructions = ft.Text(color=MUTED)
        self.form_host = ft.Column(key="availability.form", spacing=14)
        self.table_host = ft.Column(
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH, key="availability.table"
        )
        self.matches = ft.Row(wrap=True, visible=False)
        self.feedback = ViewFeedback(key="availability.feedback")
        self.refresh_button = ft.Button(
            "刷新", icon=ft.Icons.REFRESH, key="availability.refresh", on_click=self.load
        )
        self.create_button = ft.FilledButton(
            "保存记录",
            icon=ft.Icons.ADD,
            key="availability.create",
            on_click=self.create,
        )
        self.update_button = ft.FilledButton(
            "保存修改", icon=ft.Icons.SAVE_OUTLINED, key="availability.update", on_click=self.update
        )
        self.cancel_button = ft.Button(
            "取消编辑", icon=ft.Icons.CLOSE, key="availability.cancel", on_click=self.cancel_edit
        )
        self.root = ft.Column(
            controls=[
                ft.Text("可用性管理", size=26, weight=ft.FontWeight.BOLD),
                self.instructions,
                panel(
                    ft.Row([self.kind_picker, self.refresh_button], wrap=True),
                    self.feedback.control,
                    self.form_host,
                    ft.Row([self.create_button, self.update_button, self.cancel_button], wrap=True),
                ),
                panel(
                    ft.Text("已登记记录", size=17, weight=ft.FontWeight.W_600),
                    ft.Text("点击任意一行，在上方表单修改。", color=MUTED, size=13),
                    self.table_host,
                ),
            ],
            spacing=15,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            key="availability.root",
        )
        self._build_form()
        self._render_rows()

    def _build_form(self) -> None:
        self.form.clear()
        self.matches.visible = False
        self.instructions.value = (
            "按北京时间登记教室开放时段。未登记时，排组可使用该教室的全部活动时段。登记后，整场答辩必须落在一段开放时间内。"
            if self.kind == "room-availabilities"
            else "登记课程和请假，排组时会避开相应时段。页面统一使用北京时间。"
        )
        self.create_button.visible = self.selected is None
        self.update_button.visible = self.cancel_button.visible = self.selected is not None
        names = AVAILABILITY_FIELDS[self.kind]
        if self.kind == "leaves" and self.selected:
            names += ("status",)
        for name in names:
            key = f"availability.field.{name}"
            label = FIELD_LABELS[name]
            control: FormControl
            if name == "department_id":
                control = ft.Dropdown(
                    label=label, key=key, on_select=self.change_department, menu_height=300
                )
                set_options(control, self.departments, auto_select=True)
                if self.selected:
                    control.value = str(self.selected["department_id"])
                    control.disabled = True
            elif name == "status":
                control = ft.Dropdown(
                    label=label,
                    key=key,
                    options=[ft.DropdownOption(key=k, text=v) for k, v in STATUS_LABELS.items()],
                )
            elif name == "room_id":
                control = ft.Dropdown(label=label, key=key, menu_height=285, enable_search=True)
                self._room_options(control)
            elif name == "person_type":
                control = ft.Dropdown(
                    label=label,
                    key=key,
                    value="teacher",
                    options=[
                        ft.DropdownOption(key="teacher", text="教师"),
                        ft.DropdownOption(key="student", text="学生"),
                    ],
                    on_select=self.clear_person,
                )
            elif name == "person_id":
                control = ft.TextField(
                    label="工号或学号（可按姓名查找）",
                    key=key,
                    hint_text="输入编号，或按姓名查找后选择",
                    suffix_icon=ft.IconButton(
                        icon=ft.Icons.SEARCH, tooltip="查找人员", on_click=self.find_person
                    ),
                    on_submit=self.find_person,
                )
            elif name == "academic_term_id":
                control = ft.Dropdown(label=label, key=key, menu_height=300)
                set_options(
                    control,
                    self.terms,
                    department=self.form["department_id"].value or "",
                    optional=True,
                )
            else:
                control = ft.TextField(label=label, key=key)
                if name in {"starts_at", "ends_at"}:
                    control.hint_text = "YYYY-MM-DD HH:MM"
                elif name == "available_date":
                    control.hint_text = "2026-12-21"
                elif name in {"start_time", "end_time"}:
                    control.hint_text = "08:00" if name == "start_time" else "12:00"
                elif name == "reason":
                    control.max_length = 1000
            if isinstance(control, ft.Dropdown):
                control.width = 980
                control.expanded_insets = ft.Padding.all(0)
            control.col = {"xs": 12, "md": 6 if name in {"starts_at", "ends_at"} else 4}
            if name in {"room_id", "reason"}:
                control.col = {"xs": 12, "md": 8}
            if self.selected:
                value = self.selected.get(name)
                if name == "person_id":
                    value = self.selected.get("person_number")
                elif name in {"starts_at", "ends_at"}:
                    dt = local_time(str(value), from_server=True)
                    value = dt.date().isoformat() + " " + clock_text(dt.time().isoformat())
                elif name in {"start_time", "end_time"}:
                    value = clock_text(str(value))
                control.value = str(value) if value is not None else ""
            self.form[name] = control
        fields: list[ft.Control] = list(self.form.values())
        if self.kind == "room-availabilities":
            self.form_host.controls = [
                ft.ResponsiveRow(fields[:2], run_spacing=14),
                ft.ResponsiveRow(fields[2:], run_spacing=14),
            ]
            return
        self.form_host.controls = [
            ft.ResponsiveRow(fields[:3], run_spacing=14),
            self.matches,
            ft.ResponsiveRow(fields[3:5], run_spacing=14),
        ]
        if self.kind == "occupancies":
            self.form_host.controls.append(
                ft.ExpansionTile(
                    title=ft.Text("学期和节次（可选）"),
                    maintain_state=True,
                    expanded=self.selected is not None,
                    controls=[
                        ft.ResponsiveRow(fields[5:], run_spacing=14, margin=ft.Margin.only(top=8))
                    ],
                )
            )
        else:
            self.form_host.controls.append(ft.ResponsiveRow(fields[5:], run_spacing=14))

    def _room_options(self, picker: ft.Dropdown) -> None:
        department = self.form["department_id"].value
        options = [
            {"id": room["id"], "name": room_label(room)}
            for room in self.rooms
            if str(room["department_id"]) == department
        ]
        set_options(picker, options, auto_select=True)
        picker.hint_text = (
            "选择校区、楼宇和门牌"
            if options
            else "请先在基础数据中新增教室"
            if department
            else "请先选择院系"
        )

    def _select(self, row: Row) -> None:
        if self.saving or self.state.loading:
            return
        self.selected = row
        self._build_form()
        who = (
            room_label(row)
            if self.kind == "room-availabilities"
            else f"{row.get('person_name') or '未找到人员'} {row.get('person_number') or ''}"
        )
        self.feedback.show(f"正在编辑{KINDS[self.kind]}　·　{who}")
        self._render_rows()
        update_control(self.root)

    def _select_handler(self, row: Row) -> Callable[[], Awaitable[None]]:
        async def select() -> None:
            self._select(row)
            await reveal_top(self.root)

        return select

    def cancel_edit(self) -> None:
        if self.saving or self.state.loading:
            return
        self.selected = None
        self.feedback.clear()
        self._build_form()
        self._render_rows()
        update_control(self.root)

    def clear_person(self) -> None:
        self.form["person_id"].value = ""
        self.matches.visible = False
        update_control(self.root)

    def change_department(self) -> None:
        room = self.form.get("room_id")
        if isinstance(room, ft.Dropdown):
            self._room_options(room)
            update_control(self.root)
            return
        term = self.form.get("academic_term_id")
        if isinstance(term, ft.Dropdown):
            set_options(
                term, self.terms, department=self.form["department_id"].value or "", optional=True
            )
        self.clear_person()

    def _person_handler(self, number: str) -> Callable[[], None]:
        def select() -> None:
            self.form["person_id"].value = number
            set_field_error(self.form["person_id"], None)
            self.matches.visible = False
            update_control(self.root)

        return select

    async def find_person(self) -> None:
        control = self.form["person_id"]
        department = self.form["department_id"].value
        kind = self.form["person_type"].value
        query = (control.value or "").strip()
        self.matches.visible = False
        if not query or not department:
            set_field_error(control, "请先选择院系，再输入工号、学号或姓名")
            update_control(self.root)
            return
        resource, key = (
            ("teachers", "employee_number") if kind == "teacher" else ("students", "student_number")
        )
        try:
            result = await self.workflow.client.request(
                "GET", f"/api/v1/{resource}", params={"search": query, "page": 1, "page_size": 200}
            )
        except ApiError as error:
            if self.form.get("person_id") is control:
                bind_api_error(error, self.form, self.feedback)
        else:
            if self.form.get("person_id") is not control or (department, kind, query) != (
                self.form["department_id"].value,
                self.form["person_type"].value,
                (control.value or "").strip(),
            ):
                return
            matches = [
                person
                for person in result["items"]
                if str(person["department_id"]) == department and person.get("is_active", True)
            ]
            set_field_error(control, None if matches else "未查到本院在用人员，请核对编号或姓名")
            self.matches.controls = [
                ft.Button(option_name(person), on_click=self._person_handler(str(person[key])))
                for person in matches[:12]
            ]
            if len(matches) > 12 or result.get("total", 0) > 200:
                self.matches.controls.append(ft.Text("请补充姓名或编号缩小查找范围。", color=MUTED))
            self.matches.visible = bool(self.matches.controls)
        update_control(self.root)

    def _payload(self) -> dict[str, Any] | None:
        payload: Row = {"number_only": True} if self.kind != "room-availabilities" else {}
        if self.selected:
            revision = "updated_at" if self.kind == "room-availabilities" else "version"
            payload[revision] = self.selected[revision]
        valid = True
        for name, control in self.form.items():
            set_field_error(control, None)
            raw = (control.value or "").strip()
            if name in OPTIONAL_INTEGER_FIELDS:
                if not raw:
                    payload[name] = None
                    continue
                assert isinstance(control, ft.TextField)
                parsed = parse_int(control, FIELD_LABELS[name])
                maximum = {"teaching_week": 60, "weekday": 7}.get(name, 30)
                if parsed is None or not 1 <= parsed <= maximum:
                    control.error = f"请输入 1 至 {maximum} 的整数"
                    valid = False
                else:
                    payload[name] = parsed
            elif name == "academic_term_id":
                payload[name] = raw or None
            elif not raw:
                set_field_error(control, f"请填写或选择{FIELD_LABELS[name]}")
                valid = False
            elif name == "available_date":
                try:
                    payload[name] = date.fromisoformat(raw).isoformat()
                except ValueError:
                    set_field_error(control, "请按 2026-12-21 格式填写")
                    valid = False
            elif name in {"start_time", "end_time"}:
                try:
                    clock = time.fromisoformat(raw)
                    if ":" not in raw or clock.tzinfo:
                        raise ValueError
                    payload[name] = clock.isoformat()
                except ValueError:
                    set_field_error(control, "请按 08:30 格式填写北京时间")
                    valid = False
            elif name == "person_type":
                payload[name] = {"教师": "teacher", "学生": "student"}.get(raw, raw)
            elif name in {"starts_at", "ends_at"}:
                try:
                    payload[name] = local_time(raw).isoformat()
                except ValueError:
                    set_field_error(control, "请按 2026-12-20 08:30 格式填写")
                    valid = False
            elif name == "reason" and len(raw) < 2:
                set_field_error(control, "请填写至少两个字的请假原因")
                valid = False
            else:
                payload[name] = raw
        start, end = (
            ("start_time", "end_time")
            if self.kind == "room-availabilities"
            else ("starts_at", "ends_at")
        )
        if valid and (
            time.fromisoformat(payload[end]) <= time.fromisoformat(payload[start])
            if self.kind == "room-availabilities"
            else datetime.fromisoformat(payload[end]) <= datetime.fromisoformat(payload[start])
        ):
            set_field_error(self.form[end], "结束时间必须晚于开始时间")
            valid = False
        if (
            payload.get("start_section")
            and payload.get("end_section")
            and payload["end_section"] < payload["start_section"]
        ):
            set_field_error(self.form["end_section"], "结束节次不能早于开始节次")
            valid = False
        return payload if valid else None

    @staticmethod
    def _cell(row: Row, field: str) -> str:
        value = str(row.get(field) or "—")
        if field in {"starts_at", "ends_at"}:
            moment = local_time(value, from_server=True)
            return f"{moment.date()} {clock_text(moment.time().isoformat())}"
        if field == "room":
            return room_label(row)
        if field in {"start_time", "end_time"}:
            return clock_text(value)
        if field == "person_type":
            return {"teacher": "教师", "student": "学生"}.get(value, "—")
        if field == "status":
            return STATUS_LABELS.get(value, "—")
        return value

    def _render_rows(self) -> None:
        if self.state.loading:
            self.table_host.controls = [ft.ProgressBar()]
            return
        if self.state.error or not self.state.rows:
            self.table_host.controls = [
                ft.Text(
                    "读取失败，请点击刷新。"
                    if self.state.error
                    else "暂无记录。登记后会显示在这里。",
                    color=MUTED,
                )
            ]
            return
        columns = {
            "person_type": "人员类型",
            "person_number": "工号或学号",
            "person_name": "姓名",
            "starts_at": "开始时间",
            "ends_at": "结束时间",
        }
        if self.kind == "leaves":
            columns.update({"reason": "原因", "status": "状态"})
        if self.kind == "room-availabilities":
            columns = {
                "room": "教室",
                "available_date": "开放日期",
                "start_time": "开始时间",
                "end_time": "结束时间",
            }
        table = ft.DataTable(
            key="availability.data",
            show_checkbox_column=False,
            column_spacing=20,
            columns=[ft.DataColumn(label=ft.Text(title)) for title in [*columns.values(), "操作"]],
            rows=[
                ft.DataRow(
                    cells=[
                        ft.DataCell(
                            ft.Text(
                                self._cell(row, name),
                                max_lines=2,
                                width=220 if name == "reason" else None,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                tooltip=self._cell(row, name),
                            )
                        )
                        for name in columns
                    ]
                    + [
                        ft.DataCell(
                            ft.TextButton(
                                "编辑",
                                icon=ft.Icons.EDIT_OUTLINED,
                                key=f"availability.edit.{row['id']}",
                                on_click=self._select_handler(row),
                            )
                        )
                    ],
                    selected=bool(self.selected and row.get("id") == self.selected.get("id")),
                    on_select_change=self._select_handler(row),
                )
                for row in self.state.rows
            ],
        )
        self.table_host.controls = [
            wide_table(table, minimum=1060 if self.kind == "leaves" else 790),
            page_controls(
                page=self.state.page,
                page_size=self.state.page_size,
                total=self.total,
                change=self.change_page,
                key="availability",
            ),
        ]

    async def change_page(self, number: int) -> None:
        if self.state.loading or self.saving:
            return
        self.state.page = number
        await self.load()

    async def switch_kind(self) -> None:
        value = self.kind_picker.value
        if value not in KINDS or self.saving or self.state.loading:
            return
        self.kind = cast(AvailabilityKind, value)
        self.state = DataTableState()
        self.selected = None
        self.feedback.clear()
        self._build_form()
        await self.load()

    def _busy(self, busy: bool) -> None:
        self.kind_picker.disabled = self.form_host.disabled = busy
        set_busy(
            (self.create_button, self.update_button, self.cancel_button, self.refresh_button), busy
        )
        if not busy:
            self.create_button.disabled = not self.departments or (
                self.kind == "room-availabilities" and not self.rooms
            )
        update_control(self.root)

    async def load(self) -> None:
        if self.state.loading or self.saving:
            return
        self.state.loading = True
        self.state.error = None
        self.feedback.clear()
        self._render_rows()
        self._busy(True)
        try:
            if not self.departments:
                departments = await all_records(self.workflow.client, "departments")
                self.terms = await all_records(self.workflow.client, "terms")
                self.departments = departments
            if self.kind == "room-availabilities":
                self.rooms = await all_records(self.workflow.client, "rooms")
            result = await self.workflow.list(
                self.kind, page=self.state.page, page_size=self.state.page_size
            )
            self.state.rows = result["items"]
            self.total = result.get("total", len(self.state.rows))
            self.selected = None
            self._build_form()
            if not self.departments:
                self.feedback.show("没有可用院系，请先联系系统管理员。", error=True)
            elif self.kind == "room-availabilities" and not self.rooms:
                self.feedback.show("请先在「基础数据」中登记教室，之后再设置开放时段。")
        except ApiError as error:
            self.state.error = error.message
            bind_api_error(error, self.form, self.feedback)
        finally:
            self.state.loading = False
            self._render_rows()
            self._busy(False)

    async def create(self) -> None:
        if not self.selected and not self.create_button.disabled:
            await self._save()

    async def update(self) -> None:
        if self.selected and not self.update_button.disabled:
            await self._save()

    async def _save(self) -> None:
        if self.saving or self.state.loading:
            return
        self.feedback.clear()
        payload = self._payload()
        if payload is None:
            self.feedback.show("请按提示修改标红的内容。", error=True)
            update_control(self.root)
            return
        selected = self.selected
        self.saving = True
        self._busy(True)
        try:
            if selected is None:
                await self.workflow.create(self.kind, payload)
            else:
                await self.workflow.update(self.kind, str(selected["id"]), payload)
        except ApiError as error:
            bind_api_error(error, self.form, self.feedback)
            return
        finally:
            self.saving = False
            self._busy(False)
        self.selected = None
        self._build_form()
        await self.load()
        if not self.state.error:
            self.feedback.show("修改已保存" if selected else "记录已保存")
        else:
            self.feedback.show("已保存，但列表未能加载。请刷新核对，避免重复提交。", error=True)
        update_control(self.root)


def availability_view(page: ft.Page, client: ApiClient) -> ft.Control:
    view = AvailabilityView(page, client)
    page.run_task(view.load)
    return view.root
