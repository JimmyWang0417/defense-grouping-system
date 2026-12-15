"""Shared visual language for an arrangement, whether viewed by a teacher or registrar."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

import flet as ft

from defense_grouping.client.theme import BORDER, INK, MUTED, PRIMARY, TINT, WHITE


def group_name(code: object) -> str:
    text = str(code or "待分组")
    match = re.fullmatch(r"group-(\d+)", text)
    return f"第 {match[1]} 组" if match else text


def badge(text: str, *, color: str = PRIMARY, background: str = TINT) -> ft.Container:
    return ft.Container(
        ft.Text(text, color=color, size=13, weight=ft.FontWeight.W_600),
        bgcolor=background,
        border_radius=7,
        padding=ft.Padding.symmetric(horizontal=11, vertical=6),
    )


def people_row(title: str, people: list[dict[str, Any]]) -> ft.Row:
    """Keep each name next to its school number on all screen widths."""
    return ft.Row(
        [
            ft.Text(title, color=MUTED, size=14, width=82, weight=ft.FontWeight.W_600),
            *[
                ft.Row(
                    [
                        ft.Text(
                            p.get("name") or "姓名待补",
                            size=15,
                            color=INK,
                            weight=ft.FontWeight.W_600,
                            selectable=True,
                        ),
                        ft.Text(str(p.get("number") or ""), size=14, color=MUTED, selectable=True),
                    ],
                    tight=True,
                    spacing=7,
                )
                for p in people
            ],
        ],
        wrap=True,
        run_spacing=6,
        spacing=22,
    )


def date_title(value: str) -> str:
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return value or "日期待定"
    weekday = "一二三四五六日"[day.weekday()]
    return f"{day.year} 年 {day.month} 月 {day.day} 日   星期{weekday}"


def time_tile(start: str, end: str, *, custom: bool = False) -> ft.Container:
    """A time block remains legible even when a dense group wraps to a new line."""
    morning = start < "12:00"
    color = PRIMARY if morning else "#04776E"
    interval = ft.Text(f"{start}–{end}", size=21, weight=ft.FontWeight.BOLD, color=color)
    return ft.Container(
        ft.Column(
            [
                ft.Row(
                    [
                        ft.Icon(ft.Icons.SCHEDULE_ROUNDED, size=17, color=color),
                        ft.Text(
                            ("上午" if morning else "下午") + ("  ·  已微调" if custom else "场"),
                            size=13,
                            weight=ft.FontWeight.W_600,
                            color=color,
                        ),
                    ],
                    spacing=6,
                    tight=True,
                ),
                interval,
            ],
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=4,
            tight=True,
        ),
        gradient=ft.LinearGradient(
            begin=ft.Alignment.TOP_LEFT,
            end=ft.Alignment.BOTTOM_RIGHT,
            colors=["#E9EEFF", "#F2F6FF"] if morning else ["#DFF6F0", "#F0FBF8"],
        ),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=16, vertical=16),
        col={"xs": 12, "md": 3, "xl": 2},
    )


def roster(title: str, people: list[dict[str, Any]]) -> ft.Column:
    return ft.Column(
        [
            ft.Text(title, size=14, color=MUTED, weight=ft.FontWeight.W_500),
            ft.Row(
                [
                    ft.Container(
                        ft.Row(
                            [
                                ft.Text(
                                    str(person.get("name") or "姓名待补"),
                                    size=15,
                                    color=INK,
                                    weight=ft.FontWeight.W_600,
                                    selectable=True,
                                ),
                                ft.Text(
                                    str(person.get("number") or ""),
                                    size=14,
                                    color=MUTED,
                                    selectable=True,
                                ),
                            ],
                            tight=True,
                            spacing=8,
                        ),
                        bgcolor="#F5F7FB",
                        padding=ft.Padding.symmetric(horizontal=11, vertical=7),
                        border_radius=8,
                    )
                    for person in people
                ],
                wrap=True,
                spacing=8,
                run_spacing=8,
            ),
        ],
        spacing=8,
        tight=True,
    )


def location(room: str) -> ft.Row:
    return ft.Row(
        [
            ft.Icon(ft.Icons.LOCATION_ON_OUTLINED, size=19, color=MUTED),
            ft.Text(room, size=15, weight=ft.FontWeight.W_500, color=INK),
        ],
        tight=True,
        spacing=4,
    )


def timetable_card(
    start: str,
    end: str,
    body: list[ft.Control],
    *,
    custom: bool = False,
    actions: list[ft.Control] | None = None,
) -> ft.Container:
    tile = time_tile(start, end, custom=custom)
    # The centre column takes the remaining grid. Actions move below on narrow screens.
    right = bool(actions)
    details = ft.Column(
        body,
        spacing=10,
        tight=True,
        col={"xs": 12, "md": 6 if right else 9, "lg": 7 if right else 9, "xl": 8 if right else 10},
    )
    columns: list[ft.Control] = [tile, details]
    if actions:
        columns.append(
            ft.Row(
                actions,
                wrap=True,
                alignment=ft.MainAxisAlignment.END,
                col={"xs": 12, "md": 3, "lg": 2, "xl": 2},
            )
        )
    return ft.Container(
        ft.ResponsiveRow(
            columns, spacing=18, run_spacing=12, vertical_alignment=ft.CrossAxisAlignment.START
        ),
        padding=18,
        bgcolor=WHITE,
        border_radius=16,
        border=ft.Border.all(1, BORDER),
        shadow=ft.BoxShadow(blur_radius=12, color="#0823427A", offset=ft.Offset(0, 3)),
    )
