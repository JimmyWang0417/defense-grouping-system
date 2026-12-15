"""Compare an edited workbook with the current publication's own six-sheet export."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time
from io import BytesIO
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.datetime import from_excel
from pydantic import ValidationError

from defense_grouping.api.errors import APIError
from defense_grouping.scheduling.schemas import ManualTime

# Zero-based indices. Derived columns still describe the original publication.
EDITABLE = {"分组总表": {1, 2, 3, 4}, "学生安排": {2}, "教师安排": {2, 3}}
SHEETS = {*EDITABLE, "教室时段", "冲突与例外", "方案信息"}
HINTS = {
    "分组总表": "改时间或教室请填 B 至 E 列，改人员请到「学生安排」或「教师安排」。",
    "学生安排": "换组请改 C 列组号，时间和教室请到「分组总表」修改。",
    "教师安排": "请改 C 列组号或 D 列是否组长，时间和教室请到「分组总表」修改。",
    "教室时段": "同组的时间和教室请在「分组总表」B 至 E 列修改。",
    "冲突与例外": "例外必须在系统中申请并审批。",
    "方案信息": "请使用当前活动最新发布的原始工作簿，保留方案信息。",
}

type Row = tuple[str, ...]
type Sheets = dict[str, list[Row]]


class WorkbookIssue(ValueError):
    """An actionable error that can be shown alongside the proposed changes."""


@dataclass
class GroupEdit:
    row: int
    # An unchanged cell must retain the exact source slot, including any seconds
    # that were not displayed by the legacy minute-precision export.
    interval: ManualTime | None
    room: str
    students: list[str] = field(default_factory=list)
    teachers: dict[str, bool] = field(default_factory=dict)


def _value(value: object, sheet: str, column: int, epoch: datetime) -> str:
    # openpyxl converts formatted dates/times. Also accept plain Excel serials
    # in the three scheduling columns (including workbooks using the 1904 epoch).
    if (
        sheet == "分组总表"
        and isinstance(value, int | float)
        and not isinstance(value, bool)
        and (column == 1 or (column in (2, 3) and 0 <= value < 1))
    ):
        value = from_excel(value, epoch)
    if isinstance(value, datetime) and value.time() == time.min:
        value = value.date()
    if isinstance(value, time) and not (value.tzinfo or value.second or value.microsecond):
        return value.strftime("%H:%M")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return "" if value is None else str(value)


def read_workbook(content: bytes) -> Sheets:
    """Bound both compressed input (at the route) and expanded workbook data."""
    try:
        with ZipFile(BytesIO(content)) as archive:
            parts = archive.infolist()
            if len(parts) > 512 or sum(p.file_size for p in parts) > 64 * 1024**2:
                raise APIError(
                    status_code=413, code="workbook_too_large", message="工作簿解压后过大"
                )
            if any(p.filename.lower().endswith("vbaproject.bin") for p in parts) or (
                b"macroenabled" in archive.read("[Content_Types].xml").lower()
            ):
                raise WorkbookIssue("请另存为不含宏的 .xlsx 工作簿后上传。")
        book = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
        try:
            if set(book.sheetnames) != SHEETS or len(book.worksheets) != len(SHEETS):
                raise WorkbookIssue("请上传本方案导出的工作簿，保留原有六张工作表及表名。")
            result: Sheets = {}
            for sheet in book.worksheets:
                # Read actual cells even when a spreadsheet editor saved stale dimensions.
                sheet.reset_dimensions()
                rows: list[Row] = []
                for number, cells in enumerate(sheet.iter_rows(), start=1):
                    if number > 20_001 or len(cells) > 32:
                        raise WorkbookIssue(f"「{sheet.title}」超出导出表范围，最多 20000 条记录。")
                    for cell in cells:
                        if cell.data_type in ("f", "e"):
                            raise WorkbookIssue(
                                f"「{sheet.title}」{cell.coordinate} 请填写实际值，不支持公式或错误值。"
                            )
                    rows.append(
                        tuple(
                            _value(c.value, sheet.title, i, book.epoch) for i, c in enumerate(cells)
                        )
                    )
                # Excel may save trailing styled cells and rows after deleting a value.
                while rows and not any(rows[-1]):
                    rows.pop()
                result[sheet.title] = rows
            return result
        finally:
            book.close()
    except (WorkbookIssue, APIError):
        raise
    except Exception as exc:
        # ZIP, XML and spreadsheet readers raise different errors for corrupt files.
        raise APIError(
            status_code=422,
            code="invalid_plan_workbook",
            message="无法读取工作簿，请确认是未加密的 .xlsx 文件，并重新导出后再试。",
        ) from exc


def _width(row: Row, size: int, location: str) -> Row:
    if any(row[size:]):
        raise WorkbookIssue(f"{location} 有额外的列，请保留导出时的列。")
    return row[:size] + ("",) * max(0, size - len(row))


def _matched_rows(name: str, source: Sheets, edited: Sheets) -> list[tuple[int, Row, Row]]:
    """Use immutable values as a row key. A teacher can appear in several groups."""
    header, *before = source[name]
    after = edited[name]
    width = len(header)
    if not after or _width(after[0], width, name) != header:
        raise WorkbookIssue(f"「{name}」第 1 行表头有变化，请恢复导出时的列名和顺序。")
    if name == "方案信息":
        # A different edition can have different metrics (and a different row count).
        if sorted(before) != sorted(_width(row, width, name) for row in after[1:]):
            raise APIError(
                status_code=409,
                code="plan_workbook_mismatch",
                message=f"「方案信息」与所选发布版本不符。{HINTS[name]}",
            )
        return []
    if len(before) != len(after) - 1:
        raise WorkbookIssue(f"「{name}」记录数不符，请保留原来的 {len(before)} 行数据。")

    immutable = [i for i in range(width) if i not in EDITABLE.get(name, set())]

    def key(row: Row) -> Row:
        return tuple(row[i] for i in immutable)

    expected = [_width(row, width, name) for row in before]
    by_key = {key(row): row for row in expected}
    if len(by_key) != len(before):
        raise WorkbookIssue(f"「{name}」原始记录有重复，请重新导出当前方案。")
    matched = []
    for number, raw in enumerate(after[1:], start=2):
        location = f"「{name}」第 {number} 行"
        new = _width(raw, width, location)
        old = by_key.pop(key(new), None)
        if old is None:
            # Use the original row to locate accidental edits; sorting intact rows is fine.
            original = expected[number - 2]
            changed = [
                f"{get_column_letter(i + 1)}{number}（{header[i]}）"
                for i in immutable
                if original[i] != new[i]
            ]
            note = "、".join(changed) + "为只读列" if changed else "记录重复或被替换"
            raise WorkbookIssue(f"{location}{note}。{HINTS[name]}")
        matched.append((number, old, new))
    return matched


def _clock(text: str) -> time:
    value = text.strip()
    if ":" not in value:
        raise ValueError("missing minutes")
    if value.index(":") == 1:
        value = "0" + value
    return time.fromisoformat(value)


def _interval(row: Row, number: int) -> ManualTime:
    try:
        year, month, day_number = row[1].strip().replace("/", "-").split("-")
        day = date(int(year), int(month), int(day_number))
        if day == date.min or len(year) != 4:
            raise ValueError("invalid calendar date")
        start, end = _clock(row[2]), _clock(row[3])
    except ValueError as exc:
        raise WorkbookIssue(
            f"「分组总表」B{number}:D{number} 请填写日期和时间，例如 2026-12-21、10:15、12:15。"
        ) from exc
    try:
        return ManualTime(date=day, start_time=start, end_time=end)
    except ValidationError as exc:
        raise WorkbookIssue(
            f"「分组总表」C{number}:D{number} 请按分钟填写，结束时间必须晚于开始时间。"
        ) from exc


def _group_code(value: str, groups: dict[str, GroupEdit], location: str) -> str:
    code = value.strip()
    if code in groups:
        return code
    if code.isdecimal():
        matches = groups.keys() & {f"第 {code} 组", f"第{code}组", f"group-{code}"}
        if len(matches) == 1:
            return matches.pop()
    raise WorkbookIssue(f"{location} 组号无效，请复制「分组总表」A 列中已有的组号。")


def compare_workbooks(source: Sheets, edited: Sheets, changes: list[str]) -> dict[str, GroupEdit]:
    for title in ("方案信息", "教室时段", "冲突与例外"):
        _matched_rows(title, source, edited)

    groups: dict[str, GroupEdit] = {}
    occupied: dict[tuple[date, time, time, str], str] = {}
    for number, old, new in _matched_rows("分组总表", source, edited):
        code, room = old[0], new[4].strip()
        interval = _interval(new, number)
        key = (interval.date, interval.start_time, interval.end_time, room)
        if key in occupied:
            raise WorkbookIssue(
                f"「分组总表」第 {number} 行，{code} 与 {occupied[key]} 同时占用同一教室。"
            )
        occupied[key] = code
        changed_time = interval != _interval(old, number)
        groups[code] = GroupEdit(number, interval if changed_time else None, room)
        if changed_time:
            changes.append(
                f"{code} 时间从 {old[1]} {old[2]}–{old[3]} 改为 "
                f"{interval.date} {interval.start_time:%H:%M}–{interval.end_time:%H:%M}"
            )
        if room != old[4]:
            changes.append(f"{code} 教室从 {old[4]} 改为 {room}")

    for number, old, new in _matched_rows("学生安排", source, edited):
        group = _group_code(new[2], groups, f"「学生安排」C{number}")
        groups[group].students.append(old[0])
        if group != old[2]:
            changes.append(f"学生 {old[1]}（{old[0]}）从 {old[2]} 调至 {group}")

    before: dict[str, set[tuple[str, bool]]] = defaultdict(set)
    after: dict[str, set[tuple[str, bool]]] = defaultdict(set)
    teachers: dict[str, str] = {}
    for number, old, new in _matched_rows("教师安排", source, edited):
        group = _group_code(new[2], groups, f"「教师安排」C{number}")
        employee, chair = old[0], new[3].strip()
        if chair not in ("是", "否"):
            raise WorkbookIssue(f"「教师安排」D{number} 是否组长只能填写“是”或“否”。")
        if employee in groups[group].teachers:
            raise WorkbookIssue(f"「教师安排」C{number} {old[1]} 在 {group} 重复，请核对组号。")
        groups[group].teachers[employee] = chair == "是"
        teachers[employee] = old[1]
        before[employee].add((old[2], old[3] == "是"))
        after[employee].add((group, chair == "是"))
    for code, edit in groups.items():
        if sum(edit.teachers.values()) != 1:
            raise WorkbookIssue(f"「教师安排」D 列，{code} 必须恰好有一位组长。")

    def panel(items: set[tuple[str, bool]]) -> str:
        return "、".join(f"{g}{'组长' if chair else '评委'}" for g, chair in sorted(items))

    for employee, name in teachers.items():
        if before[employee] != after[employee]:
            changes.append(
                f"教师 {name}（{employee}）从 {panel(before[employee])} 改为 {panel(after[employee])}"
            )
    if not changes:
        raise WorkbookIssue("没有可导入的变化，请先修改分组总表的时间或教室，或调整师生安排。")
    return groups
