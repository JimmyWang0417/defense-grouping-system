from __future__ import annotations

import asyncio
from typing import Any

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.lookup import all_records, set_options
from defense_grouping.client.components.view_state import (
    ViewFeedback,
    bind_api_error,
    set_busy,
    update_control,
)
from defense_grouping.client.theme import MUTED, PRIMARY, panel

IMPORT_KINDS = ("student", "teacher", "course", "leave", "room", "slot")
IMPORT_LABELS = {
    "student": "学生",
    "teacher": "教师",
    "course": "课程占用",
    "leave": "请假记录",
    "room": "教室",
    "slot": "答辩时段",
}


SHEET_NAMES = {"student": "学生信息", "teacher": "教师信息", "room": "教室信息"}
STATUS_LABELS = {
    "pending": "等待预检",
    "running": "预检中",
    "failed": "预检未通过",
    "ready": "预检通过",
    "confirmed": "导入完成",
}


class ImportWorkflow:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    async def download_template(self, kind: str) -> bytes:
        if kind not in IMPORT_KINDS:
            raise ValueError("未知导入模板")
        return await self.client.request_bytes("GET", f"/api/v1/imports/templates/{kind}")

    async def download_records(self, kind: str, department_id: str) -> bytes:
        if kind not in IMPORT_KINDS:
            raise ValueError("未知资料类型")
        return await self.client.request_bytes(
            "GET", f"/api/v1/imports/records/{kind}", params={"department_id": department_id}
        )

    async def preflight(
        self,
        kind: str,
        filename: str,
        content: bytes,
        *,
        department_id: str | None = None,
    ) -> dict[str, Any]:
        return await self.client.request(
            "POST",
            f"/api/v1/imports/{kind}/preflight",
            params={"department_id": department_id} if department_id else {},
            files={
                "file": (
                    filename,
                    content,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )

    async def preview(self, batch_id: str) -> dict[str, Any]:
        return await self.client.request("GET", f"/api/v1/imports/{batch_id}")

    async def confirm(self, batch_id: str) -> dict[str, Any]:
        return await self.client.request("POST", f"/api/v1/imports/{batch_id}/confirm")


class ImportsView:
    def __init__(self, page: ft.Page, client: ApiClient) -> None:
        self.page = page
        self.workflow = ImportWorkflow(client)
        self.file_picker = ft.FilePicker()
        self.filename: str | None = None
        self.file_content: bytes | None = None
        self.batch_id: str | None = None
        self.preview: dict[str, Any] | None = None
        self.preview_context: tuple[str | None, str | None] | None = None
        self.busy = False
        self.kind = ft.Dropdown(
            width=980,
            expanded_insets=ft.Padding.all(0),
            label="模板类型",
            value="student",
            options=[
                ft.DropdownOption(key=kind, text=IMPORT_LABELS[kind]) for kind in IMPORT_KINDS
            ],
            col={"xs": 12, "md": 5},
            on_select=self.context_changed,
            key="imports.kind",
        )
        self.department_id = ft.Dropdown(
            width=980,
            expanded_insets=ft.Padding.all(0),
            label="导入院系",
            hint_text="请选择院系",
            col={"xs": 12, "md": 7},
            key="imports.department_id",
            on_select=self.context_changed,
            menu_height=300,
        )
        self.sheet_hint = ft.Text(color=MUTED, size=14)
        self._update_hint()
        self.selected_file = ft.Text("尚未选择文件", key="imports.selected_file")
        self.summary = ft.Text(
            "请先选择文件。预检通过后，即可核对数量并确认导入。", color=MUTED, key="imports.summary"
        )
        self.issue_host = ft.Column(
            key="imports.issues", horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        self.feedback = ViewFeedback(key="imports.feedback")
        self.download_button = ft.Button(
            "下载模板",
            icon=ft.Icons.DOWNLOAD,
            key="imports.download",
            on_click=self.save_template,
        )
        self.records_button = ft.Button(
            "下载已有数据",
            icon=ft.Icons.EDIT_DOCUMENT,
            key="imports.records",
            on_click=self.save_records,
            tooltip="下载本院已有的资料，在白色单元格中修改",
        )
        self.choose_button = ft.FilledButton(
            "选择文件并预检",
            icon=ft.Icons.UPLOAD_FILE,
            key="imports.choose",
            on_click=self.choose_and_preflight,
        )
        self.confirm_button = ft.FilledButton(
            "确认导入",
            icon=ft.Icons.CHECK,
            disabled=True,
            key="imports.confirm",
            on_click=self.confirm,
        )
        self.root = ft.Column(
            controls=[
                ft.Row(
                    [
                        ft.Text("数据导入", size=26, weight=ft.FontWeight.BOLD),
                        ft.Button(
                            "改已发布方案",
                            icon=ft.Icons.EVENT_NOTE_OUTLINED,
                            on_click=self.go_to_plans,
                            key="imports.plans",
                        ),
                    ],
                    wrap=True,
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                ft.Text(
                    "要改分组总表、评委或学生分组，请点「改已发布方案」。下方用于修改名册、场地与时间等基础资料。",
                    color=MUTED,
                ),
                panel(
                    ft.Text("1   改基础资料", size=17, weight=ft.FontWeight.W_600),
                    ft.ResponsiveRow([self.kind, self.department_id], run_spacing=14),
                    self.sheet_hint,
                    ft.Row(
                        [self.records_button, self.download_button, self.choose_button],
                        wrap=True,
                        run_spacing=8,
                    ),
                    self.selected_file,
                ),
                self.feedback.control,
                panel(
                    ft.Text("2   核对导入结果", size=17, weight=ft.FontWeight.W_600),
                    self.summary,
                    self.issue_host,
                    ft.Row([self.confirm_button]),
                ),
            ],
            spacing=15,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            key="imports.root",
        )

    async def go_to_plans(self) -> None:
        await self.page.push_route("/plans?excel=1")

    def _update_hint(self) -> None:
        kind = self.kind.value or "student"
        sheet = SHEET_NAMES.get(kind, IMPORT_LABELS[kind])
        detail = {
            "course": "课程按北京时间修改，改动后清空旧节次标记。新增可填日期或教学周（如 202601-第16周），未设置作息时沿用原有的 12 节课时间。",
            "room": "有教室开放时间时，工作簿内还有「修改开放时段」表。",
            "slot": "已被方案使用的时段受保护，改正式安排请到「方案管理」。",
        }.get(kind, "")
        self.sheet_hint.value = (
            "改原记录请下载已有数据，保留灰色列，只改白色单元格。"
            f"新增请下载模板，填「{sheet}」表。{detail}支持 .xlsx，最大 20 MB。"
        )

    async def load_departments(self) -> None:
        self.records_button.disabled = self.choose_button.disabled = True
        update_control(self.root)
        try:
            departments = await all_records(self.workflow.client, "departments")
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        else:
            set_options(self.department_id, departments, auto_select=True)
            if not self.department_id.options:
                self.feedback.show("没有可用院系，请联系系统管理员。", error=True)
        finally:
            self.records_button.disabled = (
                self.choose_button.disabled
            ) = not self.department_id.options
            update_control(self.root)

    def context_changed(self) -> None:
        self._update_hint()
        self.preview_context = None
        self.preview = None
        self.batch_id = None
        self.filename = None
        self.file_content = None
        self.confirm_button.disabled = True
        self.selected_file.value = "尚未选择文件"
        self.summary.color = MUTED
        self.summary.value = "请先选择文件。预检通过后，即可核对数量并确认导入。"
        self.issue_host.controls = []
        self.department_id.error_text = None
        self.feedback.clear()
        update_control(self.root)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.kind.disabled = self.department_id.disabled = busy
        set_busy((self.download_button, self.choose_button, self.records_button), busy)
        self.confirm_button.disabled = busy or not self._can_confirm()
        update_control(self.root)

    def set_selected_file(self, filename: str, content: bytes) -> None:
        self.preview_context = None
        self.summary.color = MUTED
        self.summary.value = "尚未预检"
        self.issue_host.controls = []
        self.filename = filename
        self.file_content = content
        self.selected_file.value = f"已选择：{filename}（{len(content)} 字节）"
        self.batch_id = None
        self.preview = None
        self.confirm_button.disabled = True

    async def choose_file(self) -> bool:
        files = await self.file_picker.pick_files(
            dialog_title="选择 Excel 文件",
            file_type=ft.FilePickerFileType.CUSTOM,
            allowed_extensions=["xlsx"],
            allow_multiple=False,
            with_data=True,
        )
        if not files:
            return False
        selected = files[0]
        content = selected.bytes
        if not isinstance(content, bytes):
            self.feedback.show("没有读取到文件内容，请重新选择文件", error=True)
            update_control(self.root)
            return False
        self.set_selected_file(selected.name, content)
        update_control(self.root)
        return True

    async def choose_and_preflight(self) -> None:
        if self.busy:
            return
        if not self.department_id.value:
            self.department_id.error_text = "请选择要导入的院系"
            update_control(self.root)
            return
        if await self.choose_file():
            await self.run_preflight()

    async def run_preflight(self) -> None:
        if self.filename is None or self.file_content is None:
            self.feedback.show("请先选择 .xlsx 文件", error=True)
            update_control(self.root)
            return
        if self.busy:
            return
        context = (self.kind.value, self.department_id.value)
        self.preview_context = None
        self.batch_id = None
        self.preview = None
        self._set_busy(True)
        self.feedback.clear()
        self.issue_host.controls = []
        self.summary.value = "正在预检……"
        update_control(self.root)
        try:
            result = await self.workflow.preflight(
                self.kind.value or "student",
                self.filename,
                self.file_content,
                department_id=self.department_id.value or None,
            )
            if context != (self.kind.value, self.department_id.value):
                return
            self.preview_context = context
            self.batch_id = str(result["id"])
            await self.poll_preview()
        except ApiError as error:
            self.summary.value = "未完成预检"
            bind_api_error(error, {"department_id": self.department_id}, self.feedback)
        finally:
            self._set_busy(False)

    async def poll_preview(self) -> None:
        if self.batch_id is None:
            return
        batch_id = self.batch_id
        for _attempt in range(120):
            preview = await self.workflow.preview(batch_id)
            if self.batch_id != batch_id:
                return
            self.preview = preview
            self._render_preview()
            update_control(self.root)
            if preview.get("status") in {"ready", "failed", "confirmed"}:
                return
            await asyncio.sleep(0.25)
        self.summary.value = "预检超时"
        self.feedback.show("预检等待超时，请稍后重新选择文件。", error=True)

    def _can_confirm(self) -> bool:
        if self.preview_context != (self.kind.value, self.department_id.value):
            return False
        if self.preview is None or self.preview.get("status") != "ready":
            return False
        issues = self.preview.get("issues", [])
        return not any(
            isinstance(issue, dict) and issue.get("severity") == "error" for issue in issues
        )

    def _render_preview(self) -> None:
        if self.preview is None:
            return
        status = self.preview.get("status", "")
        self.summary.value = (
            f"{STATUS_LABELS.get(status, '预检中')}   ·   "
            f"新增 {self.preview.get('creates', 0)}    "
            f"更新 {self.preview.get('updates', 0)}    "
            f"不变 {self.preview.get('unchanged', 0)}"
        )
        self.summary.color = "#B42318" if status == "failed" else PRIMARY
        issues = self.preview.get("issues", [])
        if not isinstance(issues, list) or not issues:
            self.issue_host.controls = []
            if status == "ready":
                changes = self.preview.get("changes", [])
                self.issue_host.controls = [
                    ft.Text(
                        "核对改动后点击「确认导入」。"
                        if changes
                        else "核对数量后点击「确认导入」写入数据。",
                        color=MUTED,
                    ),
                    *[ft.Text(str(line), selectable=True) for line in changes[:50]],
                ]
                if len(changes) > 50:
                    self.issue_host.controls.append(
                        ft.Text(f"共 {len(changes)} 项改动，此处列出前 50 项。", color=MUTED)
                    )
            return
        self.issue_host.controls = [
            ft.Text(
                f"发现 {len(issues)} 个问题，请修改文件后重新预检。", weight=ft.FontWeight.W_600
            )
        ]
        for issue in issues[:50]:
            location = " · ".join(
                str(value)
                for value in (
                    issue.get("sheet"),
                    f"第 {issue['row']} 行" if issue.get("row") else "",
                    issue.get("field"),
                )
                if value
            )
            if issue.get("code") in {"exported_plan", "wrong_sheet"}:
                location = "请选择对应的导入模板"
            color = "#B42318" if issue.get("severity") == "error" else "#945700"
            self.issue_host.controls.append(
                ft.Container(
                    ft.Column(
                        [
                            ft.Text(location, color=color, size=13, weight=ft.FontWeight.W_600),
                            ft.Text(str(issue.get("message", "")), selectable=True),
                        ],
                        spacing=5,
                        tight=True,
                    ),
                    padding=12,
                    bgcolor="#FFF5F2",
                    border_radius=9,
                )
            )
        if len(issues) > 50:
            self.issue_host.controls.append(
                ft.Text("仅展示前 50 个问题。请分批修正并重新预检。", color=MUTED)
            )

    async def confirm(self) -> None:
        if self.busy or self.batch_id is None or not self._can_confirm():
            return
        self._set_busy(True)
        try:
            result = await self.workflow.confirm(self.batch_id)
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        else:
            self.preview = result
            self._render_preview()
            self.feedback.show("导入完成")
        finally:
            self._set_busy(False)

    async def save_template(self) -> None:
        await self._download(existing=False)

    async def save_records(self) -> None:
        if not self.department_id.value:
            self.department_id.error_text = "请先选择院系"
            update_control(self.root)
            return
        await self._download(existing=True)

    async def _download(self, *, existing: bool) -> None:
        if self.busy:
            return
        self._set_busy(True)
        self.feedback.clear()
        update_control(self.root)
        try:
            kind = self.kind.value or "student"
            content = (
                await self.workflow.download_records(kind, str(self.department_id.value))
                if existing
                else await self.workflow.download_template(kind)
            )
            destination = await self.file_picker.save_file(
                dialog_title="保存已有数据" if existing else "保存导入模板",
                file_name=f"修改{IMPORT_LABELS[kind]}.xlsx"
                if existing
                else f"{IMPORT_LABELS[kind]}导入模板.xlsx",
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["xlsx"],
                src_bytes=content,
            )
            if destination:
                self.feedback.show(f"文件已保存到 {destination}")
            elif self.page.web:
                self.feedback.show(
                    "请在浏览器下载记录中打开文件。改好并保存后，点「选择文件并预检」。"
                )
        except ApiError as error:
            bind_api_error(error, {}, self.feedback)
        finally:
            self._set_busy(False)


def imports_view(page: ft.Page, client: ApiClient) -> ft.Control:
    view = ImportsView(page, client)
    page.run_task(view.load_departments)
    return view.root
