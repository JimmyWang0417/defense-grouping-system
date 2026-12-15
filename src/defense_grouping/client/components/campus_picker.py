"""Optional local reference data for the regular, editable master-data form."""

from __future__ import annotations

import json
from collections.abc import Callable

import flet as ft

from defense_grouping.client.campus import reference
from defense_grouping.client.components.view_state import FormControl
from defense_grouping.client.theme import MUTED, NAVY, TINT


def _selector(key: str, label: str, choices: list[str], action: Callable[[], None]) -> ft.Dropdown:
    return ft.Dropdown(
        key=f"campus.{key}",
        label=label,
        options=[ft.DropdownOption(key=v, text=v) for v in choices],
        on_select=action,
        menu_height=255,
        width=980,
        expanded_insets=ft.Padding.all(0),
        col={"xs": 12, "md": 4},
    )


def _box(title: str, controls: list[ft.Control], detail: ft.Text) -> ft.Container:
    return ft.Container(
        ft.Column(
            [
                ft.Text(title, color=NAVY, weight=ft.FontWeight.W_600, size=15),
                ft.ResponsiveRow(controls, run_spacing=12),
                detail,
            ],
            spacing=13,
        ),
        padding=15,
        border_radius=12,
        bgcolor=TINT,
    )


def room_picker(form: dict[str, FormControl], refresh: Callable[[], None]) -> ft.Container:
    source = reference()
    hint = ft.Text(color=MUTED, size=13)

    def fill(**entries: str) -> None:
        for key, text in entries.items():
            field = form[key]
            assert isinstance(field, ft.TextField)
            field.value = text
            field.error = None

    def on_campus() -> None:
        names = source.buildings.get(campus.value or "", [])
        building.options = [ft.DropdownOption(key=v, text=v) for v in names]
        building.value = None
        fill(campus=campus.value or "")
        on_building()

    def on_building() -> None:
        rooms = source.rooms(campus.value or "", building.value or "")
        room.value = None
        room.options = [
            ft.DropdownOption(key=v.designation, text=f"{v.designation}　·　{v.capacity} 座")
            for v in rooms
        ]
        room.disabled = not rooms
        if rooms:
            hint.value = f"本楼收录 {len(rooms)} 间。选中后可在下方修改。"
        elif building.value:
            hint.value = "本楼暂无门牌资料，请在下方填写教室名称和容量。"
        else:
            hint.value = "选择楼宇后可查门牌，也可以直接在下方填写。"
        hint.value += f"　资料日期 {source.date}，使用前请核实借用情况。"
        fill(building=building.value or "", name="", capacity="")
        refresh()

    def on_room() -> None:
        for venue in source.rooms(campus.value or "", building.value or ""):
            if venue.designation == room.value:
                fill(
                    campus=venue.campus,
                    building=venue.building,
                    name=venue.name,
                    capacity=str(venue.capacity),
                )
                refresh()
                return

    campus = _selector("campus", "校区", list(source.buildings), on_campus)
    campus.value = next(iter(source.buildings))
    building = _selector("building", "楼宇", source.buildings[campus.value], on_building)
    room = _selector("room", "输入门牌号查找", [], on_room)
    room.editable = room.enable_filter = room.enable_search = True
    room.disabled = True
    fill(campus=campus.value)
    hint.value = (
        f"选择楼宇和门牌，或直接填写下方表格。资料日期 {source.date}，使用前请核实借用情况。"
    )
    return _box("从交大教室目录填写", [campus, building, room], hint)


def term_picker(field: FormControl, refresh: Callable[[], None]) -> ft.Container:
    schedules = reference().schedules
    empty_hint = "未设置节次表时，课程导入沿用原有的 12 节课时间。交大课程请选择冬季或夏季。"
    preview = ft.Text(empty_hint, size=13, color=MUTED)
    initial = json.loads(field.value or "{}")
    current = next((name for name, times in schedules.items() if times == initial), None)
    current = current or ("手动填写" if initial else "暂不填写")
    custom_value = field.value if current == "手动填写" else None

    def apply_selection() -> None:
        nonlocal custom_value
        period = selector.value or ""
        assert isinstance(field, ft.TextField)
        if field.visible and field.value:
            custom_value = field.value
        field.visible = period == "手动填写"
        field.error = None
        slots = schedules.get(period, {})
        if slots:
            field.value = json.dumps(slots, ensure_ascii=False)
            preview.value = "　".join(f"第{k}节 {p['start']}–{p['end']}" for k, p in slots.items())
        elif field.visible:
            field.value = custom_value or field.value or ""
            preview.value = (
                '自定义时请使用 24 小时制。例如第一节可写为 {"1":{"start":"08:00","end":"08:50"}}。'
            )
        else:
            field.value = ""
            preview.value = empty_hint

    def select() -> None:
        apply_selection()
        refresh()

    selector = _selector("season", "上课时间", ["暂不填写", *schedules, "手动填写"], select)
    selector.value = current
    field.visible = False
    apply_selection()
    return _box("交大节次表", [selector], preview)
