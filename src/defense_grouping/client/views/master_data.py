from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.campus_picker import room_picker, term_picker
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
    clear_field_errors,
    parse_int,
    set_busy,
    set_field_error,
    update_control,
)
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import MUTED, panel
from defense_grouping.sections import parse_sections

MASTER_RESOURCES: dict[str, tuple[str, ...]] = {
    "departments": ("code", "name"),
    "majors": ("department_id", "code", "name"),
    "directions": ("department_id", "code", "name"),
    "teachers": (
        "employee_number",
        "name",
        "department_id",
        "title",
        "title_rank",
        "direction_ids",
        "workload_limit",
    ),
    "students": (
        "student_number",
        "name",
        "department_id",
        "major_id",
        "grade",
        "direction_ids",
        "advisor_id",
    ),
    "terms": (
        "department_id",
        "code",
        "name",
        "start_date",
        "end_date",
        "section_timetable",
    ),
    "rooms": ("department_id", "campus", "building", "name", "capacity"),
}

RESOURCE_LABELS = {
    "departments": "院系",
    "majors": "专业",
    "directions": "方向",
    "teachers": "教师",
    "students": "学生",
    "terms": "学期",
    "rooms": "教室",
}

FIELD_LABELS = {
    "code": "编号",
    "name": "名称",
    "department_id": "所属院系",
    "employee_number": "工号",
    "title": "职称",
    "title_rank": "职称等级",
    "direction_ids": "专业方向",
    "workload_limit": "工作量上限",
    "student_number": "学号",
    "major_id": "专业",
    "grade": "年级",
    "advisor_id": "导师（工号和姓名）",
    "is_active": "状态",
    "advisor_number": "导师工号",
    "advisor_name": "导师姓名",
    "start_date": "开始日期（YYYY-MM-DD）",
    "end_date": "结束日期（YYYY-MM-DD）",
    "section_timetable": "节次表（JSON）",
    "campus": "校区",
    "building": "楼宇",
    "capacity": "容量",
}

INTEGER_FIELDS = {"title_rank", "workload_limit", "capacity"}
IMMUTABLE_ON_UPDATE = {
    "departments": {"code"},
    "majors": {"department_id", "code"},
    "directions": {"department_id", "code"},
    "teachers": {"employee_number", "department_id"},
    "students": {"student_number", "department_id"},
    "terms": {"department_id", "code"},
    "rooms": {"department_id"},
}


