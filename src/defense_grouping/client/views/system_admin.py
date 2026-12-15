from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.app_shell import ROLE_LABELS
from defense_grouping.client.components.lookup import (
    all_records,
    option_name,
    page_controls,
    set_options,
    wide_table,
)
from defense_grouping.client.components.scrolling import reveal_top
from defense_grouping.client.components.view_state import (
    ViewFeedback,
    bind_api_error,
    clear_field_errors,
    update_control,
)
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import MUTED, panel


class SystemAdminWorkflow:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    async def list_users(self) -> list[dict[str, Any]]:
        return await self.client.request_list("GET", "/api/v1/users")

    async def create_user(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.client.request("POST", "/api/v1/users", json=payload)

    async def set_status(self, user_id: str, active: bool) -> dict[str, Any]:
        return await self.client.request(
            "PATCH", f"/api/v1/users/{user_id}/status", json={"is_active": active}
        )

    async def replace_roles(self, user_id: str, roles: list[dict[str, Any]]) -> dict[str, Any]:
        return await self.client.request(
            "PUT", f"/api/v1/users/{user_id}/roles", json={"roles": roles}
        )

    async def reset_password(
        self, user_id: str, temporary_password: str | None = None
    ) -> dict[str, Any]:
        return await self.client.request(
            "POST",
            f"/api/v1/users/{user_id}/reset-password",
            json={"temporary_password": temporary_password},
        )

    async def bind_teacher(self, user_id: str, number: str | None) -> dict[str, Any]:
        return await self.client.request(
            "PUT",
            f"/api/v1/users/{user_id}/teacher-profile",
            json={"employee_number": number},
        )


class SystemAdminView:
    PAGE_SIZE = 20

    def __init__(
        self, page: ft.Page, client: ApiClient, session: SessionState | None = None
    ) -> None:
        self.page = page
        self.session = session
        self.workflow = SystemAdminWorkflow(client)
        self.rows: list[dict[str, Any]] = []
        self.selected: dict[str, Any] | None = None
        self.departments: dict[str, str] = {}
        self.page_index = 1
        self.feedback = ViewFeedback(key="system.feedback")
        self.table_host = ft.Column(key="system.table")
        self.editor_title = ft.Text("新建账号", size=18, weight=ft.FontWeight.W_600)
        self.username = ft.TextField(label="用户名", key="system.username")
        self.temporary_password = ft.TextField(
            label="临时密码（至少 12 位）",
            password=True,
            can_reveal_password=True,
            key="system.password",
        )
        self.assignment = ft.Dropdown(
            label="选择要修改的角色",
            key="system.assignment",
            visible=False,
            on_select=self._change_assignment,
        )
        self.role = ft.Dropdown(
            label="角色",
            value="teacher",
            options=[
                ft.DropdownOption(key=role, text=title) for role, title in ROLE_LABELS.items()
            ],
            key="system.role",
            on_select=self._role_changed,
        )
        self.department_id = ft.Dropdown(label="所属院系", key="system.department_id")
        self.can_approve = ft.Checkbox(label="可审批例外", key="system.can_approve", visible=False)
        self.teacher_number = ft.TextField(label="教师工号", width=220, key="system.teacher_number")
        self.teacher_info = ft.Text(color=MUTED, key="system.teacher_info")
        self.refresh_button = ft.Button(
            "刷新", icon=ft.Icons.REFRESH, key="system.refresh", on_click=self.load
        )
        self.create_button = ft.FilledButton(
            "创建账号",
            icon=ft.Icons.PERSON_ADD,
            key="system.create",
            on_click=self.create,
        )
        self.roles_button = ft.FilledButton(
            "保存角色",
            icon=ft.Icons.MANAGE_ACCOUNTS,
            key="system.roles",
            on_click=self.ask_roles,
            visible=False,
        )
        self.reset_button = ft.Button(
            "重置密码",
            icon=ft.Icons.PASSWORD,
            key="system.reset",
            on_click=self.ask_reset,
            visible=False,
        )
        self.status_button = ft.Button(
            "停用账号",
            icon=ft.Icons.PERSON_OFF,
            key="system.status",
            on_click=self.ask_status,
            visible=False,
        )
        self.new_button = ft.TextButton(
            "返回新建",
            on_click=self.clear_selection,
            key="system.new",
            visible=False,
        )
        self.bind_button = ft.Button(
            "关联教师",
            icon=ft.Icons.LINK,
            key="system.bind",
            on_click=self.ask_bind,
        )
        self.unbind_button = ft.TextButton(
            "解除关联",
            key="system.unbind",
            on_click=self.ask_unbind,
        )
        self.profile_host = ft.Column(
            [
                ft.Divider(),
                self.teacher_info,
                ft.Row([self.teacher_number, self.bind_button, self.unbind_button], wrap=True),
            ],
            visible=False,
        )
        for entry in (
            self.username,
            self.temporary_password,
            self.role,
            self.department_id,
            self.assignment,
            self.can_approve,
        ):
            entry.col = {"xs": 12, "md": 6, "xl": 4}
        for picker in (self.role, self.department_id, self.assignment):
            picker.width = 980  # ResponsiveRow constrains this to the available column width.
            picker.expanded_insets = ft.Padding.all(0)
        self.search = ft.TextField(
            label="用户名、姓名或工号",
            prefix_icon=ft.Icons.SEARCH,
            key="system.search",
            expand=True,
            on_change=self.search_rows,
        )
        self.root = ft.Column(
            [
                ft.Text("系统管理", size=27, weight=ft.FontWeight.BOLD),
                ft.Text(
                    "管理账号的角色和院系。教师账号关联档案后即可查看本人的答辩安排。", color=MUTED
                ),
                self.feedback.control,
                panel(
                    ft.Row([self.editor_title, self.new_button], wrap=True),
                    ft.ResponsiveRow(
                        [
                            self.username,
                            self.temporary_password,
                            self.assignment,
                            self.role,
                            self.department_id,
                            self.can_approve,
                        ],
                        run_spacing=16,
                    ),
                    ft.Row(
                        [
                            self.create_button,
                            self.roles_button,
                            self.reset_button,
                            self.status_button,
                        ],
                        wrap=True,
                    ),
                    self.profile_host,
                ),
                panel(ft.Row([self.search, self.refresh_button]), self.table_host),
            ],
            key="system.root",
        )
        self._render_rows()

    def _role_label(self, assignment: dict[str, Any]) -> str:
        role = str(assignment.get("role"))
        title = ROLE_LABELS.get(role, "未识别角色")
        if role != "system_admin":
            name = self.departments.get(str(assignment.get("department_id")), "院系未配置")
            title = f"{name} · {title}"
        if assignment.get("can_approve_exceptions"):
            title += "（可审批例外）"
        return title

    def _role_changed(self) -> None:
        self.department_id.visible = self.role.value != "system_admin"
        self.can_approve.visible = self.role.value == "academic_admin"
        if not self.can_approve.visible:
            self.can_approve.value = False
        self.department_id.error_text = None
        self.role.error_text = None
        update_control(self.root)

    def _role_payload(self) -> list[dict[str, Any]]:
        role = self.role.value or "teacher"
        edit = {
            "role": role,
            "department_id": self.department_id.value if role != "system_admin" else None,
            "can_approve_exceptions": role == "academic_admin" and bool(self.can_approve.value),
        }
        roles = list(self.selected["roles"]) if self.selected else []
        if roles:
            roles[int(self.assignment.value or "0")] = edit
            return roles
        return [edit]

    def _change_assignment(self) -> None:
        if not self.selected or not self.selected.get("roles"):
            return
        role = self.selected["roles"][int(self.assignment.value or "0")]
        self.role.value = role["role"]
        self.department_id.value = role.get("department_id")
        self.can_approve.value = bool(role.get("can_approve_exceptions"))
        self._role_changed()

    def clear_selection(self) -> None:
        self.selected = None
        self.username.read_only = False
        self.username.value = self.temporary_password.value = self.teacher_number.value = ""
        self.temporary_password.label = "临时密码（至少 12 位）"
        self.editor_title.value = "新建账号"
        self.assignment.visible = self.profile_host.visible = self.new_button.visible = False
        self.roles_button.visible = self.status_button.visible = self.reset_button.visible = False
        self.create_button.visible = True
        self.role.value = "teacher"
        self.department_id.value = None
        self.can_approve.value = False
        self.feedback.clear()
        clear_field_errors(self._fields())
        self._render_rows()
        self._role_changed()

    def _fields(self) -> dict[str, ft.TextField | ft.Dropdown]:
        return {
            "username": self.username,
            "temporary_password": self.temporary_password,
            "roles": self.role,
            "department_id": self.department_id,
            "employee_number": self.teacher_number,
        }

    def select(self, user: dict[str, Any]) -> None:
        clear_field_errors(self._fields())
        self.selected = user
        self.new_button.visible = self.roles_button.visible = True
        self.reset_button.visible = self.status_button.visible = True
        self.create_button.visible = False
        self.editor_title.value = "编辑账号"
        self.username.read_only = True
        self.username.value = user["username"]
        self.temporary_password.value = ""
        self.temporary_password.label = "重置密码（留空自动生成）"
        roles = user.get("roles", [])
        self.assignment.visible = len(roles) > 1
        self.assignment.options = [
            ft.DropdownOption(key=str(i), text=self._role_label(role))
            for i, role in enumerate(roles)
        ]
        self.assignment.value = "0" if roles else None
        self.status_button.content = "停用账号" if user.get("is_active") else "启用账号"
        self.status_button.disabled = bool(self.session and user["id"] == self.session.user_id)
        self.teacher_number.value = user.get("teacher_number") or ""
        profile = self._profile_label(user)
        self.teacher_info.value = f"教师档案  ·  {profile}"
        has_teacher = any(r.get("role") == "teacher" for r in roles)
        self.profile_host.visible = has_teacher or bool(user.get("teacher_number"))
        linked = bool(user.get("teacher_number"))
        self.bind_button.visible = has_teacher and not linked
        self.unbind_button.visible = linked
        self.teacher_number.visible = not linked
        self.feedback.show(f"正在编辑 {user['username']}")
        self._change_assignment()
        self._render_rows()
        update_control(self.root)

    @staticmethod
    def _profile_label(user: dict[str, Any]) -> str:
        if number := user.get("teacher_number"):
            return f"{number}  {user.get('teacher_name') or ''}".strip()
        return "未关联" if any(r.get("role") == "teacher" for r in user.get("roles", [])) else "—"

    def _select_handler(self, user: dict[str, Any]) -> Callable[[], Awaitable[None]]:
        async def edit() -> None:
            self.select(user)
            await reveal_top(self.root)

        return edit

    def search_rows(self) -> None:
        self.page_index = 1
        self._render_rows()
        update_control(self.root)

    async def _change_page(self, page: int) -> None:
        self.page_index = page
        self._render_rows()
        update_control(self.root)

    def _render_rows(self) -> None:
        term = (self.search.value or "").strip().casefold()
        rows = [
            user
            for user in self.rows
            if term in f"{user['username']} {self._profile_label(user)}".casefold()
        ]
        if not rows:
            self.table_host.controls = [ft.Text("没有匹配的账号" if term else "暂无账号")]
            return
        start = (self.page_index - 1) * self.PAGE_SIZE
        table = ft.DataTable(
            columns=[
                ft.DataColumn(label=label)
                for label in (
                    "用户名",
                    "角色与院系",
                    "教师档案",
                    "账号状态",
                    "登录要求",
                    "操作",
                )
            ],
            rows=[
                ft.DataRow(
                    cells=[
                        ft.DataCell(ft.Text(user["username"])),
                        ft.DataCell(
                            ft.Text(
                                "、".join(self._role_label(r) for r in user["roles"]),
                                max_lines=2,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            )
                        ),
                        ft.DataCell(ft.Text(self._profile_label(user))),
                        ft.DataCell(ft.Text("已启用" if user.get("is_active") else "已停用")),
                        ft.DataCell(
                            ft.Text("须改密" if user.get("must_change_password") else "正常")
                        ),
                        ft.DataCell(ft.TextButton("编辑", on_click=self._select_handler(user))),
                    ],
                    selected=bool(self.selected and self.selected["id"] == user["id"]),
                    on_select_change=self._select_handler(user),
                )
                for user in rows[start : start + self.PAGE_SIZE]
            ],
            show_checkbox_column=False,
        )
        self.table_host.controls = [
            wide_table(table, minimum=850),
            page_controls(
                page=self.page_index,
                page_size=self.PAGE_SIZE,
                total=len(rows),
                change=self._change_page,
                key="system.paging",
            ),
        ]

    async def load(self) -> None:
        if self.root.disabled:
            return
        self.root.disabled = True
        self.feedback.clear()
        update_control(self.root)
        try:
            departments = await all_records(self.workflow.client, "departments")
            self.rows = await self.workflow.list_users()
            self.departments = {d["id"]: option_name(d) for d in departments}
            self.page_index = 1
            self.clear_selection()
            set_options(self.department_id, departments, auto_select=True)
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        finally:
            self.root.disabled = False
            update_control(self.root)

    async def _save(self, action: Callable[[], Awaitable[dict[str, Any]]], success: str) -> None:
        if self.root.disabled:
            return
        self.root.disabled = True
        update_control(self.root)
        try:
            updated = await action()
        except ApiError as error:
            bind_api_error(error, self._fields(), self.feedback)
        else:
            self.rows = [updated, *(u for u in self.rows if u["id"] != updated["id"])]
            self.page_index = 1
            self.search.value = ""
            self.select(updated)
            self.feedback.show(success)
        finally:
            self.root.disabled = False
            update_control(self.root)

    def _valid_role(self) -> bool:
        if (
            self.selected
            and self.session
            and self.session.user_id == self.selected["id"]
            and not any(role["role"] == "system_admin" for role in self._role_payload())
        ):
            self.role.error_text = "请保留当前账号的系统管理员角色"
            update_control(self.root)
            return False
        if self.role.value != "system_admin" and not self.department_id.value:
            self.department_id.error_text = "请选择所属院系"
            update_control(self.root)
            return False
        return True

    async def create(self) -> None:
        if self.selected or not self._valid_role():
            return
        payload = {
            "username": (self.username.value or "").strip(),
            "temporary_password": self.temporary_password.value,
            "roles": self._role_payload(),
        }
        await self._save(
            lambda: self.workflow.create_user(payload),
            "账号已创建，可继续关联教师档案。" if self.role.value == "teacher" else "账号已创建。",
        )

    def _confirm(self, title: str, note: str, handler: Callable[[], Awaitable[None]]) -> None:
        if not self.selected:
            return
        target = self.selected

        async def submit() -> None:
            self.page.pop_dialog()
            if target is self.selected:
                await handler()

        self.page.show_dialog(
            ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=title,
                content=ft.Text(f"账号 {target['username']}\n{note}"),
                actions=[
                    ft.TextButton("取消", on_click=self.page.pop_dialog),
                    ft.FilledButton("确定", on_click=submit),
                ],
            )
        )

    def ask_bind(self) -> None:
        number = (self.teacher_number.value or "").strip()
        if not number or (self.selected and number == self.selected.get("teacher_number")):
            self.teacher_number.error = "请输入需要关联的新工号"
            update_control(self.root)
            return
        self._confirm(
            "确认关联教师档案",
            f"关联工号 {number} 后，该账号可查看这位教师的答辩安排。",
            lambda: self.bind_teacher(number),
        )

    def ask_unbind(self) -> None:
        if self.selected and self.selected.get("teacher_number"):
            self._confirm(
                "确认解除关联",
                "解除后，该账号将无法查看该教师的安排。",
                lambda: self.bind_teacher(None),
            )

    async def bind_teacher(self, number: str | None) -> None:
        if self.selected:
            user_id = self.selected["id"]
            await self._save(
                lambda: self.workflow.bind_teacher(user_id, number),
                "教师档案已关联" if number else "已解除教师档案关联",
            )

    def ask_roles(self) -> None:
        if self._valid_role():
            self._confirm("确认修改角色", "保存后该账号的权限将发生变化。", self.save_roles)

    async def save_roles(self) -> None:
        if self.selected and self._valid_role():
            user_id = self.selected["id"]
            roles = self._role_payload()
            await self._save(
                lambda: self.workflow.replace_roles(user_id, roles), "角色和院系已更新"
            )

    def ask_status(self) -> None:
        if self.selected and not self.status_button.disabled:
            self._confirm(
                "确认修改账号状态",
                "停用后该账号将无法登录。"
                if self.selected.get("is_active")
                else "启用后该账号可以重新登录。",
                self.toggle_status,
            )

    async def toggle_status(self) -> None:
        if self.selected and not self.status_button.disabled:
            user_id = self.selected["id"]
            active = not self.selected.get("is_active")
            await self._save(
                lambda: self.workflow.set_status(user_id, active),
                "账号已启用" if active else "账号已停用",
            )

    def ask_reset(self) -> None:
        self._confirm(
            "确认重置密码", "原密码将立即失效，用户下次登录需要修改密码。", self.reset_password
        )

    async def reset_password(self) -> None:
        if not self.selected or self.root.disabled:
            return
        self.root.disabled = True
        update_control(self.root)
        try:
            result = await self.workflow.reset_password(
                self.selected["id"], self.temporary_password.value or None
            )
        except ApiError as error:
            bind_api_error(error, self._fields(), self.feedback)
        else:
            self.temporary_password.value = ""
            self.selected["must_change_password"] = True
            self._render_rows()
            self.page.show_dialog(
                ft.AlertDialog(
                    modal=True,
                    scrollable=True,
                    title="临时密码（仅显示一次）",
                    content=ft.Text(str(result["temporary_password"]), selectable=True),
                    actions=[ft.Button("我已保存", on_click=self.page.pop_dialog)],
                )
            )
        finally:
            self.root.disabled = False
            update_control(self.root)


def system_admin_view(
    page: ft.Page, client: ApiClient, session: SessionState | None = None
) -> ft.Control:
    view = SystemAdminView(page, client, session)
    page.run_task(view.load)
    return view.root
