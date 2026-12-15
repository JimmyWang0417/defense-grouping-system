from __future__ import annotations

from collections.abc import Callable

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.feedback import error_banner
from defense_grouping.client.components.view_state import update_control
from defense_grouping.client.session import SessionState
from defense_grouping.client.theme import (
    BORDER,
    INK,
    MUTED,
    NAVY,
    PRIMARY,
    WHITE,
    course_demo_label,
    university_brand,
)

Rerender = Callable[[], None]


def replace_session(target: SessionState, source: SessionState) -> None:
    target.user_id = source.user_id
    target.username = source.username
    target.roles = source.roles
    target.department_ids = source.department_ids
    target.must_change_password = source.must_change_password
    target.selected_activity_id = source.selected_activity_id


def _login_brand(*, compact: bool) -> ft.Column:
    return ft.Column(
        [
            university_brand(
                badge_size=42 if compact else 58,
                name_width=154 if compact else 209,
                key="entry.mobile" if compact else "entry.desktop",
            ),
            ft.Row(
                [
                    ft.Text(
                        "答辩分组系统",
                        size=19 if compact else 27,
                        color=NAVY,
                        weight=ft.FontWeight.BOLD,
                    ),
                    course_demo_label(key="entry.mobile.demo" if compact else "entry.desktop.demo"),
                ],
                spacing=11,
                wrap=True,
            ),
        ],
        spacing=12 if compact else 17,
        tight=True,
        key="entry.brand" if compact else "entry.desktop_brand",
    )


def _entry(page: ft.Page, title: str, subtitle: str, *controls: ft.Control) -> ft.Control:
    compact_brand = _login_brand(compact=True)
    illustration = ft.Container(
        ft.Column(
            [
                ft.Container(
                    _login_brand(compact=False),
                    padding=ft.Padding.only(left=21, right=12, top=10),
                ),
                ft.Image(
                    src="illustrations/campus.png",
                    aspect_ratio=1.5,
                    fit=ft.BoxFit.CONTAIN,
                    filter_quality=ft.FilterQuality.MEDIUM,
                    exclude_from_semantics=True,
                    key="entry.campus",
                ),
            ],
            spacing=18,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        ),
        padding=ft.Padding.symmetric(horizontal=20, vertical=24),
        gradient=ft.LinearGradient(
            begin=ft.Alignment.TOP_LEFT,
            end=ft.Alignment.BOTTOM_RIGHT,
            colors=["#F9FBFF", "#E8F2FF", "#D9E7FA"],
        ),
        border_radius=20,
        expand=11,
        key="entry.artwork",
    )
    form = ft.Container(
        ft.Column(
            [
                compact_brand,
                ft.Container(
                    ft.Column(
                        [
                            ft.Text(title, size=27, weight=ft.FontWeight.BOLD, color=INK),
                            ft.Text(subtitle, size=14, color=MUTED),
                        ],
                        spacing=8,
                        tight=True,
                    ),
                    padding=ft.Padding.only(bottom=9),
                ),
                *controls,
            ],
            spacing=19,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            tight=True,
        ),
        expand=10,
        key="entry.form",
    )
    card = ft.Container(
        ft.Row([illustration, form], spacing=0),
        bgcolor=WHITE,
        border=ft.Border.all(1, BORDER),
        padding=10,
        border_radius=28,
        shadow=ft.BoxShadow(blur_radius=56, color="#192A488E", offset=ft.Offset(0, 18)),
        key="entry.card",
    )
    root = ft.Container(
        ft.Column(
            [card],
            expand=True,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            scroll=ft.ScrollMode.ALWAYS,
        ),
        gradient=ft.LinearGradient(
            begin=ft.Alignment.TOP_LEFT,
            end=ft.Alignment.BOTTOM_RIGHT,
            colors=["#E7EFFB", "#F8FAFD", "#E8F0FC"],
        ),
        expand=True,
        alignment=ft.Alignment.CENTER,
    )

    def resize() -> None:
        width = getattr(page, "width", None) or 1280
        narrow = width < 840
        compact_brand.visible = narrow
        illustration.visible = not narrow
        card.width = 460 if narrow else 1040
        root.padding = 14 if width < 560 else 30
        form.padding = ft.Padding.symmetric(
            horizontal=18 if width < 560 else 31 if width < 1000 else 54,
            vertical=24 if width < 560 else 36,
        )
        update_control(root)

    resize()
    page.on_resize = resize
    return root