class MasterDataWorkflow:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    async def list(
        self,
        resource: str,
        *,
        search: str = "",
        page: int = 1,
        page_size: int = 25,
        sort: str = "",
    ) -> dict[str, Any]:
        if resource not in MASTER_RESOURCES:
            raise ValueError("未知基础数据资源")
        return await self.client.request(
            "GET",
            f"/api/v1/{resource}",
            params={"search": search, "page": page, "page_size": page_size, "sort": sort},
        )

    async def create(self, resource: str, payload: dict[str, Any]) -> dict[str, Any]:
        if resource not in MASTER_RESOURCES:
            raise ValueError("未知基础数据资源")
        return await self.client.request("POST", f"/api/v1/{resource}", json=payload)

    async def update(
        self, resource: str, resource_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return await self.client.request("PATCH", f"/api/v1/{resource}/{resource_id}", json=payload)

    async def delete(self, resource: str, resource_id: str) -> None:
        await self.client.request("DELETE", f"/api/v1/{resource}/{resource_id}")


TABLE_FIELDS = {
    "departments": ("code", "name", "is_active"),
    "majors": ("code", "name", "department_id", "is_active"),
    "directions": ("code", "name", "department_id"),
    "teachers": ("employee_number", "name", "title", "title_rank", "workload_limit", "is_active"),
    "students": (
        "student_number",
        "name",
        "major_id",
        "grade",
        "advisor_number",
        "advisor_name",
        "is_active",
    ),
    "terms": ("code", "name", "department_id", "start_date", "end_date"),
    "rooms": ("campus", "building", "name", "capacity", "department_id"),
}
PERSON_RESOURCES = {"students", "teachers"}


class MasterDataView:
    def __init__(
        self, page: ft.Page, client: ApiClient, session: SessionState | None = None
    ) -> None:
        self.page = page
        self.workflow = MasterDataWorkflow(client)
        self.can_manage_departments = session is None or "system_admin" in session.roles
        self.resource = "departments"
        self.state = DataTableState()
        self.total = 0
        self.lookups: dict[str, list[Row]] = {}
        self.selected: Row | None = None
        self.saving = False
        self.adding = False
        self.resource_picker = ft.Dropdown(
            width=980,
            expanded_insets=ft.Padding.all(0),
            label="数据类型",
            value=self.resource,
            options=[
                ft.DropdownOption(key=key, text=label) for key, label in RESOURCE_LABELS.items()
            ],
            col={"xs": 12, "sm": 4, "md": 3},
            key="master.resource",
            on_select=self.switch_resource,
        )
        self.search = ft.TextField(
            label="搜索编号或名称",
            prefix_icon=ft.Icons.SEARCH,
            key="master.search",
            on_submit=self.query,
            col={"xs": 12, "sm": 8, "md": 5},
        )
        self.form: dict[str, FormControl] = {}
        self.directions: dict[str, ft.Checkbox] = {}
        self.direction_host = ft.Column(spacing=8)
        self.form_host = ft.Column(
            key="master.form", horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        self.table_host = ft.Column(
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH, key="master.table"
        )
        self.feedback = ViewFeedback(key="master.feedback")
        self.refresh_button = ft.Button(
            "查询",
            icon=ft.Icons.SEARCH,
            key="master.refresh",
            on_click=self.query,
        )
        self.add_button = ft.FilledButton(
            "新增", icon=ft.Icons.ADD, key="master.add", on_click=self.start_create
        )
        self.create_button = ft.FilledButton(
            "保存新增",
            icon=ft.Icons.ADD,
            key="master.create",
            on_click=self.create,
        )
        self.update_button = ft.FilledButton(
            "保存修改",
            icon=ft.Icons.SAVE,
            key="master.update",
            on_click=self.update,
        )
        self.delete_button = ft.Button(
            "删除所选",
            icon=ft.Icons.DELETE_OUTLINE,
            color="#B42318",
            key="master.delete",
            on_click=self.ask_delete,
        )
        self.clear_button = ft.Button(
            "取消编辑",
            icon=ft.Icons.CLOSE,
            key="master.clear",
            on_click=self.reset_form,
        )
        self.editor_title = ft.Text(size=17, weight=ft.FontWeight.W_600)
        self.editor = panel(
            self.editor_title,
            self.form_host,
            self.direction_host,
            ft.Row(
                [self.create_button, self.update_button, self.clear_button, self.delete_button],
                wrap=True,
            ),
        )
        self.table_title = ft.Text(size=17, weight=ft.FontWeight.W_600)
        self.root = ft.Column(
            controls=[
                ft.Text("基础数据", size=26, weight=ft.FontWeight.BOLD),
                ft.Text("按类型查询和维护名录。批量录入请前往「数据导入」。", color=MUTED),
                panel(
                    ft.ResponsiveRow(
                        [
                            self.resource_picker,
                            self.search,
                            ft.Row(
                                [self.refresh_button, self.add_button],
                                col={"xs": 12, "md": 4},
                                wrap=True,
                            ),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        run_spacing=14,
                    )
                ),
                self.feedback.control,
                self.editor,
                panel(self.table_title, self.table_host),
            ],
            spacing=15,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            key="master.root",
        )
        self._build_form()
        self._render_rows()

    @property
    def can_edit(self) -> bool:
        return self.resource != "departments" or self.can_manage_departments

    def _label(self, field: str) -> str:
        if field == "name" and self.resource in PERSON_RESOURCES:
            return "姓名"
        return FIELD_LABELS[field]

    def _build_form(self) -> None:
        self.form.clear()
        self.table_title.value = RESOURCE_LABELS[self.resource] + "列表"
        self.search.label = {
            "students": "搜索学号或姓名",
            "teachers": "搜索工号或姓名",
            "rooms": "搜索教室名称",
        }.get(self.resource, "搜索编号或名称")
        for name in MASTER_RESOURCES[self.resource]:
            if name == "direction_ids":
                continue
            key = f"master.field.{name}"
            label = self._label(name)
            control: FormControl
            if name in {"department_id", "major_id", "advisor_id"}:
                control = ft.Dropdown(label=label, key=key, menu_height=320)
                if name == "department_id":
                    set_options(control, self.lookups.get("departments", []), auto_select=True)
                    control.on_select = self.change_department
            else:
                control = ft.TextField(label=label, key=key)
                if name in {"employee_number", "student_number"}:
                    control.hint_text = "请输入数字，保留开头的 0"
                if name == "section_timetable":
                    control.hint_text = "按下方示例填写节次"
                    control.multiline = True
                    control.max_lines = 5
                    control.col = 12
            if isinstance(control, ft.Dropdown):
                control.width = 980
                control.expanded_insets = ft.Padding.all(0)
            if name != "section_timetable":
                control.col = {"xs": 12, "md": 6, "lg": 4}
            self.form[name] = control
        # Rebuild the unkeyed row as a unit. Flet treats replacing individual
        # controls with the same key as an immutable component update.
        self.form_host.controls = [ft.ResponsiveRow(list(self.form.values()), run_spacing=14)]
        if self.adding and self.resource == "rooms":
            self.form_host.controls.insert(0, room_picker(self.form, self.refresh_editor))
        elif self.adding and self.resource == "terms":
            self.form_host.controls.append(
                term_picker(self.form["section_timetable"], self.refresh_editor)
            )
        self._dependent_fields()
        self._editor_state()

    def refresh_editor(self) -> None:
        update_control(self.editor)

    def _dependent_fields(self, selected: Row | None = None) -> None:
        self.direction_host.visible = self.resource in PERSON_RESOURCES
        self.directions = {}
        if not self.direction_host.visible:
            self.direction_host.controls = []
            return
        department = self.form["department_id"].value or ""
        if self.resource == "students":
            for name, resource, identifier in (
                ("major_id", "majors", "id"),
                ("advisor_id", "teachers", "employee_number"),
            ):
                picker = self.form[name]
                assert isinstance(picker, ft.Dropdown)
                set_options(
                    picker, self.lookups.get(resource, []), department=department, key=identifier
                )
                picker.hint_text = (
                    "请先选择院系"
                    if not department
                    else "请先添加" + RESOURCE_LABELS[resource]
                    if not picker.options
                    else "请选择" + ("专业" if name == "major_id" else "导师")
                )
        existing = set((selected or {}).get("direction_ids", []))
        self.directions = {
            str(item["id"]): ft.Checkbox(
                label=option_name(item),
                value=item["id"] in existing,
                key=f"master.direction.{item['id']}",
            )
            for item in self.lookups.get("directions", [])
            if item.get("department_id") == department
        }
        self.direction_host.controls = (
            [
                ft.Text("专业方向（可多选）", color=MUTED),
                ft.Row(list(self.directions.values()), wrap=True, spacing=12),
            ]
            if self.directions
            else [
                ft.Text(
                    "本院暂无专业方向，可在「方向」中添加。"
                    if department
                    else "选择院系后可勾选专业方向。",
                    color=MUTED,
                    size=13,
                )
            ]
        )

    def change_department(self) -> None:
        for name in ("major_id", "advisor_id"):
            if name in self.form:
                self.form[name].value = None
        self._dependent_fields()
        update_control(self.root)

    def _editor_state(self) -> None:
        editing = self.selected is not None
        self.editor.visible = self.can_edit and (self.adding or editing)
        self.add_button.visible = self.can_edit and not self.editor.visible
        self.add_button.content = "新增" + RESOURCE_LABELS[self.resource]
        self.editor_title.value = ("编辑" if editing else "新增") + RESOURCE_LABELS[self.resource]
        self.clear_button.content = "取消编辑" if editing else "取消新增"
        self.create_button.visible = not editing
        self.update_button.visible = self.delete_button.visible = editing
        self.update_button.disabled = self.delete_button.disabled = not editing
        if self.resource in PERSON_RESOURCES:
            self.delete_button.content = (
                "停用人员" if (self.selected or {}).get("is_active", True) else "恢复启用"
            )
        else:
            self.delete_button.content = "删除所选"
        if editing:
            for name in IMMUTABLE_ON_UPDATE[self.resource]:
                self.form[name].disabled = True

    def start_create(self) -> None:
        if not self.can_edit or self.saving or self.state.loading:
            return
        self.selected = None
        self.adding = True
        self.feedback.clear()
        self._build_form()
        self._render_rows()
        update_control(self.root)

    def reset_form(self) -> None:
        self.adding = False
        self.selected = None
        self.feedback.clear()
        self._build_form()
        self._render_rows()
        update_control(self.root)

    def _payload(self, *, updating: bool = False) -> Row | None:
        payload: Row = {}
        valid = True
        clear_field_errors(self.form)
        for name, control in self.form.items():
            if updating and name in IMMUTABLE_ON_UPDATE[self.resource]:
                continue
            raw = (control.value or "").strip()
            if not raw and name not in {"title", "section_timetable"}:
                set_field_error(control, f"请填写或选择{self._label(name)}")
                valid = False
            elif name in {"employee_number", "student_number"} and not raw.isdecimal():
                set_field_error(control, f"{FIELD_LABELS[name]}请填写数字")
                valid = False
            elif name in INTEGER_FIELDS:
                assert isinstance(control, ft.TextField)
                parsed = parse_int(control, FIELD_LABELS[name])
                maximum = {"title_rank": 10, "workload_limit": 100, "capacity": 10000}[name]
                if parsed is None or not 1 <= parsed <= maximum:
                    control.error = f"请填写 1 至 {maximum} 的整数"
                    valid = False
                else:
                    payload[name] = parsed
            elif name == "section_timetable":
                try:
                    timetable = json.loads(raw or "{}")
                    if not isinstance(timetable, dict):
                        raise TypeError
                    parse_sections(timetable)
                    payload[name] = timetable
                except (TypeError, json.JSONDecodeError):
                    set_field_error(control, "请按节次表示例填写，或选择冬季、夏季预设")
                    valid = False
                except ValueError as error:
                    set_field_error(control, str(error))
                    valid = False
            elif name in {"start_date", "end_date"}:
                try:
                    payload[name] = date.fromisoformat(raw).isoformat()
                except ValueError:
                    set_field_error(control, "请输入有效日期，如 2026-09-01")
                    valid = False
            else:
                payload[name] = raw
        if self.resource == "terms" and valid and payload["end_date"] < payload["start_date"]:
            set_field_error(self.form["end_date"], "结束日期不能早于开始日期")
            valid = False
        if self.resource == "students":
            payload["number_only"] = True
        if self.resource in PERSON_RESOURCES:
            payload["direction_ids"] = [key for key, box in self.directions.items() if box.value]
        if updating and self.selected is not None:
            payload["version"] = self.selected.get("version")
        return payload if valid else None

    def _select(self, row: Row) -> None:
        if not self.can_edit or self.saving or self.state.loading:
            return
        was_adding = self.adding
        self.adding = False
        self.selected = row
        if was_adding or self.resource == "terms":
            self._build_form()
        clear_field_errors(self.form)
        if "department_id" in self.form:
            self.form["department_id"].value = str(row["department_id"])
            self._dependent_fields(row)
        for name, control in self.form.items():
            value = row.get("advisor_number" if name == "advisor_id" else name, "")
            control.value = (
                json.dumps(value, ensure_ascii=False)
                if isinstance(value, dict)
                else str(value or "")
            )
        if self.resource == "terms":
            self.form_host.controls.append(
                term_picker(self.form["section_timetable"], self.refresh_editor)
            )
        self._editor_state()
        self.feedback.show(f"正在编辑「{row.get('name') or row.get('code')}」")
        self._render_rows()
        update_control(self.root)

    def _select_handler(self, row: Row) -> Callable[[], Awaitable[None]]:
        async def edit() -> None:
            self._select(row)
            await reveal_top(self.root)

        return edit

    def _cell(self, row: Row, name: str) -> str:
        value = row.get(name)
        if name == "is_active":
            return "在用" if value else "已停用"
        if name in {"department_id", "major_id"}:
            resource = "departments" if name == "department_id" else "majors"
            return next(
                (
                    str(item["name"])
                    for item in self.lookups.get(resource, [])
                    if item["id"] == value
                ),
                "—",
            )
        return str(value if value not in (None, "") else "—")

    def _render_rows(self) -> None:
        if self.state.loading:
            self.table_host.controls = [ft.ProgressBar(), ft.Text("正在加载名录…", color=MUTED)]
            return
        if self.state.error:
            self.table_host.controls = [ft.Text("读取失败，请重新查询。", color=MUTED)]
            return
        if not self.state.rows:
            message = "没有匹配的记录，请调整搜索条件。" if self.state.search else "暂无记录"
            self.table_host.controls = [ft.Text(message, color=MUTED)]
            return
        columns = TABLE_FIELDS[self.resource]
        table = ft.DataTable(
            columns=[
                ft.DataColumn(
                    label=ft.Text(
                        {"start_date": "开始日期", "end_date": "结束日期"}.get(
                            name, self._label(name)
                        )
                    )
                )
                for name in columns
            ],
            rows=[
                ft.DataRow(
                    cells=[
                        ft.DataCell(
                            ft.Text(
                                self._cell(row, name),
                                max_lines=2,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                tooltip=self._cell(row, name),
                            )
                        )
                        for name in columns
                    ],
                    on_select_change=self._select_handler(row) if self.can_edit else None,
                    selected=bool(self.selected and row.get("id") == self.selected.get("id")),
                )
                for row in self.state.rows
            ],
            show_checkbox_column=False,
            key="master.data",
        )
        self.table_host.controls = [
            ft.Text(
                "点击一行即可编辑。" if self.can_edit else "院系信息由系统管理员维护。",
                color=MUTED,
                size=13,
            ),
            wide_table(table, minimum=max(520, 134 * len(columns))),
            page_controls(
                page=self.state.page,
                page_size=self.state.page_size,
                total=self.total,
                change=self.change_page,
                key="master",
            ),
        ]

    async def switch_resource(self) -> None:
        selected = self.resource_picker.value
        if selected not in MASTER_RESOURCES or self.saving:
            return
        self.adding = False
        self.resource = selected
        self.search.value = ""
        self.selected = None
        self.state = DataTableState()
        self._build_form()
        await self.load()

    async def query(self) -> None:
        self.adding = False
        self.state.page = 1
        self.state.search = self.search.value.strip()
        self.selected = None
        self._build_form()
        await self.load()

    async def change_page(self, number: int) -> None:
        self.adding = False
        self.state.page = number
        self.selected = None
        self._build_form()
        await self.load()

    async def load(self) -> None:
        if self.state.loading:
            return
        self.feedback.clear()
        self.adding = False
        self.add_button.disabled = True
        self.state.loading = self.resource_picker.disabled = self.refresh_button.disabled = True
        self.state.error = None
        self.editor.disabled = True
        self._render_rows()
        update_control(self.root)
        try:
            needed = [] if self.resource == "departments" else ["departments"]
            if self.resource in PERSON_RESOURCES:
                needed.append("directions")
            if self.resource == "students":
                needed.extend(("teachers", "majors"))
            for resource in needed:
                if resource not in self.lookups:
                    self.lookups[resource] = await all_records(self.workflow.client, resource)
            result = await self.workflow.list(
                self.resource,
                search=self.state.search,
                page=self.state.page,
                page_size=self.state.page_size,
            )
            self.state.rows = result["items"]
            self.total = result.get("total", len(self.state.rows))
            self._build_form()
        except ApiError as error:
            self.state.error = error.message
            bind_api_error(error, {}, self.feedback)
        finally:
            self.state.loading = self.resource_picker.disabled = self.refresh_button.disabled = (
                False
            )
            self.editor.disabled = self.add_button.disabled = self.state.error is not None
            self._render_rows()
            update_control(self.root)

    async def create(self) -> None:
        payload = self._payload()
        if payload is None:
            update_control(self.root)
            return
        await self._save(lambda: self.workflow.create(self.resource, payload), "新增成功")

    async def update(self) -> None:
        if self.selected is None:
            return
        payload = self._payload(updating=True)
        if payload is None:
            update_control(self.root)
            return
        resource_id = str(self.selected["id"])
        await self._save(
            lambda: self.workflow.update(self.resource, resource_id, payload), "修改成功"
        )

    async def _save(
        self,
        operation: Callable[[], Awaitable[object]],
        success_message: str,
    ) -> None:
        if self.saving:
            return
        self.saving = self.resource_picker.disabled = self.search.disabled = True
        buttons = (
            self.create_button,
            self.update_button,
            self.delete_button,
            self.clear_button,
            self.refresh_button,
        )
        set_busy(buttons, True)
        self.feedback.clear()
        clear_field_errors(self.form)
        update_control(self.root)
        try:
            await operation()
        except ApiError as error:
            bind_api_error(error, self.form, self.feedback)
        else:
            self.lookups.pop(self.resource, None)
            self.adding = False
            self.selected = None
            if self.state.page > 1 and len(self.state.rows) == 1 and success_message == "删除成功":
                self.state.page -= 1
            await self.load()
            if not self.state.error:
                self.feedback.show(success_message)
        finally:
            self.saving = self.resource_picker.disabled = self.search.disabled = False
            set_busy(buttons, False)
            self._editor_state()
            update_control(self.root)

    def ask_delete(self) -> None:
        if self.selected is None:
            return
        action = str(self.delete_button.content)
        name = self.selected.get("name") or self.selected.get("code")
        message = (
            "停用后将不再参与新的排组，可在此恢复。"
            if action == "停用人员"
            else "恢复后将参与新的排组。"
            if action == "恢复启用"
            else "删除后无法从页面恢复。"
        )
        self.page.show_dialog(
            ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=ft.Text(f"确认{action}"),
                content=ft.Text(f"「{name}」  {message}"),
                actions=[
                    ft.Button("取消", on_click=self.page.pop_dialog),
                    ft.Button(action, on_click=self.delete),
                ],
            )
        )

    async def delete(self) -> None:
        if self.selected is None:
            return
        self.page.pop_dialog()
        identifier = str(self.selected["id"])
        if self.resource in PERSON_RESOURCES:
            enabled = not self.selected.get("is_active", True)
            payload = {"version": self.selected["version"], "is_active": enabled}
            await self._save(
                lambda: self.workflow.update(self.resource, identifier, payload),
                "已恢复启用" if enabled else "已停用",
            )
        else:
            await self._save(lambda: self.workflow.delete(self.resource, identifier), "删除成功")


def master_data_view(
    page: ft.Page, client: ApiClient, session: SessionState | None = None
) -> ft.Control:
    view = MasterDataView(page, client, session)
    page.run_task(view.load)
    return view.root
