from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.lookup import (
    Row,
    all_records,
    option_name,
    page_controls,
    set_options,
)
from defense_grouping.client.components.view_state import (
    FormControl,
    ViewFeedback,
    bind_api_error,
    clear_field_errors,
    update_control,
)
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import BORDER, INK, MUTED, PRIMARY, TINT, WHITE, panel
from defense_grouping.client.views.availability import BEIJING, STATUS_LABELS, local_time

CONSTRAINTS = {
    "advisor_conflict": ("导师回避", "teacher_student", "选择学生后，系统自动带出该生导师。"),
    "course_conflict": ("课程冲突", "person_slot", "仅允许所选人员在指定答辩时段与课程重叠。"),
    "leave_conflict": ("请假冲突", "person_slot", "仅允许所选人员在指定请假时段参加答辩。"),
    "workload_limit": ("教师工作量上限", "teacher", "仅允许所选教师在本次活动中超过工作量上限。"),
}
SCOPE_FIELDS = {
    "teacher_student": ("student_id", "teacher_id"),
    "person_slot": ("person_id", "slot_id"),
    "teacher": ("teacher_id",),
}
SUBJECTS = {
    "student_id": "学生",
    "teacher_id": "教师",
    "person_id": "教师或学生",
    "slot_id": "答辩时段",
}
DATES = "%Y-%m-%d %H:%M"
PAGE_SIZE = 6


def _server_time(value: str | None) -> datetime | None:
    if value:
        try:
            return local_time(value, from_server=True)
        except ValueError:
            pass
    return None


def _expired(row: Row) -> bool:
    expires = _server_time(row.get("expires_at"))
    return expires is not None and expires <= datetime.now(BEIJING)


def available_exception_actions(
    exception: dict[str, Any], session: SessionState
) -> tuple[str, ...]:
    status = exception.get("status")
    requester_id = exception.get("requester_id")
    if status in {"pending", "approved"} and requester_id == session.user_id:
        return ("revoke",)
    if exception.get("can_approve_exceptions") is False:
        return ()
    if status == "pending":
        return ("reject",) if _expired(exception) else ("approve", "reject")
    if status == "approved":
        return ("revoke",)
    return ()


