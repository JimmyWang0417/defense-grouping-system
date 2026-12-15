from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.lookup import page_controls
from defense_grouping.client.components.scrolling import dialog_body
from defense_grouping.client.components.view_state import (
    FormControl,
    ViewFeedback,
    bind_api_error,
    clear_field_errors,
    update_control,
)
from defense_grouping.client.theme import BORDER, MUTED, panel


class AuditWorkflow:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    async def list(
        self,
        *,
        actor_id: str | None = None,
        action: str | None = None,
        object_type: str | None = None,
        object_id: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        params = {
            "actor_id": actor_id,
            "action": action,
            "object_type": object_type,
            "object_id": object_id,
            "created_from": created_from.isoformat() if created_from else None,
            "created_to": created_to.isoformat() if created_to else None,
            "request_id": request_id,
            "page": page,
            "page_size": page_size,
        }
        return await self.client.request(
            "GET",
            "/api/v1/audit-logs",
            params={key: value for key, value in params.items() if value is not None},
        )


LOCAL_ZONE = timezone(timedelta(hours=8))
ACTIONS = {
    "plan.adjust_group": "人工调整答辩组",
    "plan.publish": "发布方案",
    "plan.withdraw": "撤回方案",
    "reschedule.request": "提交调时申请",
    "reschedule.review": "审批调时",
    "reschedule.draft": "生成调时草稿",
    "reschedule.apply": "发布调时结果",
    "exception.requested": "提交例外申请",
    "exception.approved": "批准例外",
    "exception.rejected": "驳回例外",
    "exception.revoked": "撤销例外",
    "import.confirmed": "确认导入",
    "http.post": "提交操作",
    "http.put": "保存配置",
    "http.patch": "修改记录",
    "http.delete": "删除或取消",
}
OBJECTS = {
    "defense_group": "答辩组",
    "schedule_plan": "答辩方案",
    "constraint_exception": "约束例外",
    "reschedule_request": "调时申请",
    "import_batch": "导入批次",
}
ROUTES = {
    "users": "用户账号",
    "auth": "账号登录",
    "login": "登录",
    "logout": "退出登录",
    "refresh": "登录续期",
    "change-password": "修改密码",
    "reset-password": "重置密码",
    "roles": "账号角色",
    "status": "启停账号",
    "teacher-profile": "教师档案关联",
    "activities": "答辩活动",
    "rooms": "教室",
    "slots": "答辩时段",
    "rules": "排组规则",
    "schedule-jobs": "排组任务",
    "plans": "答辩方案",
    "groups": "答辩组",
    "draft": "调时草稿",
    "validate": "方案校验",
    "copy": "复制方案",
    "withdraw": "方案撤回",
    "publish": "方案发布",
    "departments": "院系",
    "majors": "专业",
    "directions": "研究方向",
    "terms": "学期",
    "teachers": "教师",
    "students": "学生",
    "leaves": "请假记录",
    "occupancies": "课程占用",
    "exceptions": "约束例外",
    "reschedule-requests": "调时申请",
    "review": "调时审批",
    "imports": "批量导入",
    "preflight": "导入预检",
    "confirm": "确认操作",
}
STATES = {
    "pending": "待处理",
    "ready": "已校验",
    "draft": "草稿",
    "published": "已发布",
    "archived": "已归档",
    "approved": "已批准",
    "rejected": "已驳回",
    "applied": "已生效",
    "revoked": "已撤销",
    "superseded": "已失效",
    "confirmed": "已确认",
}
CONSTRAINTS = {
    "advisor_conflict": "导师回避",
    "course_conflict": "课程冲突",
    "leave_conflict": "请假冲突",
    "workload_limit": "工作量上限",
}


def audit_time(raw: str) -> str:
    try:
        stamp = datetime.fromisoformat(raw)
    except ValueError:
        return "—"
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(LOCAL_ZONE).strftime("%Y-%m-%d %H:%M:%S")


def object_label(row: dict[str, Any]) -> str:
    kind = str(row.get("object_type", ""))
    if kind in OBJECTS:
        number = row.get("object_id")
        return f"{OBJECTS[kind]} {number}" if number else OBJECTS[kind]
    return next((ROUTES[part] for part in reversed(kind.split("/")) if part in ROUTES), "系统操作")


def summary_text(summary: object) -> str:
    if not isinstance(summary, dict):
        return "—"
    parts = []
    for key, value in summary.items():
        if value is None or value == "":
            continue
        if key == "status":
            parts.append(STATES.get(str(value), "状态变更"))
        elif key == "constraint_code":
            parts.append(CONSTRAINTS.get(str(value), "其他约束"))
        elif key == "status_code":
            parts.append(f"请求成功（{value}）")
        elif key == "version":
            parts.append(f"第 {value} 版")
        elif key in {"group", "time", "room", "note"}:
            parts.append(str(value))
        elif key in {"creates", "updates", "unchanged"}:
            label = {"creates": "新建", "updates": "更新", "unchanged": "不变"}[key]
            parts.append(f"{label} {value} 条")
    return " · ".join(parts) or "—"


def _picker(label: str, name: str, options: dict[str, str]) -> ft.Dropdown:
    return ft.Dropdown(
        label=label,
        key=f"audit.{name}",
        value="",
        menu_height=320,
        width=980,
        expanded_insets=ft.Padding.all(0),
        options=[
            ft.DropdownOption(key="", text="全部"),
            *(ft.DropdownOption(key=key, text=text) for key, text in options.items()),
        ],
    )


class AuditView:
    def __init__(self, page: ft.Page, client: ApiClient) -> None:
        self.page = page
        self.workflow = AuditWorkflow(client)
        self.authors = _picker("操作人", "actor_id", {})
        self.fields: dict[str, FormControl] = {
            "actor_id": self.authors,
            "action": _picker("业务操作", "action", ACTIONS),
            "object_type": _picker("业务对象", "object_type", OBJECTS),
            "created_from": ft.TextField(
                label="开始日期", hint_text="2026-09-01", key="audit.created_from"
            ),
            "created_to": ft.TextField(
                label="结束日期", hint_text="2026-12-31", key="audit.created_to"
            ),
            "object_id": ft.TextField(label="记录编号", key="audit.object_id"),
            "request_id": ft.TextField(label="请求编号", key="audit.request_id", visible=False),
        }
        for field in self.fields.values():
            field.col = {"xs": 12, "sm": 6, "lg": 4}
        self.feedback = ViewFeedback(key="audit.feedback")
        self.table_host = ft.Column(key="audit.table")
        self.summary = ft.Text("正在读取记录…", color=MUTED, key="audit.summary")
        self.paging = ft.Column()
        self.query_button = ft.FilledButton(
            "查询", icon=ft.Icons.SEARCH, key="audit.query", on_click=self.load
        )
        self.advanced = ft.TextButton("按请求编号查询", on_click=self.toggle_request)
        self.root = ft.Column(
            [
                ft.Text("审计中心", size=27, weight=ft.FontWeight.BOLD),
                ft.Text(
                    "记录仅供查询。点击每条记录的详情，查看变更前后的内容。时间按北京时间显示。",
                    color=MUTED,
                ),
                panel(
                    ft.ResponsiveRow(list(self.fields.values()), run_spacing=15),
                    ft.Row(
                        [self.query_button, ft.Button("重置", on_click=self.reset), self.advanced],
                        wrap=True,
                    ),
                    self.feedback.control,
                ),
                panel(self.summary, self.table_host, self.paging),
            ],
            key="audit.root",
        )

    def toggle_request(self) -> None:
        control = self.fields["request_id"]
        control.visible = not control.visible
        if not control.visible:
            control.value = ""
        self.advanced.content = "收起请求编号" if control.visible else "按请求编号查询"
        update_control(self.root)

    async def reset(self) -> None:
        for field in self.fields.values():
            field.value = ""
        await self.load()

    async def initialize(self) -> None:
        try:
            users = await self.workflow.client.request_list("GET", "/api/v1/users")
        except ApiError:
            self.authors.disabled = True
            self.authors.hint_text = "操作人加载失败"
        else:
            self.authors.options.extend(
                ft.DropdownOption(key=user["id"], text=user["username"]) for user in users
            )
        await self.load()

    def _raw(self, key: str) -> str:
        return (self.fields[key].value or "").strip()

    def _datetime_value(self, name: str) -> datetime | None:
        raw = self._raw(name)
        if not raw:
            return None
        try:
            stamp = datetime.fromisoformat(raw)
        except ValueError:
            field = self.fields[name]
            assert isinstance(field, ft.TextField)
            field.error = "请按年-月-日填写，例如 2026-10-01"
            raise
        if name == "created_to" and len(raw) == 10:
            stamp = stamp.replace(hour=23, minute=59, second=59, microsecond=999999)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=LOCAL_ZONE)
        return stamp.astimezone(UTC)

    async def load(self) -> None:
        await self._page(1)

    async def _page(self, page: int) -> None:
        if self.query_button.disabled:
            return
        clear_field_errors(self.fields)
        self.feedback.clear()
        try:
            start = self._datetime_value("created_from")
            end = self._datetime_value("created_to")
        except ValueError:
            update_control(self.root)
            return
        if start and end and end < start:
            self.feedback.show("结束日期不能早于开始日期。", error=True)
            update_control(self.root)
            return
        number = self._raw("object_id")
        if number and (not number.isdecimal() or len(number) > 10 or int(number) < 1):
            self.feedback.show("记录编号应为正整数。", error=True)
            update_control(self.root)
            return
        self.query_button.disabled = True
        self.summary.value = "正在读取记录…"
        update_control(self.root)
        try:
            result = await self.workflow.list(
                actor_id=self._raw("actor_id") or None,
                action=self._raw("action") or None,
                object_type=self._raw("object_type") or None,
                object_id=number or None,
                created_from=start,
                created_to=end,
                request_id=self._raw("request_id") or None,
                page=page,
                page_size=20,
            )
        except ApiError as error:
            self.summary.value = "本次查询未完成，请重试。"
            self.table_host.controls = []
            self.paging.controls = []
            bind_api_error(error, self.fields, self.feedback)
        else:
            rows = result.get("items", [])
            self.summary.value = f"共找到 {result['total']} 条记录"
            self._render_rows(rows)
            self.paging.controls = [
                page_controls(
                    page=page,
                    page_size=result["page_size"],
                    total=result["total"],
                    change=self._page,
                    key="audit.paging",
                )
            ]
        finally:
            self.query_button.disabled = False
            update_control(self.root)

    def _details(self, row: dict[str, Any]) -> Callable[[], None]:
        def show() -> None:
            fields = [
                ("操作人", row.get("actor_name") or "系统"),
                ("时间", audit_time(row["created_at"])),
                ("业务对象", object_label(row)),
                ("变更前", summary_text(row.get("before_summary"))),
                ("变更后", summary_text(row.get("after_summary"))),
                ("请求编号", row.get("request_id") or "—"),
            ]
            self.page.show_dialog(
                ft.AlertDialog(
                    title="审计详情",
                    content=dialog_body(
                        ft.Column(
                            [
                                ft.Text(f"{label}  ·  {value}", selectable=True)
                                for label, value in fields
                            ],
                            tight=True,
                        ),
                        width=460,
                    ),
                    actions=[ft.TextButton("关闭", on_click=self.page.pop_dialog)],
                )
            )

        return show

    def _render_rows(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            self.table_host.controls = [ft.Text("没有符合条件的审计记录")]
            return
        self.table_host.controls = []
        for row in rows:
            before = summary_text(row.get("before_summary"))
            after = summary_text(row.get("after_summary"))
            change = after if before == "—" else f"{before}  →  {after}"
            identity = ft.Column(
                [
                    ft.Text(
                        f"{ACTIONS.get(row['action'], '其他操作')}  ·  {object_label(row)}",
                        weight=ft.FontWeight.W_600,
                    ),
                    ft.Text(
                        f"{audit_time(row['created_at'])}  ·  {row.get('actor_name') or '系统'}",
                        color=MUTED,
                        size=13,
                    ),
                ],
                spacing=3,
                col={"xs": 12, "md": 6},
            )
            result = ft.Text(
                change,
                color=MUTED,
                size=13,
                max_lines=2,
                overflow=ft.TextOverflow.ELLIPSIS,
                col={"xs": 12, "md": 6},
                visible=change != "—",
            )
            self.table_host.controls.append(
                ft.Container(
                    ft.Row(
                        [
                            ft.ResponsiveRow(
                                [identity, result],
                                expand=True,
                                run_spacing=3,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.TextButton("详情", on_click=self._details(row)),
                        ]
                    ),
                    border=ft.Border(bottom=ft.BorderSide(1, BORDER)),
                    padding=ft.Padding.only(bottom=10),
                )
            )


def audit_view(page: ft.Page, client: ApiClient) -> ft.Control:
    view = AuditView(page, client)
    page.run_task(view.initialize)
    return view.root
