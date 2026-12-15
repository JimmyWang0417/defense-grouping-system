from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.arrangements import badge, date_title, group_name
from defense_grouping.client.components.view_state import ActivityContext, update_control
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import BORDER, INK, MUTED, PRIMARY, TINT, WHITE, panel

PLAN_STATES = {
    "draft": "待校验",
    "ready": "待发布",
    "published": "已发布",
    "validating": "校验中",
    "archived": "已归档",
}


def _heading(label: str) -> ft.Text:
    return ft.Text(label, size=18, weight=ft.FontWeight.W_600, color=INK)


def _plan_route(plan: dict[str, Any]) -> str:
    return "/plans?" + urlencode({"plan": plan["id"]})


class DashboardView:
    """Current workload from the same scoped APIs as each destination page."""

    def __init__(
        self, session: SessionState, page: ft.Page, client: ApiClient, context: ActivityContext
    ) -> None:
        self.session = session
        self.page = page
        self.client = client
        self.context = context
        self.reload = ft.TextButton(
            "刷新", icon=ft.Icons.REFRESH, on_click=self.load, key="dashboard.refresh"
        )
        self.body = ft.Column(
            [ft.ProgressBar()],
            spacing=16,
            key="dashboard.body",
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.root = ft.Column(
            [
                ft.Row(
                    [
                        ft.Text(
                            "教务工作台" if "academic_admin" in session.roles else "工作台",
                            size=26,
                            color=INK,
                            weight=ft.FontWeight.BOLD,
                            expand=True,
                        ),
                        ft.Text(
                            date_title(
                                datetime.now(timezone(timedelta(hours=8))).date().isoformat()
                            ),
                            color=MUTED,
                            size=14,
                            visible=(getattr(page, "width", None) or 1200) > 580,
                        ),
                        self.reload,
                    ]
                ),
                self.body,
            ],
            key="dashboard.root",
        )

    def _go(self, route: str) -> Callable[[], Awaitable[None]]:
        async def go() -> None:
            await self.page.push_route(route)

        return go

    def _metric(
        self,
        key: str,
        label: str,
        value: str | int,
        icon: ft.IconData,
        route: str,
        *,
        color: str = PRIMARY,
        tint: str = TINT,
    ) -> ft.Container:
        return ft.Container(
            ft.Row(
                [
                    ft.Container(
                        ft.Icon(icon, size=23, color=color),
                        bgcolor=tint,
                        border_radius=11,
                        padding=12,
                    ),
                    ft.Column(
                        [
                            ft.Text(label, size=13, color=MUTED),
                            ft.Text(
                                str(value),
                                key=f"dashboard.{key}",
                                size=24,
                                weight=ft.FontWeight.BOLD,
                                color=INK,
                            ),
                        ],
                        spacing=2,
                        expand=True,
                        tight=True,
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, color=MUTED, size=19),
                ],
                spacing=13,
            ),
            col={"xs": 12, "sm": 6, "lg": 4},
            padding=18,
            bgcolor=WHITE,
            border_radius=14,
            border=ft.Border.all(1, BORDER),
            ink=True,
            on_click=self._go(route),
        )

    def _link(self, label: str, detail: str, route: str, icon: ft.IconData) -> ft.Container:
        return ft.Container(
            ft.Row(
                [
                    ft.Icon(icon, size=21, color=PRIMARY),
                    ft.Column(
                        [
                            ft.Text(label, size=15, weight=ft.FontWeight.W_600, color=INK),
                            ft.Text(detail, color=MUTED, size=13),
                        ],
                        spacing=3,
                        expand=True,
                        tight=True,
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, color=MUTED, size=20),
                ],
                spacing=13,
            ),
            padding=ft.Padding.symmetric(horizontal=8, vertical=10),
            border_radius=10,
            ink=True,
            on_click=self._go(route),
        )

    def _banner(
        self,
        title: str,
        subtitle: str,
        tag: ft.Control,
        route: str,
        action: str,
        *,
        academic: bool = False,
    ) -> ft.Container:
        artwork = ft.Image(
            src="illustrations/campus.png",
            width=320,
            height=191,
            fit=ft.BoxFit.CONTAIN,
            exclude_from_semantics=True,
            visible=(getattr(self.page, "width", None) or 1200) >= 900,
        )

        def fit(event: ft.LayoutSizeChangeEvent[ft.LayoutControl]) -> None:
            show = event.width >= 695
            if artwork.visible != show:
                artwork.visible = show
                update_control(artwork)

        buttons: list[ft.Control] = [
            ft.FilledButton(action, icon=ft.Icons.ARROW_FORWARD_ROUNDED, on_click=self._go(route))
        ]
        if academic and route != "/scheduling":
            buttons.append(
                ft.OutlinedButton(
                    "自动排组",
                    icon=ft.Icons.AUTO_AWESOME_OUTLINED,
                    on_click=self._go("/scheduling"),
                )
            )
        return ft.Container(
            ft.Row(
                [
                    ft.Container(
                        ft.Column(
                            [
                                tag,
                                ft.Text(title, size=29, weight=ft.FontWeight.BOLD, color="#132954"),
                                ft.Text(
                                    subtitle,
                                    key="dashboard.group_summary"
                                    if academic
                                    else "dashboard.teacher_summary",
                                    size=15,
                                    color="#415979",
                                    weight=ft.FontWeight.W_500,
                                ),
                                ft.Container(
                                    ft.Row(buttons, wrap=True, run_spacing=8),
                                    padding=ft.Padding.only(top=6),
                                ),
                            ],
                            spacing=10,
                            tight=True,
                        ),
                        padding=ft.Padding.symmetric(horizontal=24, vertical=22),
                        expand=True,
                    ),
                    artwork,
                ],
                spacing=0,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            gradient=ft.LinearGradient(
                begin=ft.Alignment.TOP_LEFT,
                end=ft.Alignment.BOTTOM_RIGHT,
                colors=["#E9F0FC", "#ECF5FF", "#DEEEFA"],
            ),
            padding=ft.Padding.only(right=15),
            border_radius=19,
            border=ft.Border.all(1, "#DAE6FA"),
            on_size_change=fit,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )

    def _task(
        self, key: str, title: str, count: int, icon: ft.IconData, route: str, color: str, tint: str
    ) -> ft.Container:
        return ft.Container(
            ft.Row(
                [
                    ft.Container(
                        ft.Icon(icon, color=color, size=21),
                        bgcolor=tint,
                        border_radius=11,
                        padding=10,
                    ),
                    ft.Text(title, size=15, color=INK, weight=ft.FontWeight.W_500, expand=True),
                    ft.Text(
                        str(count),
                        key=f"dashboard.{key}",
                        size=20,
                        color=color if count else MUTED,
                        weight=ft.FontWeight.W_600,
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, color="#8B9CB4", size=19),
                ],
                spacing=12,
            ),
            padding=ft.Padding.symmetric(vertical=10, horizontal=3),
            border_radius=10,
            ink=True,
            on_click=self._go(route),
        )

    def _schedule_preview(self, groups: list[dict[str, Any]], route: str) -> ft.Container:
        items: list[ft.Control] = [
            ft.Row(
                [
                    _heading("答辩日程"),
                    ft.TextButton(
                        "全部安排", icon=ft.Icons.ARROW_FORWARD_ROUNDED, on_click=self._go(route)
                    ),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                wrap=True,
            )
        ]
        ordered = sorted(
            groups, key=lambda g: (g.get("slot_label", ""), g.get("room_name", ""), g["code"])
        )
        for index, g in enumerate(ordered[:4]):
            day, _, interval = g.get("slot_label", "").partition(" ")
            if not index or day != ordered[index - 1].get("slot_label", "").split(" ")[0]:
                items.append(
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.CALENDAR_TODAY_OUTLINED, size=17, color=MUTED),
                            ft.Text(
                                date_title(day), size=14, color=MUTED, weight=ft.FontWeight.W_500
                            ),
                        ],
                        spacing=8,
                    )
                )
            code = group_name(g.get("code"))
            room = g.get("room_name") or "教室待定"
            accent = PRIMARY if index % 2 == 0 else "#008979"
            chair = (g.get("chair") or {}).get("name")
            info = f"{room}   ·   {len(g.get('student_ids', []))} 名学生"
            if chair:
                info += f"   ·   组长 {chair}"
            items.append(
                ft.Container(
                    ft.Row(
                        [
                            ft.Container(width=4, height=44, bgcolor=accent, border_radius=2),
                            ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Text(
                                                interval,
                                                weight=ft.FontWeight.BOLD,
                                                color=accent,
                                                size=18,
                                            ),
                                            ft.Text(
                                                code, size=16, color=INK, weight=ft.FontWeight.BOLD
                                            ),
                                        ],
                                        spacing=16,
                                        wrap=True,
                                        run_spacing=3,
                                    ),
                                    ft.Text(
                                        info, key=f"dashboard.group.{index}", color=MUTED, size=14
                                    ),
                                ],
                                expand=True,
                                spacing=4,
                                tight=True,
                            ),
                            ft.Icon(ft.Icons.CHEVRON_RIGHT, size=19, color=MUTED),
                        ],
                        spacing=14,
                    ),
                    padding=ft.Padding.symmetric(horizontal=16, vertical=14),
                    border_radius=11,
                    bgcolor="#F4F7FE" if index % 2 == 0 else "#F0F9F7",
                    ink=True,
                    on_click=self._go(route),
                )
            )
        if not groups:
            items.extend(
                [
                    ft.Text("暂无已发布的答辩安排。", color=MUTED),
                    self._link(
                        "检查规则和时段",
                        "安排将按日期与时间排序。",
                        "/activities",
                        ft.Icons.CALENDAR_MONTH_OUTLINED,
                    ),
                ]
            )
        return panel(*items, spacing=13)

    async def _academic(self) -> list[ft.Control]:
        activity = self.session.selected_activity_id
        if not activity:
            if self.context.error:
                return [
                    panel(
                        _heading("无法读取活动"),
                        ft.Text(self.context.error, color=MUTED),
                        ft.Text("请点击顶部的“重试”再次加载活动。"),
                    )
                ]
            return [
                panel(
                    _heading("开始准备答辩"),
                    ft.Text(
                        "当前还没有答辩活动。检查师生名单与教室后，即可创建活动。", color=MUTED
                    ),
                    self._link(
                        "检查基础数据",
                        "院系、教师、学生和教室",
                        "/master-data",
                        ft.Icons.PEOPLE_OUTLINE,
                    ),
                    self._link(
                        "创建答辩活动",
                        "设定组别规则和答辩时段",
                        "/activities",
                        ft.Icons.ADD_CIRCLE_OUTLINE,
                    ),
                )
            ]
        plans = await self.client.request_list(
            "GET", f"/api/v1/activities/{activity}/plans", params={"summary": "true"}
        )
        requests = await self.client.request_list("GET", "/api/v1/reschedule-requests")
        current = [r for r in requests if r.get("activity_id") == activity]
        pending = sum(r.get("status") == "pending" for r in current)
        approved = sum(r.get("status") == "approved" for r in current)
        exceptions = await self.client.request_list(
            "GET", "/api/v1/exceptions", params={"activity_id": activity}
        )
        exception_count = sum(item.get("status") == "pending" for item in exceptions)
        published = next((p for p in plans if p.get("status") == "published"), None)
        published_text = f"第 {published['version_number']} 版" if published else "未发布"
        groups: list[dict[str, Any]] = []
        problem = False
        if published:
            try:
                groups = (await self.client.request("GET", f"/api/v1/plans/{published['id']}")).get(
                    "groups", []
                )
            except ApiError:
                problem = True
        students = {s for g in groups for s in g["student_ids"]}
        teachers = {t for g in groups for t in g["teacher_ids"]}
        rooms = {g["room_id"] for g in groups}
        subtitle = f"{len(groups)} 组  ·  {len(students)} 名学生  ·  {len(teachers)} 名评委  ·  {len(rooms)} 间教室"
        if not published:
            subtitle = (
                "请核对待发布方案，确认教师、学生和教室安排。"
                if plans
                else "准备好师生名单、可用教室和时段后，即可生成第一份方案。"
            )
        if problem:
            subtitle = "分组详情暂时无法加载，请刷新重试。"
        tag = ft.Row(
            [
                ft.Icon(
                    ft.Icons.TASK_ALT_ROUNDED if published else ft.Icons.PENDING_ACTIONS_OUTLINED,
                    color="#007A67" if published else PRIMARY,
                    size=17,
                ),
                ft.Text(
                    "教师可见" if published else "活动准备中",
                    color="#007A67" if published else PRIMARY,
                    weight=ft.FontWeight.W_600,
                    size=14,
                ),
                ft.Text(
                    published_text,
                    key="dashboard.published",
                    size=14,
                    weight=ft.FontWeight.W_600,
                    color=PRIMARY,
                ),
            ],
            wrap=True,
            spacing=8,
        )
        route = _plan_route(published) if published else ("/plans" if plans else "/scheduling")
        banner = self._banner(
            self.context.selected_name or "当前答辩活动",
            subtitle,
            tag,
            route,
            "查看方案" if plans else "自动排组",
            academic=True,
        )
        tasks = panel(
            ft.Row(
                [_heading("待办事项"), badge(f"{pending + approved + exception_count} 项")],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            self._task(
                "pending",
                "教师调时待审批",
                pending,
                ft.Icons.EDIT_CALENDAR_OUTLINED,
                "/reschedule-requests",
                "#9D5C09",
                "#FFF1DB",
            ),
            self._task(
                "approved",
                "调时已批准，待发布",
                approved,
                ft.Icons.EVENT_AVAILABLE,
                "/reschedule-requests",
                "#047E72",
                "#E0F6EF",
            ),
            self._task(
                "exceptions",
                "例外申请待审批",
                exception_count,
                ft.Icons.FACT_CHECK_OUTLINED,
                "/approvals",
                "#7048C4",
                "#F0ECFF",
            ),
            spacing=7,
        )
        preview = (
            self._schedule_preview(groups, route)
            if not problem
            else panel(_heading("答辩日程"), ft.Text("读取失败，请稍后刷新。", color=MUTED))
        )
        tasks.col = {"xs": 12, "md": 5}
        preview.col = {"xs": 12, "md": 7}
        quick: list[ft.Control] = []
        for title, detail, url, icon in (
            ("导入名单", "下载模板与核对数据", "/imports", ft.Icons.CLOUD_UPLOAD_OUTLINED),
            ("新建活动", "设置答辩规则和时段", "/activities", ft.Icons.CALENDAR_TODAY_OUTLINED),
            (
                "方案版本",
                f"已生成 {len(plans)} 版，查看历史与差异",
                "/plans",
                ft.Icons.HISTORY_ROUNDED,
            ),
        ):
            tile = self._link(title, detail, url, icon)
            tile.col = {"xs": 12, "sm": 6, "lg": 4}
            quick.append(tile)
        return [
            banner,
            ft.ResponsiveRow([preview, tasks], spacing=16, run_spacing=14),
            panel(
                _heading("常用操作"), ft.ResponsiveRow(quick, spacing=12, run_spacing=6), spacing=7
            ),
        ]

    async def _teacher(self) -> list[ft.Control]:
        schedule = await self.client.request_list("GET", "/api/v1/teacher/schedule")
        requests = await self.client.request_list("GET", "/api/v1/teacher/reschedule-requests")
        pending = sum(item.get("confirmation_status") == "pending" for item in schedule)
        in_progress = sum(item.get("status") in {"pending", "approved"} for item in requests)
        route = "/my-schedule"
        title = "我的答辩安排"
        if schedule:
            first = next(
                (row for row in schedule if row.get("confirmation_status") == "pending"),
                schedule[0],
            )
            title = first.get("activity_name") or title
        summary = (
            f"共 {len(schedule)} 场答辩  ·  {pending} 场待确认  ·  {in_progress} 条调时申请处理中"
        )
        banner = self._banner(
            title,
            summary,
            ft.Row(
                [
                    ft.Icon(ft.Icons.SCHOOL_OUTLINED, color=PRIMARY, size=20),
                    ft.Text("教师工作台", color=PRIMARY, weight=ft.FontWeight.W_600),
                ]
            ),
            route,
            "查看安排与申请",
        )
        assignments: list[ft.Control] = [_heading("我的答辩安排")]
        for item in sorted(schedule, key=lambda r: r.get("confirmation_status") != "pending")[:5]:
            status = "待确认" if item.get("confirmation_status") == "pending" else "已确认"
            assignments.append(
                self._link(
                    f"{group_name(item['group_code'])}  ·  {status}",
                    f"{item['date']}  {item['start_time'][:5]}–{item['end_time'][:5]}"
                    f"  ·  {item.get('room_name') or '教室待定'}",
                    route,
                    ft.Icons.EVENT_AVAILABLE,
                )
            )
        if not schedule:
            assignments.append(
                ft.Text("暂无已发布的答辩安排，教务发布后会在这里显示。", color=MUTED)
            )
        assignments.append(
            ft.TextButton(
                "查看全部安排与申请", icon=ft.Icons.ARROW_FORWARD, on_click=self._go(route)
            )
        )
        return [banner, panel(*assignments, spacing=7)]

    async def _system(self) -> list[ft.Control]:
        users = await self.client.request_list("GET", "/api/v1/users")
        audits = await self.client.request("GET", "/api/v1/audit-logs", params={"page_size": 1})
        active = sum(bool(item.get("is_active")) for item in users)
        temporary = sum(
            bool(u.get("must_change_password")) and bool(u.get("is_active")) for u in users
        )
        return [
            ft.ResponsiveRow(
                [
                    self._metric("active", "启用账号", active, ft.Icons.GROUPS_OUTLINED, "/system"),
                    self._metric(
                        "temporary",
                        "待改密账号",
                        temporary,
                        ft.Icons.PASSWORD,
                        "/system",
                        color="#A35B0C",
                        tint="#FFF3DF",
                    ),
                    self._metric(
                        "audit",
                        "审计记录",
                        audits["total"],
                        ft.Icons.POLICY,
                        "/audit",
                        color="#087D70",
                        tint="#E4F7F3",
                    ),
                ]
            ),
            panel(
                _heading("系统维护"),
                self._link(
                    "账号与权限",
                    f"共 {len(users)} 个账号，已停用 {len(users) - active} 个",
                    "/system",
                    ft.Icons.MANAGE_ACCOUNTS,
                ),
                self._link(
                    "基础数据", "维护院系、人员与教室资料", "/master-data", ft.Icons.GROUPS_OUTLINED
                ),
                self._link("审计中心", "按时间与业务操作查找变更记录", "/audit", ft.Icons.POLICY),
                spacing=7,
            ),
        ]

    async def load(self) -> None:
        if self.reload.disabled:
            return
        self.reload.disabled = True
        self.body.controls = [ft.ProgressBar()]
        update_control(self.root)
        controls: list[ft.Control] = []
        try:
            for role, load in (
                ("academic_admin", self._academic),
                ("teacher", self._teacher),
                ("system_admin", self._system),
            ):
                if role not in self.session.roles:
                    continue
                try:
                    controls.extend(await load())
                except ApiError as error:
                    controls.append(
                        panel(
                            _heading("工作台数据暂时不可用"),
                            ft.Text(error.message, color=MUTED),
                            ft.TextButton("重新加载", icon=ft.Icons.REFRESH, on_click=self.load),
                        )
                    )
            self.body.controls = controls
        finally:
            self.reload.disabled = False
            update_control(self.root)


def dashboard_view(
    session: SessionState,
    page: ft.Page | None = None,
    client: ApiClient | None = None,
    context: ActivityContext | None = None,
) -> ft.Control:
    if page is None or client is None:
        return ft.Column([_heading("工作台"), ft.Text(session.username or "用户")])
    view = DashboardView(session, page, client, context or ActivityContext(session))
    page.run_task(view.load)
    return view.root
