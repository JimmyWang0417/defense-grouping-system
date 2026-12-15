"""Period conversion shared by the term editor and workbook preflight."""

from __future__ import annotations

import re
from datetime import time
from itertools import pairwise


def _clock(value: object, key: str) -> time:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        raise ValueError(f"第 {key} 节请使用 24 小时制时间，例如 08:00")
    return time.fromisoformat(value)


def parse_sections(values: dict[str, object]) -> dict[int, tuple[time, time]]:
    """A partial table must not inherit missing periods from another clock."""
    slots: dict[int, tuple[time, time]] = {}
    for key, item in values.items():
        if not re.fullmatch(r"[1-9][0-9]?", key) or int(key) > 30:
            raise ValueError("节次编号请用 1 至 30 的整数")
        spec = item if isinstance(item, dict) else {}
        start, end = _clock(spec.get("start"), key), _clock(spec.get("end"), key)
        if start >= end:
            raise ValueError(f"第 {key} 节的下课时间应晚于上课时间")
        slots[int(key)] = (start, end)
    for a, b in pairwise(sorted(slots)):
        if slots[a][1] > slots[b][0]:
            raise ValueError(f"第 {a} 节和第 {b} 节的时间重叠或顺序颠倒")
    return slots
