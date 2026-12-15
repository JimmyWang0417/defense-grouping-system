import json

import flet as ft
import pytest

from defense_grouping.client.campus import reference
from defense_grouping.client.components.campus_picker import room_picker, term_picker
from scripts.build_room_catalog import extract_rooms


def test_catalog_is_offline_and_only_includes_valid_seats():
    data = reference()
    assert len(data.buildings) >= 5
    assert sum(map(len, data.buildings.values())) >= 56
    assert all(r.capacity > 0 for r in data.venues)
    assert len(set(data.venues)) == len(data.venues)
    assert all(r.building in data.buildings[r.campus] for r in data.venues)
    assert not data.rooms("雁塔校区", "综合楼")
    assert {r.name: r.capacity for r in data.rooms("兴庆校区", "主楼A")}["102"] == 96
    assert all(len(t) == 11 for t in data.schedules.values())


def test_no_occupancy_personal_or_empty_room_information_in_reference():
    row = {
        "campusName": "兴庆校区",
        "buildingName": "主楼A",
        "name": "主楼A-102",
        "type": "多媒体教室",
        "capacity": 96,
        "exam_capacity": 47,
        "teacher": "任课人",
    }
    snapshot = {
        "data": {
            "xx": {
                "0": [row, row, dict(row, capacity=0), dict(row, name="操场", type="体育场地")],
                "2": [dict(row, name="另一个房间")],
            }
        }
    }
    assert extract_rooms(snapshot) == [["兴庆校区", "主楼A", "主楼A-102", 96]]
    with pytest.raises(ValueError, match="不同容量"):
        extract_rooms({"data": {"xx": {"0": [row, dict(row, capacity=50)]}}})
    with pytest.raises(ValueError, match="没有有效"):
        extract_rooms({"data": {}})


def test_location_selection_and_clear_when_campus_changes():
    fields = {k: ft.TextField() for k in ("campus", "building", "name", "capacity")}
    picker = room_picker(fields, lambda: None)
    campus, building, room = picker.content.controls[1].controls
    building.value = "主楼A"
    building.on_select()
    room.value = "主楼A-102"
    room.on_select()
    assert [v.value for v in fields.values()] == ["兴庆校区", "主楼A", "102", "96"]
    campus.value = "雁塔校区"
    campus.on_select()
    assert room.disabled and room.value is None
    assert [v.value for v in fields.values()] == ["雁塔校区", "", "", ""]
    building.value = "综合楼"
    building.on_select()
    assert room.disabled and fields["building"].value == "综合楼"


def test_period_selection_preserves_custom_fallback():
    field = ft.TextField()
    box = term_picker(field, lambda: None)
    selector = box.content.controls[1].controls[0]
    for name, start in [("冬季", "14:00"), ("夏季", "14:30")]:
        selector.value = name
        selector.on_select()
        assert json.loads(field.value)["5"]["start"] == start
        assert not field.visible
    selector.value = "手动填写"
    selector.on_select()
    assert field.visible
    selector.value = "暂不填写"
    selector.on_select()
    assert not field.visible and not field.value


def test_reopen_term_form_preserves_selected_timetable():
    schedule = reference().schedules["夏季"]
    field = ft.TextField(value=json.dumps(schedule))
    box = term_picker(field, lambda: None)
    assert box.content.controls[1].controls[0].value == "夏季"
    assert json.loads(field.value) == schedule and not field.visible


def test_custom_timetable_survives_previewing_another_season():
    schedule = {"1": {"start": "09:15", "end": "10:05"}}
    field = ft.TextField(value=json.dumps(schedule))
    selector = term_picker(field, lambda: None).content.controls[1].controls[0]
    assert field.visible
    selector.value = "冬季"
    selector.on_select()
    selector.value = "手动填写"
    selector.on_select()
    assert json.loads(field.value) == schedule
