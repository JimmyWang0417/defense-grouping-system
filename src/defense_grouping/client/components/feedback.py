from uuid import UUID

import flet as ft

from defense_grouping.client.api_client import ApiError
from defense_grouping.client.theme import BORDER, INK, MUTED, PRIMARY, TINT, WHITE


def request_suffix(request_id: str) -> str:
    """Keep diagnostic UUIDs in the audit log, while showing short support references."""
    if not request_id or request_id == "-":
        return ""
    try:
        UUID(request_id)
    except ValueError:
        return f"（请求编号：{request_id}）"
    return ""


def format_api_error(error: ApiError) -> str:
    field_details = "；".join(f"{field}：{message}" for field, message in error.fields.items())
    details = f"（{field_details}）" if field_details else ""
    return f"{error.message}{details}{request_suffix(error.request_id)}"


def error_banner(error: ApiError) -> ft.Container:
    return ft.Container(
        content=ft.Row(
            controls=[
                ft.Icon(ft.Icons.ERROR_OUTLINE, color=ft.Colors.RED_600),
                ft.Text(format_api_error(error), selectable=True, expand=True),
            ]
        ),
        padding=12,
        bgcolor=ft.Colors.RED_50,
        border_radius=8,
    )


def status_view(
    code: int,
    title: str,
    message: str,
    *,
    action: ft.Control | None = None,
) -> ft.Container:
    icon = {
        403: ft.Icons.LOCK_OUTLINE,
        404: ft.Icons.SEARCH_OFF_ROUNDED,
    }.get(code, ft.Icons.CLOUD_OFF_OUTLINED)
    details: list[ft.Control] = [
        ft.Container(
            ft.Icon(icon, size=32, color=PRIMARY),
            padding=16,
            bgcolor=TINT,
            border_radius=20,
        ),
        ft.Text(
            f"{code}  ·  {title}",
            size=24,
            weight=ft.FontWeight.BOLD,
            color=INK,
            text_align=ft.TextAlign.CENTER,
            key="status.title",
        ),
        ft.Text(message, color=MUTED, size=15, selectable=True, text_align=ft.TextAlign.CENTER),
    ]
    if action is not None:
        details.append(ft.Container(action, padding=ft.Padding.only(top=8)))
    return ft.Container(
        ft.Container(
            ft.Column(
                details, horizontal_alignment=ft.CrossAxisAlignment.CENTER, tight=True, spacing=16
            ),
            width=590,
            padding=36,
            bgcolor=WHITE,
            border=ft.Border.all(1, BORDER),
            border_radius=20,
            shadow=ft.BoxShadow(blur_radius=18, color="#0A23427A", offset=ft.Offset(0, 4)),
        ),
        alignment=ft.Alignment.CENTER,
        padding=ft.Padding.symmetric(vertical=50),
        key=f"status.{code}",
    )