class ApprovalWorkflow:
    def __init__(self, client: ApiClient, session: SessionState) -> None:
        self.client = client
        self.session = session

    async def list(self, activity_id: str) -> list[dict[str, Any]]:
        return await self.client.request_list(
            "GET", "/api/v1/exceptions", params={"activity_id": activity_id}
        )

    async def request_exception(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.client.request("POST", "/api/v1/exceptions", json=payload)

    async def act(self, exception: dict[str, Any], action: str) -> dict[str, Any]:
        if action not in available_exception_actions(exception, self.session):
            raise PermissionError("当前用户不能执行此审批操作")
        return await self.client.request("POST", f"/api/v1/exceptions/{exception['id']}/{action}")


class ApprovalsView:
    def __init__(self, page: ft.Page, client: ApiClient, session: SessionState) -> None:
        self.page = page
        self.session = session
        self.workflow = ApprovalWorkflow(client, session)
        self.rows: list[Row] = []
        self.students: dict[str, Row] = {}
        self.labels: dict[str, str] = {}
        self.selected: Row | None = None
        self.loaded_activity: str | None = None
        self.busy = False
        self.page_number = 1
        self.constraint_code = ft.Dropdown(
            label="例外类型",
            value="advisor_conflict",
            key="approvals.constraint_code",
            width=980,
            expanded_insets=ft.Padding.all(0),
            col={"xs": 12, "md": 6},
            options=[
                ft.DropdownOption(key=code, text=spec[0]) for code, spec in CONSTRAINTS.items()
            ],
            on_select=self.change_constraint,
        )
        self.pickers = {
            field: ft.Dropdown(
                label=label,
                hint_text="请选择" + label,
                key="approvals." + field,
                menu_height=320,
                width=980,
                expanded_insets=ft.Padding.all(0),
                col={"xs": 12, "md": 6},
            )
            for field, label in SUBJECTS.items()
        }
        self.pickers["student_id"].on_select = self.change_student
        self.reason = ft.TextField(
            label="申请理由（10 至 1000 字）",
            multiline=True,
            min_lines=2,
            max_lines=4,
            hint_text="说明具体冲突、申请例外的原因和已确认的安排",
            key="approvals.reason",
        )
        self.expires_at = ft.TextField(
            label="失效时间（北京时间）",
            hint_text="YYYY-MM-DD HH:MM",
            value=(datetime.now(BEIJING) + timedelta(days=7)).strftime(DATES),
            col={"xs": 12, "md": 6},
            key="approvals.expires_at",
        )
        self.form: dict[str, FormControl] = {
            **self.pickers,
            "constraint_code": self.constraint_code,
            "reason": self.reason,
            "expires_at": self.expires_at,
        }
        self.scope_hint = ft.Text(color=MUTED, size=14, key="approvals.scope_hint")
        self.subjects = ft.ResponsiveRow(run_spacing=14)
        self.feedback = ViewFeedback(key="approvals.feedback")
        self.table_host = ft.Column(
            key="approvals.table",
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=10,
        )
        self.load_button = ft.Button(
            "刷新",
            icon=ft.Icons.REFRESH,
            key="approvals.load",
            on_click=self.load,
        )
        self.create_button = ft.FilledButton(
            "提交申请",
            icon=ft.Icons.SEND_OUTLINED,
            key="approvals.create",
            on_click=self.create,
        )
        self.approve_button = self._action_button("批准", "approve", ft.Icons.CHECK)
        self.reject_button = self._action_button("驳回", "reject", ft.Icons.CLOSE)
        self.revoke_button = self._action_button("撤销", "revoke", ft.Icons.UNDO)
        self.history_title = ft.Text("申请记录", size=17, weight=ft.FontWeight.W_600)
        self.editor = panel(
            ft.Text("发起例外申请", size=17, weight=ft.FontWeight.W_600),
            ft.ResponsiveRow([self.constraint_code, self.expires_at], run_spacing=14),
            self.scope_hint,
            self.subjects,
            self.reason,
            ft.Row(
                [
                    self.create_button,
                    ft.Text("由另一位有审批权限的人员处理。", color=MUTED, size=13),
                ],
                wrap=True,
            ),
        )
        self.root = ft.Column(
            [
                ft.Text("例外审批", size=26, weight=ft.FontWeight.BOLD),
                ft.Text(
                    "例外仅对指定对象生效。教师申请更换答辩时间，请前往「调时审批」。", color=MUTED
                ),
                self.feedback.control,
                panel(
                    ft.Row([self.history_title, self.load_button], wrap=True, spacing=16),
                    self.table_host,
                ),
                self.editor,
            ],
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=15,
            key="approvals.root",
        )
        self.change_constraint()
        self._render_rows()

    @property
    def scope(self) -> str:
        return CONSTRAINTS[self.constraint_code.value or "advisor_conflict"][1]

    def _action_button(self, label: str, action: str, icon: ft.IconData) -> ft.Button:
        async def run() -> None:
            await self.act(action)

        return ft.Button(
            label,
            icon=icon,
            disabled=True,
            key=f"approvals.{action}",
            on_click=run,
            color=PRIMARY if action == "approve" else "#B42318",
        )

    def _sync_actions(self) -> None:
        actions = available_exception_actions(self.selected, self.session) if self.selected else ()
        for name, button in (
            ("approve", self.approve_button),
            ("reject", self.reject_button),
            ("revoke", self.revoke_button),
        ):
            button.visible = name in actions
            button.disabled = self.busy or not button.visible
        self.load_button.disabled = self.busy
        self.editor.disabled = self.busy or not self.loaded_activity
        self.create_button.disabled = self.editor.disabled or any(
            not self.pickers[field].options for field in SCOPE_FIELDS[self.scope]
        )

    def change_constraint(self) -> None:
        clear_field_errors(self.form)
        for picker in self.pickers.values():
            picker.value = None
        fields = SCOPE_FIELDS[self.scope]
        teacher = self.pickers["teacher_id"]
        is_advisor = self.scope == "teacher_student"
        teacher.disabled = is_advisor or not teacher.options
        teacher.col = {"xs": 12, "md": 6} if is_advisor else 12
        teacher.label = "指导教师" if is_advisor else "教师"
        teacher.hint_text = "请先选择学生" if is_advisor else "请选择教师"
        self.subjects.controls = [self.pickers[field] for field in fields]
        self.scope_hint.value = CONSTRAINTS[self.constraint_code.value or "advisor_conflict"][2]
        if self.loaded_activity:
            missing = [SUBJECTS[field] for field in fields if not self.pickers[field].options]
            if missing:
                self.scope_hint.value = (
                    "本活动暂无可选的" + "、".join(missing) + "，请先补充相关资料。"
                )
        self._sync_actions()
        update_control(self.root)

    def change_student(self) -> None:
        student = self.students.get(self.pickers["student_id"].value or "")
        advisor = str(student["advisor_id"]) if student else None
        teacher = self.pickers["teacher_id"]
        teacher.value = advisor if advisor in {choice.key for choice in teacher.options} else None
        self.pickers["student_id"].error_text = None
        teacher.error_text = (
            "该生导师不可用，请核对基础数据" if student and not teacher.value else None
        )
        update_control(self.root)

    def _set_choices(self, teachers: list[Row], students: list[Row], slots: list[Row]) -> None:
        self.students = {str(item["id"]): item for item in students}
        set_options(self.pickers["teacher_id"], teachers)
        set_options(self.pickers["student_id"], students)
        people = [
            {
                "id": item["id"],
                "name": f"{role} · {option_name(item)}",
                "is_active": item.get("is_active", True),
            }
            for role, records in (("教师", teachers), ("学生", students))
            for item in records
        ]
        times = [
            {
                "id": slot["id"],
                "name": f"{slot['date']}  {slot['start_time'][:5]}–{slot['end_time'][:5]}",
            }
            for slot in slots
        ]
        set_options(self.pickers["person_id"], people)
        set_options(self.pickers["slot_id"], times)
        self.labels = {str(item["id"]): item["name"] for item in (*people, *times)}

    def _select_handler(self, row: Row) -> Callable[[], None]:
        return lambda: self.select(row)

    def select(self, exception: Row) -> None:
        if self.busy:
            return
        self.selected = None if self.selected == exception else exception
        self.feedback.clear()
        self._render_rows()
        update_control(self.root)

    def _summary(self, row: Row) -> str:
        fields = SCOPE_FIELDS.get(row.get("subject_type", ""), ())
        return (
            "  /  ".join(
                self.labels.get(str(row.get(field)), SUBJECTS[field] + "已停用或移除")
                for field in fields
            )
            or "未指定对象"
        )

    def _record(self, row: Row) -> ft.Container:
        selected = self.selected == row
        constraint = CONSTRAINTS.get(row.get("constraint_code", ""), ("其他例外", "", ""))[0]
        status = STATUS_LABELS.get(row.get("status", ""), "未知状态")
        if row.get("status") in {"approved", "pending"} and _expired(row):
            status += " · 已失效"
        requester = (
            row.get("requester_name")
            or (self.session.username if row.get("requester_id") == self.session.user_id else None)
            or "教务人员"
        )
        expires = _server_time(row.get("expires_at"))
        when = expires.strftime(DATES) if expires else "时间未知"
        controls: list[ft.Control] = [
            ft.Row(
                [
                    ft.Text(constraint, size=15, weight=ft.FontWeight.W_600, color=INK),
                    ft.Text(status, color=PRIMARY, weight=ft.FontWeight.W_600),
                    ft.Text(f"申请人  {requester}     ·     {when} 失效", color=MUTED, size=13),
                    ft.TextButton(
                        "收起" if selected else "查看详情",
                        icon=ft.Icons.EXPAND_LESS if selected else ft.Icons.EXPAND_MORE,
                        key=f"approvals.select.{row['id']}",
                        on_click=self._select_handler(row),
                    ),
                ],
                wrap=True,
                spacing=18,
            ),
            ft.Text(self._summary(row), color=INK, selectable=True),
        ]
        if selected:
            controls.append(
                ft.Text(f"申请理由    {row.get('reason') or '未填写'}", selectable=True)
            )
            for key, label in (("decided_at", "处理时间"), ("revoked_at", "撤销时间")):
                moment = _server_time(row.get(key))
                if moment:
                    controls.append(ft.Text(f"{label}    {moment.strftime(DATES)}", color=MUTED))
            if row.get("requester_id") == self.session.user_id and row.get("status") == "pending":
                controls.append(ft.Text("这是你提交的申请，请等待另一位审批人处理。", color=MUTED))
            elif (
                row.get("requester_id") != self.session.user_id
                and row.get("status") in {"pending", "approved"}
                and row.get("can_approve_exceptions") is False
            ):
                controls.append(
                    ft.Text(
                        "当前账号没有本院系的例外审批权限。管理员授权后，请刷新申请记录。",
                        color=MUTED,
                        key="approvals.read_only",
                    )
                )
            actions: list[ft.Control] = [
                button
                for button in (self.approve_button, self.reject_button, self.revoke_button)
                if button.visible
            ]
            if actions:
                controls.append(ft.Row(actions, wrap=True))
        return ft.Container(
            ft.Column(controls, spacing=6, tight=True),
            bgcolor=TINT if selected else WHITE,
            border=ft.Border.all(1, PRIMARY if selected else BORDER),
            padding=14,
            border_radius=10,
        )

    async def change_page(self, number: int) -> None:
        if not self.busy:
            self.page_number = number
            self.selected = None
            self._render_rows()
            update_control(self.root)

    def _render_rows(self) -> None:
        self._sync_actions()
        self.history_title.value = f"申请记录  ·  {len(self.rows)} 条"
        if not self.loaded_activity:
            self.table_host.controls = (
                [ft.ProgressBar()]
                if self.busy
                else [
                    ft.Text(
                        "请在顶部选择答辩活动。"
                        if not self.session.selected_activity_id
                        else "请刷新以载入本次活动的申请。",
                        color=MUTED,
                    )
                ]
            )
        elif not self.rows:
            self.table_host.controls = [
                ft.Text("暂无例外申请。需要放宽个别规则时，可在下方提交申请。", color=MUTED)
            ]
        else:
            start = (self.page_number - 1) * PAGE_SIZE
            self.table_host.controls = [
                self._record(row) for row in self.rows[start : start + PAGE_SIZE]
            ]
            if len(self.rows) > PAGE_SIZE:
                self.table_host.controls.append(
                    page_controls(
                        page=self.page_number,
                        total=len(self.rows),
                        page_size=PAGE_SIZE,
                        change=self.change_page,
                        key="approvals",
                    )
                )

    async def load(self) -> None:
        if self.busy:
            return
        activity_id = self.session.selected_activity_id
        self.rows = []
        self.selected = None
        self.loaded_activity = None
        self.page_number = 1
        self.feedback.clear()
        self.busy = bool(activity_id)
        self._render_rows()
        update_control(self.root)
        if not activity_id:
            return
        client = self.workflow.client
        try:
            activities = await all_records(client, "activities")
            activity = next((row for row in activities if str(row["id"]) == activity_id), None)
            if not activity:
                raise ApiError("activity_not_found", "找不到当前活动，请重新选择。", "-")
            department = activity["department_id"]
            teachers = [
                row
                for row in await all_records(client, "teachers")
                if row.get("department_id") == department
            ]
            students = [
                row
                for row in await all_records(client, "students")
                if row.get("department_id") == department
            ]
            slots = await client.request_list("GET", f"/api/v1/activities/{activity_id}/slots")
            rows = await self.workflow.list(activity_id)
            if activity_id != self.session.selected_activity_id:
                return
            self.loaded_activity = activity_id
            self.rows = rows
            self._set_choices(teachers, students, slots)
            self.change_constraint()
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        finally:
            self.busy = False
            self._render_rows()
            update_control(self.root)

    def _payload(self) -> Row | None:
        clear_field_errors(self.form)
        payload: Row = {
            "activity_id": self.loaded_activity,
            "constraint_code": self.constraint_code.value,
            "subject_type": self.scope,
            "reason": self.reason.value.strip(),
        }
        for field in SCOPE_FIELDS[self.scope]:
            picker = self.pickers[field]
            if not picker.value or picker.value not in {choice.key for choice in picker.options}:
                picker.error_text = "请选择" + SUBJECTS[field]
            else:
                payload[field] = picker.value
        if (
            self.scope == "teacher_student"
            and "student_id" in payload
            and str(self.students[payload["student_id"]]["advisor_id"]) != payload.get("teacher_id")
        ):
            self.pickers["teacher_id"].error_text = "请核对该生的导师信息"
        if not 10 <= len(payload["reason"]) <= 1000:
            self.reason.error = "请填写 10 至 1000 字的具体理由"
        try:
            expires = local_time(self.expires_at.value.strip())
            if expires <= datetime.now(BEIJING):
                self.expires_at.error = "失效时间必须晚于当前时间"
            payload["expires_at"] = expires.isoformat()
        except ValueError:
            self.expires_at.error = "请输入北京时间，格式为 YYYY-MM-DD HH:MM"
        if (
            self.reason.error
            or self.expires_at.error
            or any(picker.error_text for picker in self.pickers.values())
        ):
            return None
        return payload

    def _ready(self) -> bool:
        if self.busy:
            return False
        if self.loaded_activity and self.loaded_activity == self.session.selected_activity_id:
            return True
        self.feedback.show("请先选择当前活动并刷新申请记录。", error=True)
        update_control(self.root)
        return False

    async def create(self) -> None:
        if not self._ready():
            return
        self.feedback.clear()
        payload = self._payload()
        if payload is None:
            self.feedback.show("请先修正下方标注的申请信息。", error=True)
            update_control(self.root)
            return
        self.busy = True
        self._sync_actions()
        update_control(self.root)
        try:
            created = await self.workflow.request_exception(payload)
            if self.loaded_activity != self.session.selected_activity_id:
                return
            created["requester_name"] = created.get("requester_name") or self.session.username
            self.rows.insert(0, created)
            self.selected = None
            self.page_number = 1
            self.reason.value = ""
            self.change_constraint()
            self.feedback.show("申请已提交，等待另一位审批人处理。")
        except ApiError as error:
            bind_api_error(error, self.form, self.feedback)
        finally:
            self.busy = False
            self._render_rows()
            update_control(self.root)

    async def act(self, action: str) -> None:
        if not self.selected or not self._ready():
            return
        row = self.selected
        self.busy = True
        self._sync_actions()
        update_control(self.root)
        try:
            updated = await self.workflow.act(row, action)
            if self.loaded_activity != self.session.selected_activity_id:
                return
            updated["requester_name"] = updated.get("requester_name") or row.get("requester_name")
            row.update(updated)
            self.selected = None
            labels = {"approve": "批准", "reject": "驳回", "revoke": "撤销"}
            self.feedback.show(f"已{labels[action]}该申请。")
        except PermissionError as error:
            self.feedback.show(str(error), error=True)
        except ApiError as error:
            # The administrator may revoke authority after the list was rendered.
            if error.code in {"approval_forbidden", "revocation_forbidden"}:
                for item in self.rows:
                    item["can_approve_exceptions"] = False
            bind_api_error(error, {}, self.feedback)
        finally:
            self.busy = False
            self._render_rows()
            update_control(self.root)


def approvals_view(page: ft.Page, client: ApiClient, session: SessionState) -> ft.Control:
    view = ApprovalsView(page, client, session)
    if session.selected_activity_id:
        page.run_task(view.load)
    return view.root
