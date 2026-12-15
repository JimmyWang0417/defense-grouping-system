"""Named choices and pagination shared by the data entry screens."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

import flet as ft

from defense_grouping.client.api_client import ApiClient, ApiError
from defense_grouping.client.components.view_state import update_control

Row = dict[str, Any]


async def all_records(client: ApiClient, resource: str) -> list[Row]:
    """Read the complete permitted lookup, including departments beyond the first page."""
    page = 1
    rows: list[Row] = []
    while True:
        response = await client.request(
            "GET", f"/api/v1/{resource}", params={"page": page, "page_size": 200}
        )
        items = response.get("items")
        if not isinstance(items, list):
            raise ApiError("invalid_list", "选项加载失败，请刷新页面", "-")
        rows.extend(items)
        if not items or len(rows) >= response.get("total", len(rows)):
            return rows
        page += 1


def option_name(item: Row) -> str:
    number = item.get("employee_number") or item.get("student_number") or item.get("code")
    name = str(item.get("name") or "")
    return f"{number} · {name}" if number else name


def set_options(
    picker: ft.Dropdown,
    rows: Iterable[Row],
    *,
    department: str | None = None,
    key: str = "id",
    auto_select: bool = False,
    optional: bool = False,
) -> None:
    options = [
        ft.DropdownOption(key=str(row[key]), text=option_name(row))
        for row in rows
        if row.get("is_active", True)
        and (department is None or row.get("department_id") == department)
    ]
    if picker.value not in {option.key for option in options}:
        picker.value = str(options[0].key) if auto_select and len(options) == 1 else None
    if optional:
        options.insert(0, ft.DropdownOption(key="", text="不关联学期"))
    picker.options = options
    picker.disabled = not options
    picker.error_text = None


def wide_table(table: ft.DataTable, *, minimum: int) -> ft.Row:
    """Fit the card on desktop and allow horizontal scrolling on small screens."""
    table.width = minimum

    def fit(event: ft.LayoutSizeChangeEvent[ft.LayoutControl]) -> None:
        width = max(minimum, int(event.width))
        if table.width != width:
            table.width = width
            update_control(table)

    return ft.Row([table], scroll=ft.ScrollMode.ALWAYS, on_size_change=fit)


def page_controls(
    *,
    page: int,
    page_size: int,
    total: int,
    change: Callable[[int], Awaitable[None]],
    key: str,
) -> ft.Row:
    pages = max(1, (total + page_size - 1) // page_size)

    async def previous() -> None:
        await change(max(1, page - 1))

    async def following() -> None:
        await change(min(pages, page + 1))

    return ft.Row(
        controls=[
            ft.Text(f"第 {page} / {pages} 页  ·  共 {total} 条", color="#52647D", size=13),
            ft.IconButton(
                icon=ft.Icons.CHEVRON_LEFT,
                tooltip="上一页",
                key=f"{key}.previous",
                disabled=page <= 1,
                on_click=previous,
            ),
            ft.IconButton(
                icon=ft.Icons.CHEVRON_RIGHT,
                tooltip="下一页",
                key=f"{key}.next",
                disabled=page >= pages,
                on_click=following,
            ),
        ],
        alignment=ft.MainAxisAlignment.END,
        spacing=4,
    )