def _input_border() -> dict[ft.ControlState, ft.InputBorder]:
    return {
        ft.ControlState.DEFAULT: ft.OutlineInputBorder(
            border_radius=11, side=ft.BorderSide(1, "#CAD4E5")
        ),
        ft.ControlState.HOVERED: ft.OutlineInputBorder(
            border_radius=11, side=ft.BorderSide(1, "#9AAFDA")
        ),
        ft.ControlState.FOCUSED: ft.OutlineInputBorder(
            border_radius=11, side=ft.BorderSide(1.6, PRIMARY)
        ),
        ft.ControlState.ERROR: ft.OutlineInputBorder(
            border_radius=11, side=ft.BorderSide(1.5, "#B42318")
        ),
    }


def _password(label: str, key: str) -> ft.TextField:
    return ft.TextField(
        label=label,
        password=True,
        can_reveal_password=True,
        prefix_icon=ft.Icon(ft.Icons.LOCK_OUTLINE, size=20),
        border=_input_border(),
        text_size=15,
        autofill_hints=ft.AutofillHint.NEW_PASSWORD
        if key in {"change.new", "change.confirm"}
        else ft.AutofillHint.PASSWORD,
        key=key,
    )


def login_view(
    page: ft.Page,
    client: ApiClient,
    session: SessionState,
    rerender: Rerender,
) -> ft.Control:
    username = ft.TextField(
        label="用户名",
        autofocus=True,
        prefix_icon=ft.Icon(ft.Icons.PERSON_OUTLINE, size=21),
        border=_input_border(),
        autofill_hints=ft.AutofillHint.USERNAME,
        autocorrect=False,
        text_size=15,
        key="login.username",
    )
    password = _password("密码", "login.password")
    feedback = ft.Column(visible=False)

    async def submit() -> None:
        if button.disabled:
            return
        feedback.visible = False
        submitted_username = (username.value or "").strip()
        submitted_password = password.value or ""
        username.error = None if submitted_username else "请输入用户名"
        password.error = None if submitted_password else "请输入密码"
        if username.error or password.error:
            page.update()
            return
        button.disabled = True
        button.content = "正在登录…"
        page.update()
        try:
            authenticated = await client.login(submitted_username, submitted_password)
        except ApiError as error:
            username.error = error.fields.get("username")
            password.error = error.fields.get("password")
            feedback.controls = [error_banner(error)]
            feedback.visible = True
            button.content = "登录"
            button.disabled = False
            page.update()
            return
        replace_session(session, authenticated)
        await page.push_route("/change-password" if session.must_change_password else "/dashboard")

    username.on_submit = password.focus
    password.on_submit = submit
    button = ft.FilledButton("登录", on_click=submit, height=48, key="login.submit")
    return _entry(
        page,
        "账号登录",
        "请使用学校分配的账号登录。",
        username,
        password,
        feedback,
        button,
        ft.Text(
            "忘记密码？请联系系统管理员重置。", color=MUTED, size=13, text_align=ft.TextAlign.CENTER
        ),
    )


def change_password_view(
    page: ft.Page,
    client: ApiClient,
    session: SessionState,
    rerender: Rerender,
) -> ft.Control:
    current_password = _password("当前临时密码", "change.current")
    new_password = _password("新密码（至少 12 位）", "change.new")
    confirmation = _password("确认新密码", "change.confirm")
    feedback = ft.Column(visible=False)

    async def submit() -> None:
        if button.disabled:
            return
        feedback.visible = False
        submitted_current = current_password.value or ""
        submitted_new = new_password.value or ""
        current_password.error = None if submitted_current else "请输入当前临时密码"
        new_password.error = None if len(submitted_new) >= 12 else "新密码至少需要 12 位"
        confirmation.error = (
            None if submitted_new == confirmation.value else "两次输入的新密码不一致"
        )
        if current_password.error or new_password.error or confirmation.error:
            page.update()
            return
        button.disabled = True
        page.update()
        try:
            authenticated = await client.change_password(submitted_current, submitted_new)
        except ApiError as error:
            feedback.controls = [error_banner(error)]
            feedback.visible = True
            button.disabled = False
            page.update()
            return
        replace_session(session, authenticated)
        await page.push_route("/dashboard")

    current_password.autofocus = True
    current_password.on_submit = new_password.focus
    new_password.on_submit = confirmation.focus
    confirmation.on_submit = submit
    button = ft.FilledButton(
        "保存新密码", icon=ft.Icons.PASSWORD, on_click=submit, height=48, key="change.submit"
    )
    return _entry(
        page,
        "设置新密码",
        "首次登录需要修改密码，保存后临时密码将失效。",
        current_password,
        new_password,
        confirmation,
        feedback,
        button,
    )
