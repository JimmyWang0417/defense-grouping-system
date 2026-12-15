from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.task_progress import TERMINAL_JOB_STATES, poll_schedule_job
from defense_grouping.client.components.view_state import (
    ViewFeedback,
    bind_api_error,
    parse_float,
    parse_int,
    update_control,
)
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import INK, MUTED, panel

Sleep = Callable[[float], Awaitable[None]]


class SchedulingWorkflow:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    async def start(
        self,
        activity_id: str,
        *,
        seed: int,
        time_limit_seconds: float,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return await self.client.request(
            "POST",
            f"/api/v1/activities/{activity_id}/schedule-jobs",
            headers={"Idempotency-Key": idempotency_key or str(uuid4())},
            json={"seed": seed, "time_limit_seconds": time_limit_seconds},
        )

    async def wait(
        self,
        job_id: str,
        *,
        sleep: Sleep = asyncio.sleep,
        on_update: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        return await poll_schedule_job(self.client, job_id, sleep=sleep, on_update=on_update)

    async def cancel(self, job_id: str) -> dict[str, Any]:
        return await self.client.request("DELETE", f"/api/v1/schedule-jobs/{job_id}")


class SchedulingView:
    def __init__(
        self,
        page: ft.Page,
        client: ApiClient,
        session: SessionState,
        *,
        sleep: Sleep = asyncio.sleep,
        options: tuple[int, float] | None = None,
    ) -> None:
        self.page = page
        self.session = session
        self.workflow = SchedulingWorkflow(client)
        self.sleep = sleep
        self.job_id: str | None = None
        self.plan_id: str | None = None
        self.activity_id = session.selected_activity_id
        seed, seconds = options or (20260918, 60.0)
        self.seed = ft.TextField(
            label="随机种子",
            value=str(seed),
            key="scheduling.seed",
            border=ft.OutlineInputBorder(border_radius=9),
            col={"xs": 12, "md": 6},
            helper="使用相同的种子，便于复现排组过程",
            on_change=self._edit_option,
        )
        self.time_limit = ft.TextField(
            label="求解时限（秒）",
            value=f"{seconds:g}",
            key="scheduling.time_limit",
            border=ft.OutlineInputBorder(border_radius=9),
            col={"xs": 12, "md": 6},
            helper="最长 600 秒",
            on_change=self._edit_option,
        )
        self.start_button = ft.FilledButton(
            "开始排组",
            icon=ft.Icons.PLAY_ARROW,
            key="scheduling.start",
            on_click=self.start,
            disabled=not self.activity_id,
        )
        self.cancel_button = ft.Button(
            "取消任务",
            icon=ft.Icons.CANCEL,
            disabled=True,
            key="scheduling.cancel",
            on_click=self.cancel,
        )
        self.progress = ft.ProgressBar(value=0, key="scheduling.progress", height=7)
        self.stage = ft.Text("尚未开始", color=MUTED, key="scheduling.stage")
        self.diagnostics = ft.Column(key="scheduling.diagnostics", visible=False)
        self.feedback = ViewFeedback(key="scheduling.feedback")
        self.open_button = ft.FilledButton(
            "查看生成的方案",
            icon=ft.Icons.ARROW_FORWARD,
            on_click=self.open_plan,
            visible=False,
            key="scheduling.open",
        )
        self.retry_button = ft.Button(
            "继续查看进度",
            icon=ft.Icons.REFRESH,
            on_click=self.resume,
            visible=False,
            key="scheduling.retry",
        )
        options_panel = panel(
            ft.Text("排组参数", size=18, weight=ft.FontWeight.W_600, color=INK),
            ft.Text(
                "系统将检查导师回避、课表、请假、教室和评委配置。默认参数适合首次排组。",
                color=MUTED,
            ),
            ft.ResponsiveRow([self.seed, self.time_limit], spacing=14, run_spacing=14),
            ft.Row([self.start_button, self.cancel_button], wrap=True),
        )
        result_panel = panel(
            ft.Row(
                [
                    ft.Text("任务进度", size=18, weight=ft.FontWeight.W_600, expand=True),
                    self.stage,
                ],
            ),
            self.progress,
            self.feedback.control,
            self.diagnostics,
            self.open_button,
            self.retry_button,
        )
        self.root = ft.Column(
            controls=[
                ft.Text("自动排组", size=27, weight=ft.FontWeight.BOLD),
                ft.Text("生成的方案需由教务确认发布，教师才能看到新安排。", color=MUTED),
                options_panel,
                result_panel,
            ],
            spacing=16,
            key="scheduling.root",
        )
        if not self.activity_id:
            self.feedback.show("请先在顶部选择答辩活动，或创建新的活动。", error=True)

    @staticmethod
    def _edit_option(event: ft.Event[ft.TextField]) -> None:
        # Keep validation feedback local to the edited field. Submission rechecks both.
        if event.control.error and not event.control.read_only:
            event.control.error = None
            update_control(event.control)

    async def open_plan(self) -> None:
        if self.plan_id and self.activity_id == self.session.selected_activity_id:
            await self.page.push_route("/plans?" + urlencode({"plan": self.plan_id}))

    def _apply_job(self, job: dict[str, Any]) -> None:
        value = job.get("progress", 0)
        progress = min(1.0, max(0.0, float(value))) if isinstance(value, int | float) else 0.0
        self.progress.value = progress
        status = str(job.get("status", ""))
        stage = {
            "pending": "等待排组",
            "running": "正在排组",
            "succeeded": "排组完成",
            "failed": "排组失败",
            "cancelled": "已取消",
        }.get(status, "正在读取进度")
        self.stage.value = f"{stage}  ·  {progress:.0%}" if status == "running" else stage
        self.cancel_button.disabled = status not in {"pending", "running"}
        if status == "succeeded" and job.get("plan_id"):
            self.plan_id = str(job["plan_id"])
            self.open_button.visible = True
            self.feedback.show("新方案已生成，可查看分组并调整安排。")
        elif status == "cancelled":
            self.feedback.show("排组任务已取消。")
        elif status == "failed":
            message = str(job.get("error_message") or "请检查活动配置和可用时段后重试。")
            if job.get("error_code") == "worker_failed":
                message = "后台任务运行失败，请重试或请管理员检查服务。"
            issues = list(dict.fromkeys(filter(None, message.split("; "))))
            self.feedback.show("本次未生成方案，请检查以下问题。", error=True)
            self.diagnostics.visible = True
            self.diagnostics.controls = [
                ft.Text(f"•  {issue}", color="#A3251A", selectable=True) for issue in issues
            ]
        if status in TERMINAL_JOB_STATES:
            self._busy(False)
        else:
            update_control(self.root)

    def _busy(self, busy: bool) -> None:
        self.start_button.disabled = busy or not self.activity_id
        # Keep the active web text input mounted when leaving an error state.
        self.seed.read_only = self.time_limit.read_only = busy
        self.retry_button.visible = False
        self.cancel_button.disabled = True
        update_control(self.root)

    async def start(self) -> None:
        if self.start_button.disabled:
            return
        if not self.activity_id or self.activity_id != self.session.selected_activity_id:
            self.feedback.show("活动已切换，请重新打开自动排组。", error=True)
            update_control(self.root)
            return
        seed = parse_int(self.seed, "随机种子")
        limit = parse_float(self.time_limit, "求解时限")
        if seed is not None and not 0 <= seed <= 2_147_483_647:
            self.seed.error = "请输入 0 至 2147483647 的整数"
        if limit is not None and not 0 < limit <= 600:
            self.time_limit.error = "时限须大于 0 且不超过 600 秒"
        if seed is None or limit is None or self.seed.error or self.time_limit.error:
            update_control(self.root)
            return
        self.feedback.clear()
        self.open_button.visible = self.diagnostics.visible = False
        self.diagnostics.controls.clear()
        self.plan_id = self.job_id = None
        self.stage.value = "正在提交"
        self.progress.value = 0
        self._busy(True)
        try:
            job = await self.workflow.start(self.activity_id, seed=seed, time_limit_seconds=limit)
        except ApiError as error:
            self.stage.value = "提交失败"
            bind_api_error(
                error, {"seed": self.seed, "time_limit_seconds": self.time_limit}, self.feedback
            )
            self._busy(False)
            return
        self.job_id = str(job["id"])
        self._apply_job(job)
        if job.get("status") not in TERMINAL_JOB_STATES:
            await self.resume()

    async def resume(self) -> None:
        if self.job_id is None:
            return
        job_id = self.job_id
        if self.retry_button.visible:
            self.feedback.clear()
            self.retry_button.visible = False
            self.cancel_button.disabled = False
            update_control(self.root)

        def update_current(job: dict[str, Any]) -> None:
            if self.job_id == job_id and self.start_button.disabled:
                self._apply_job(job)

        try:
            await self.workflow.wait(job_id, sleep=self.sleep, on_update=update_current)
        except ApiError as error:
            if self.job_id != job_id or not self.start_button.disabled:
                return
            self.stage.value = "进度读取中断"
            bind_api_error(error, {}, self.feedback)
            if error.status_code in {403, 404}:
                self._busy(False)
            else:
                self.retry_button.visible = True
            update_control(self.root)

    async def cancel(self) -> None:
        if self.job_id is None or self.cancel_button.disabled:
            return
        job_id = self.job_id
        self.cancel_button.disabled = True
        update_control(self.root)
        try:
            job = await self.workflow.cancel(job_id)
        except ApiError as error:
            if self.job_id != job_id or not self.start_button.disabled:
                return
            bind_api_error(error, {}, self.feedback)
            self.cancel_button.disabled = not self.start_button.disabled
            update_control(self.root)
            return
        if self.job_id == job_id and self.start_button.disabled:
            self._apply_job(job)


def scheduling_view(
    page: ft.Page,
    client: ApiClient,
    session: SessionState,
    *,
    options: tuple[int, float] | None = None,
) -> ft.Control:
    return SchedulingView(page, client, session, options=options).root
