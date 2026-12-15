from __future__ import annotations

from collections.abc import Awaitable, Callable

import flet as ft

from defense_grouping.client.components.view_state import ActivityContext, update_control
from defense_grouping.client.router import NavigationItem, navigation_for
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import (
    BACKGROUND,
    BORDER,
    INK,
    MUTED,
    PRIMARY,
    TINT,
    WHITE,
    course_demo_label,
    demo_mode,
    university_brand,
)

AsyncAction = Callable[[], Awaitable[None]]
ROLE_LABELS = {"teacher": "教师", "academic_admin": "教务管理员", "system_admin": "系统管理员"}
NAV_SECTIONS = {
    "/master-data": "数据管理",
    "/activities": "答辩排程",
    "/approvals": "审批中心",
    "/my-schedule": "个人安排",
    "/audit": "系统维护",
}


def _nav_button(item: NavigationItem, active: bool, navigate: AsyncAction) -> ft.Control:
    color = PRIMARY if active else "#50617C"
    states = ft.ControlState
    # A native button handles tab order, Enter/Space and focus indication on both clients.
    button = ft.TextButton(
        ft.Row(
            [
                ft.Container(
                    width=3, height=20, border_radius=2, bgcolor=PRIMARY if active else None
                ),
                ft.Icon(item.icon, size=20, color=PRIMARY if active else "#62748F"),
                ft.Text(
                    item.label,
                    color=color,
                    size=15,
                    weight=ft.FontWeight.W_600 if active else ft.FontWeight.W_400,
                ),
            ],
            spacing=12,
        ),
        height=46,
        key=f"nav.{item.route.removeprefix('/')}",
        style=ft.ButtonStyle(
            alignment=ft.Alignment.CENTER_LEFT,
            padding=ft.Padding.only(left=5, right=12),
            shape=ft.RoundedRectangleBorder(radius=11),
            bgcolor=TINT if active else WHITE,
            overlay_color={
                states.HOVERED: "#12184B98",
                states.FOCUSED: "#16184B98",
                states.PRESSED: "#23184B98",
            },
            side={
                states.FOCUSED: ft.BorderSide(1.5, PRIMARY),
                states.DEFAULT: ft.BorderSide(0, "#00000000"),
            },
            animation_duration=120,
        ),
        on_click=navigate,
    )
    return ft.Semantics(content=button, selected=active, button=True)


