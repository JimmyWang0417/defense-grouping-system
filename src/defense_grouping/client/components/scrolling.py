"""Keep long forms reachable, including inside a bounded dialog."""

from __future__ import annotations

from math import ceil

import flet as ft

from defense_grouping.client.components.view_state import update_control


async def reveal_top(control: ft.Control) -> None:
    """Bring an editor above the selected row back into view."""
    parent = control.parent
    while parent is not None:
        if isinstance(parent, ft.Column) and parent.scroll:
            await parent.scroll_to(offset=0, duration=180)
            return
        parent = parent.parent


def dialog_body(form: ft.Control, *, width: int = 480) -> ft.Container:
    """Scroll only the dialog body. Flutter constrains it between the title and the actions."""

    def fit(event: ft.LayoutSizeChangeEvent[ft.LayoutControl]) -> None:
        # A scrolling Column asks Flutter for all available space, even for two lines.
        # Measure the unbounded inner form, while allowing the dialog to cap its height.
        size = ceil(event.height)
        if size > 0 and body.height != size:
            body.height = size
            update_control(body)

    body = ft.Container(
        width=width,
        content=ft.Column(
            [
                ft.Container(
                    form, padding=ft.Padding.only(top=6, right=18, bottom=8), on_size_change=fit
                )
            ],
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            scroll=ft.ScrollMode.ALWAYS,
        ),
    )
    return body
