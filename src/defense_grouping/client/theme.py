"""Shared palette, typography and controls for the desktop and web clients."""

from __future__ import annotations

import os
from dataclasses import replace

import flet as ft

BACKGROUND = "#F4F6FB"
NAVY = "#143768"
PRIMARY = "#184B98"
ACCENT = "#A91C28"
INK = "#182641"
MUTED = "#586982"
BORDER = "#E2E8F2"
TINT = "#EAF2FF"
WHITE = "#FFFFFF"


def university_brand(
    *, badge_size: int, name_width: int, with_title: bool = False, key: str
) -> ft.Row:
    """Keep the university artwork at its source aspect ratios across screen sizes."""
    name = ft.Image(
        src="identity/xjtu-name.png",
        width=name_width,
        height=name_width * 181 / 714,
        fit=ft.BoxFit.CONTAIN,
        filter_quality=ft.FilterQuality.MEDIUM,
        semantics_label="西安交通大学",
        key=f"{key}.name",
    )
    label: ft.Control = name
    if with_title:
        label = ft.Column(
            [
                name,
                ft.Text(
                    "答辩分组系统",
                    size=14,
                    weight=ft.FontWeight.W_600,
                    color=NAVY,
                    style=ft.TextStyle(letter_spacing=1.4),
                ),
            ],
            tight=True,
            spacing=1,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
    return ft.Row(
        [
            ft.Image(
                src="identity/xjtu-badge.png",
                width=badge_size,
                height=badge_size,
                fit=ft.BoxFit.CONTAIN,
                filter_quality=ft.FilterQuality.MEDIUM,
                exclude_from_semantics=True,
                key=f"{key}.badge",
            ),
            label,
        ],
        spacing=10 if with_title else 13,
        key=key,
    )


def demo_mode() -> bool:
    return os.getenv("DEFENSE_DEMO") == "1"


def course_demo_label(*, key: str) -> ft.Container:
    return ft.Container(
        ft.Text("课程演示", size=12, color=ACCENT, weight=ft.FontWeight.W_500),
        bgcolor="#FCEFF0",
        border_radius=6,
        padding=ft.Padding.symmetric(horizontal=9, vertical=4),
        tooltip="软件系统分析与设计综合训练课程项目",
        visible=demo_mode(),
        key=key,
    )


def panel(
    *controls: ft.Control,
    padding: int = 20,
    spacing: int = 14,
    key: str | None = None,
) -> ft.Container:
    return ft.Container(
        ft.Column(
            list(controls),
            spacing=spacing,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        ),
        key=key,
        padding=padding,
        border=ft.Border.all(1, BORDER),
        border_radius=16,
        bgcolor=WHITE,
        shadow=ft.BoxShadow(blur_radius=12, color="#0823427A", offset=ft.Offset(0, 3)),
    )


def build_theme(*, web: bool = False) -> ft.Theme:
    font = "Defense Sans" if web else "Noto Sans CJK SC"
    states = ft.ControlState
    button = ft.ButtonStyle(
        shape=ft.RoundedRectangleBorder(radius=10),
        elevation=0,
        padding=ft.Padding.symmetric(horizontal=17, vertical=13),
        text_style=ft.TextStyle(size=14, weight=ft.FontWeight.W_600, font_family=font),
        icon_size=18,
        visual_density=ft.VisualDensity.STANDARD,
        animation_duration=140,
        overlay_color={
            states.HOVERED: "#10184B98",
            states.FOCUSED: "#1B184B98",
            states.PRESSED: "#26184B98",
        },
    )
    secondary = replace(
        button,
        bgcolor={states.DISABLED: "#F3F5F9", states.DEFAULT: WHITE},
        color={states.DISABLED: "#8996AA", states.DEFAULT: PRIMARY},
        side={
            states.FOCUSED: ft.BorderSide(1.5, PRIMARY),
            states.HOVERED: ft.BorderSide(1, "#9DAFDB"),
            states.DEFAULT: ft.BorderSide(1, "#D7DEEE"),
        },
    )
    filled = replace(
        button,
        bgcolor={states.DISABLED: "#E9EDF4", states.DEFAULT: PRIMARY},
        color={states.DISABLED: "#8996AA", states.DEFAULT: WHITE},
        overlay_color={
            states.HOVERED: "#1A0D1850",
            states.PRESSED: "#320D1850",
            states.FOCUSED: "#270D1850",
        },
        side={
            states.FOCUSED: ft.BorderSide(2, "#0E2D64"),
            states.DEFAULT: ft.BorderSide(0, "#00000000"),
        },
    )
    return ft.Theme(
        color_scheme_seed=PRIMARY,
        color_scheme=ft.ColorScheme(
            primary=PRIMARY,
            on_primary=WHITE,
            primary_container=TINT,
            on_primary_container=PRIMARY,
            secondary="#087E78",
            error="#B42318",
            surface=WHITE,
            on_surface=INK,
            on_surface_variant=MUTED,
            surface_container_low="#F6F8FC",
            surface_container_high="#EFF3FA",
            surface_container_highest="#E9EFF9",
            surface_tint=WHITE,
            outline="#AEBBD0",
            outline_variant=BORDER,
        ),
        scaffold_bgcolor=BACKGROUND,
        hover_color="#0F184B98",
        focus_color="#1A184B98",
        button_theme=ft.ButtonTheme(style=secondary),
        filled_button_theme=ft.FilledButtonTheme(style=filled),
        outlined_button_theme=ft.OutlinedButtonTheme(style=secondary),
        text_button_theme=ft.TextButtonTheme(
            style=replace(button, padding=ft.Padding.symmetric(horizontal=12, vertical=11))
        ),
        dropdown_theme=ft.DropdownTheme(
            text_style=ft.TextStyle(size=15, font_family=font, color=INK),
            menu_style=ft.MenuStyle(
                bgcolor=WHITE,
                elevation=4,
                shadow_color="#33213970",
                shape=ft.RoundedRectangleBorder(radius=12),
                side=ft.BorderSide(1, BORDER),
            ),
        ),
        popup_menu_theme=ft.PopupMenuTheme(
            color=WHITE,
            shadow_color="#33213970",
            elevation=4,
            shape=ft.RoundedRectangleBorder(radius=13, side=ft.BorderSide(1, BORDER)),
            label_text_style=ft.TextStyle(size=14, font_family=font, color=INK),
        ),
        card_theme=ft.CardTheme(
            color=WHITE,
            elevation=0,
            shape=ft.RoundedRectangleBorder(radius=16, side=ft.BorderSide(1, BORDER)),
            margin=0,
        ),
        divider_theme=ft.DividerTheme(color=BORDER, thickness=1, space=14),
        dialog_theme=ft.DialogTheme(bgcolor=WHITE, shape=ft.RoundedRectangleBorder(radius=18)),
        data_table_theme=ft.DataTableTheme(
            heading_row_color="#F1F5FC",
            heading_text_style=ft.TextStyle(
                color=INK, weight=ft.FontWeight.W_600, size=14, font_family=font
            ),
            heading_row_height=48,
            data_text_style=ft.TextStyle(size=14, color=INK, font_family=font),
            data_row_min_height=48,
            data_row_max_height=60,
            column_spacing=28,
            horizontal_margin=18,
            divider_thickness=1,
        ),
        scrollbar_theme=ft.ScrollbarTheme(
            thickness=11,
            radius=5,
            thumb_color={
                states.HOVERED: "#7C91B8",
                states.DRAGGED: "#7186AC",
                states.DEFAULT: "#869EBF",
            },
            track_visibility=True,
            track_color="#ECF0F7",
            track_border_color="#ECF0F7",
            interactive=True,
        ),
        use_material3=True,
        font_family=font,
    )