def app_shell(
    page: ft.Page,
    session: SessionState,
    content: ft.Control,
    *,
    on_logout: AsyncAction,
    activity_context: ActivityContext | None = None,
    task_running: bool = False,
    on_activity_change: AsyncAction | None = None,
    on_retry: AsyncAction | None = None,
) -> ft.Control:
    def navigation_handler(route: str) -> AsyncAction:
        async def navigate() -> None:
            if page.route != route:
                await page.push_route(route)

        return navigate

    path = page.route.split("?", 1)[0]
    items = navigation_for(session.roles)
    roles = "、".join(label for role, label in ROLE_LABELS.items() if role in session.roles)
    nav_items: list[ft.Control] = []
    for item in items:
        if item.route in NAV_SECTIONS:
            nav_items.append(
                ft.Container(
                    ft.Text(
                        NAV_SECTIONS[item.route],
                        size=12,
                        color="#71819A",
                        weight=ft.FontWeight.W_500,
                    ),
                    padding=ft.Padding.only(left=19, top=16, bottom=4),
                )
            )
        nav_items.append(_nav_button(item, item.route == path, navigation_handler(item.route)))
    sidebar = ft.Container(
        ft.Column(
            [
                ft.Container(
                    university_brand(
                        badge_size=42, name_width=135, with_title=True, key="shell.university"
                    ),
                    height=84,
                    padding=ft.Padding.symmetric(horizontal=18),
                ),
                ft.Container(
                    ft.Column(
                        [
                            ft.Container(
                                ft.Column(
                                    nav_items,
                                    spacing=3,
                                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                                ),
                                padding=ft.Padding.only(left=14, right=14, bottom=22),
                            )
                        ],
                        key="shell.navigation.scroll",
                        scroll=ft.ScrollMode.ALWAYS,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                    expand=True,
                ),
            ],
            spacing=9,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        ),
        bgcolor=WHITE,
        width=226,
        border=ft.Border(right=ft.BorderSide(1, BORDER)),
        key="shell.navigation",
    )
    menu = ft.PopupMenuButton(
        icon=ft.Icons.MENU_ROUNDED,
        icon_color=INK,
        tooltip="导航菜单",
        key="shell.menu",
        items=[
            ft.PopupMenuItem(
                content=item.label, icon=item.icon, on_click=navigation_handler(item.route)
            )
            for item in items
        ],
    )
    name = ft.Text(
        session.username or "用户",
        color=INK,
        weight=ft.FontWeight.W_600,
        size=14,
        max_lines=1,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    identity = ft.Container(
        ft.Column(
            [
                name,
                ft.Text(
                    roles, size=12, color=MUTED, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS
                ),
            ],
            spacing=2,
            tight=True,
        ),
        width=120,
        key="shell.identity",
    )
    account_menu = ft.PopupMenuButton(
        key="shell.account",
        tooltip="账号菜单",
        content=ft.Row(
            [
                ft.Container(
                    ft.Icon(ft.Icons.PERSON_OUTLINE_ROUNDED, color=PRIMARY, size=23),
                    alignment=ft.Alignment.CENTER,
                    width=38,
                    height=38,
                    border_radius=19,
                    gradient=ft.LinearGradient(
                        colors=["#DFEBFC", "#EDF5FE"],
                        begin=ft.Alignment.TOP_LEFT,
                        end=ft.Alignment.BOTTOM_RIGHT,
                    ),
                ),
                identity,
                ft.Icon(ft.Icons.EXPAND_MORE_ROUNDED, size=18, color=MUTED),
            ],
            tight=True,
            spacing=10,
        ),
        items=[
            ft.PopupMenuItem(content=f"{session.username} · {roles}", disabled=True),
            ft.PopupMenuItem(content="退出登录", icon=ft.Icons.LOGOUT, on_click=on_logout),
        ],
    )
    controls: list[ft.Control] = [menu]
    activity_label = ft.Text("当前活动", color=MUTED, size=14, key="shell.activity_label")
    if activity_context is not None:
        if activity_context.error:
            controls.append(
                ft.Row(
                    [
                        ft.Text(
                            "活动加载失败",
                            color="#B42318",
                            expand=True,
                            tooltip=activity_context.error,
                            max_lines=2,
                        ),
                        ft.TextButton("重试", key="shell.retry", on_click=on_retry),
                    ],
                    expand=True,
                    spacing=0,
                )
            )
        elif activity_context.loaded and not activity_context.options:
            controls.append(
                ft.TextButton(
                    "创建答辩活动",
                    icon=ft.Icons.ADD,
                    on_click=navigation_handler("/activities"),
                    expand=True,
                )
            )
        else:
            activity_dropdown = ft.Dropdown(
                hint_text="正在读取活动",
                value=session.selected_activity_id,
                tooltip=activity_context.selected_name or "切换答辩活动",
                options=[
                    ft.DropdownOption(key=opt.id, text=opt.name) for opt in activity_context.options
                ],
                disabled=not activity_context.options,
                border={
                    ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                        border_radius=11, side=ft.BorderSide(1, BORDER)
                    ),
                    ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                        border_radius=11, side=ft.BorderSide(1.5, PRIMARY)
                    ),
                    ft.ControlState.HOVERED: ft.OutlineInputBorder(
                        border_radius=11, side=ft.BorderSide(1, "#A6BCDF")
                    ),
                },
                leading_icon=ft.Icon(ft.Icons.CALENDAR_MONTH_OUTLINED, size=20, color=PRIMARY),
                trailing_icon=ft.Icon(ft.Icons.EXPAND_MORE_ROUNDED, size=20, color=MUTED),
                selected_trailing_icon=ft.Icon(
                    ft.Icons.EXPAND_LESS_ROUNDED, size=20, color=PRIMARY
                ),
                bgcolor=WHITE,
                fill_color="#F8FAFE",
                filled=True,
                dense=True,
                text_size=14,
                text_style=ft.TextStyle(size=14, color=INK, weight=ft.FontWeight.W_500),
                content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
                expand=True,
                menu_height=360,
                key="shell.activity",
            )

            async def select_activity() -> None:
                previous = session.selected_activity_id
                activity_context.select(activity_dropdown.value)
                if on_activity_change is not None and previous != session.selected_activity_id:
                    await on_activity_change()
                else:
                    update_control(activity_dropdown)

            activity_dropdown.on_select = select_activity
            controls.extend([activity_label, activity_dropdown])
    else:
        controls.append(
            ft.Text(
                "软件系统分析与设计综合训练"
                if demo_mode()
                else "教师服务"
                if "teacher" in session.roles
                else "管理服务",
                key="shell.service",
                size=15,
                color=MUTED,
                weight=ft.FontWeight.W_500,
                expand=True,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            )
        )
    spacer = ft.Container(expand=True)
    demo_label = course_demo_label(key="shell.demo")

    async def go_to_top() -> None:
        await viewport.scroll_to(offset=0, duration=200)

    async def go_to_bottom() -> None:
        await viewport.scroll_to(offset=-1, duration=200)

    def jump_button(icon: ft.IconData, label: str, key: str, handler: AsyncAction) -> ft.IconButton:
        return ft.IconButton(
            icon=icon,
            tooltip=label,
            key=key,
            on_click=handler,
            width=34,
            height=36,
            icon_size=20,
            icon_color=PRIMARY,
            style=ft.ButtonStyle(padding=0),
        )

    jumps = ft.Row(
        [
            jump_button(ft.Icons.VERTICAL_ALIGN_TOP, "回到页首", "shell.top", go_to_top),
            jump_button(ft.Icons.VERTICAL_ALIGN_BOTTOM, "跳到页尾", "shell.bottom", go_to_bottom),
        ],
        spacing=0,
        tight=True,
        visible=False,
        key="shell.jumps",
    )
    controls.extend(
        [
            spacer,
            jumps,
            ft.ProgressRing(width=18, height=18, stroke_width=2, visible=task_running),
            demo_label,
            account_menu,
        ]
    )
    header_row = ft.Row(controls, spacing=12)
    header = ft.Container(
        header_row,
        height=74,
        bgcolor=WHITE,
        border=ft.Border(bottom=ft.BorderSide(1, BORDER)),
        key="shell.header",
    )

    # A single outer viewport allows long forms and tables to share one vertical scrollbar.
    if isinstance(content, ft.Column):
        content.scroll = None
        content.horizontal_alignment = ft.CrossAxisAlignment.STRETCH
        content.spacing = max(content.spacing or 0, 14)
    # Content can grow after a request, when a form opens or as the window narrows.
    # Check both actual layout sizes instead of guessing from the current page route.
    measured: dict[str, float] = {}

    def measure(event: ft.LayoutSizeChangeEvent[ft.LayoutControl]) -> None:
        measured["body" if event.control is page_body else "view"] = event.height
        if len(measured) == 2:
            show = measured["body"] > measured["view"] + 1
            if jumps.visible != show:
                jumps.visible = show
                update_control(header)

    page_body = ft.Container(content, on_size_change=measure)
    viewport = ft.Column(
        [page_body],
        key="shell.viewport",
        on_size_change=measure,
        scroll=ft.ScrollMode.ALWAYS,
        expand=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
    main = ft.Column(
        [header, viewport],
        expand=True,
        spacing=0,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
    shell = ft.Row(
        [sidebar, main],
        key="app.shell",
        spacing=0,
        expand=True,
        vertical_alignment=ft.CrossAxisAlignment.STRETCH,
    )
    viewport_wrapper = ft.Container(shell, bgcolor=BACKGROUND, expand=True)

    def resize() -> None:
        width = page.width or 1280
        compact = width < 900
        menu.visible = compact
        header_row.spacing = 3 if width < 600 else 12
        header.height = 58 if (getattr(page, "height", None) or 800) < 580 else 74
        sidebar.visible = not compact
        demo_label.visible = demo_mode() and width >= 1150
        activity_label.visible = width >= 700
        identity.visible = width >= 720
        spacer.visible = width >= 1180
        padding = 14 if compact else 28
        page_body.padding = ft.Padding.only(left=padding, top=padding, right=padding + 7, bottom=36)
        header.padding = ft.Padding.symmetric(horizontal=10 if compact else 26)
        update_control(shell)

    resize()
    page.on_resize = resize
    return viewport_wrapper
