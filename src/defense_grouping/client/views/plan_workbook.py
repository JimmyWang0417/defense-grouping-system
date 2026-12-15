"""Review a plan workbook before creating an independent draft."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.scrolling import dialog_body
from defense_grouping.client.components.view_state import update_control
from defense_grouping.client.theme import INK, MUTED, PRIMARY, TINT

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class PlanWorkbookDialog:
    def __init__(
        self,
        page: ft.Page,
        client: ApiClient,
        file_picker: ft.FilePicker,
        plan: dict[str, Any],
        on_created: Callable[[str, int], Awaitable[None]],
    ) -> None:
        self.page = page
        self.client = client
        self.picker = file_picker
        self.plan_id = str(plan["id"])
        self.on_created = on_created
        self.pending: tuple[str, bytes] | None = None
        self.busy = False
        self.filename = ft.Text("选择刚刚导出并改好的 .xlsx 文件。", color=MUTED, size=14)
        self.message = ft.Text(color=INK, weight=ft.FontWeight.W_600, visible=False)
        self.results = ft.Column(spacing=9)
        self.choose = ft.FilledButton(
            "选择文件并预检",
            icon=ft.Icons.UPLOAD_FILE,
            key="plans.excel.choose",
            on_click=self.choose_file,
        )
        self.confirm = ft.FilledButton(
            "另存为新草稿",
            disabled=True,
            icon=ft.Icons.SAVE_OUTLINED,
            key="plans.excel.confirm",
            on_click=self.create_draft,
        )
        self.cancel = ft.Button("取消", on_click=self.close)
        self.help = ft.Container(
            ft.Column(
                [
                    ft.Text(
                        "按原表复制组号。只改下列内容，保留其他列与表头。",
                        color=PRIMARY,
                        weight=ft.FontWeight.BOLD,
                    ),
                    ft.Text(
                        "改时间或教室　打开「分组总表」，填日期、开始、结束或教室。教室沿用“校区/楼宇/门牌”的格式。",
                        color=INK,
                    ),
                    ft.Text("调学生　打开「学生安排」，修改学号对应的组号。", color=INK),
                    ft.Text("调评委　打开「教师安排」，修改组号或“是否组长”。", color=INK),
                ],
                spacing=9,
                tight=True,
            ),
            bgcolor=TINT,
            padding=15,
            border_radius=12,
        )
        self.form = ft.Column(
            [
                ft.Text("预检只列出变化。另存草稿后，还需要重新校验和发布。", color=MUTED),
                self.help,
                ft.Row([self.choose], wrap=True),
                self.filename,
                self.message,
                self.results,
            ],
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=13,
        )
        self.dialog = ft.AlertDialog(
            title=ft.Text(
                f"用 Excel 改第 {plan['version_number']} 版方案", size=20, weight=ft.FontWeight.BOLD
            ),
            content=dialog_body(self.form, width=615),
            modal=True,
            actions=[self.cancel, self.confirm],
            inset_padding=ft.Padding.symmetric(horizontal=12, vertical=12),
        )

    def close(self) -> None:
        if not self.busy:
            self.pending = None
            self.page.pop_dialog()

    def _lock(self, value: bool) -> None:
        self.busy = value
        self.cancel.disabled = self.choose.disabled = value
        self.confirm.disabled = value or self.pending is None
        update_control(self.dialog)

    def _feedback(self, text: str, *, error: bool = False) -> None:
        self.message.value = text
        self.message.color = "#B42318" if error else PRIMARY
        self.message.visible = True

    async def choose_file(self) -> None:
        if self.busy:
            return
        self._lock(True)
        try:
            files = await self.picker.pick_files(
                dialog_title="选择修改后的答辩方案",
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["xlsx"],
                allow_multiple=False,
                with_data=True,
            )
            if not files:
                return
            file = files[0]
            self.pending = None
            self.results.controls = []
            self.filename.value = file.name
            self.help.visible = False
            if not file.bytes or not file.name.lower().endswith(".xlsx"):
                self._feedback("请重新选择有内容的 .xlsx 文件。", error=True)
                return
            if len(file.bytes) > 20 * 1024 * 1024:
                self._feedback("文件太大，请选择不超过 20 MB 的工作簿。", error=True)
                return
            await self._send((file.name, file.bytes), confirm=False)
        finally:
            self._lock(False)

    async def _send(self, upload: tuple[str, bytes], *, confirm: bool) -> tuple[str, int] | None:
        action = "confirm" if confirm else "preview"
        self._feedback("正在保存草稿……" if confirm else "正在核对版本、人员和时间……")
        update_control(self.dialog)
        self.pending = None
        try:
            response = await self.client.request(
                "POST",
                f"/api/v1/plans/{self.plan_id}/excel/{action}",
                files={"file": (*upload, XLSX)},
            )
        except ApiError as error:
            self._feedback(error.message, error=True)
            self.results.controls = []
            self.help.visible = True
            return None
        issues = response.get("issues", [])
        changes = response.get("changes", [])
        self.results.controls = [
            ft.Text(f"{index}.  {text}", color="#B42318" if issues else INK, selectable=True)
            for index, text in enumerate(issues or changes, 1)
        ]
        if issues:
            self._feedback(f"请先修正以下 {len(issues)} 个问题，再选择文件预检。", error=True)
        elif confirm:
            if response.get("draft_id") and response.get("version_number"):
                return str(response["draft_id"]), int(response["version_number"])
            self._feedback("没有生成新草稿，请刷新并核对版本。", error=True)
        elif not changes:
            self.help.visible = True
            self._feedback("内容和已发布版一致，无需新建草稿。")
        else:
            self.pending = upload
            self._feedback(f"发现 {len(changes)} 项变化。请核对后再保存，当前发布版会保留。")
        return None

    async def create_draft(self) -> None:
        if self.busy or not self.pending:
            return
        self._lock(True)
        created = await self._send(self.pending, confirm=True)
        if not created:
            self._lock(False)
            return
        self.page.pop_dialog()
        await self.on_created(*created)
