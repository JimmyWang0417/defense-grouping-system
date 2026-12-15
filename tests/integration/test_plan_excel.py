"""Excel round-trip tests go through the public API and the ordinary publication checks."""

from dataclasses import dataclass
from datetime import date, time
from io import BytesIO
from typing import Any

import httpx2
import pytest_asyncio
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select

from defense_grouping.models.defense import (
    ActivityRuleSet,
    DefenseGroup,
    DefenseSlot,
    PanelAssignment,
    SchedulePlan,
    StudentAssignment,
)
from defense_grouping.models.governance import AuditLog
from defense_grouping.models.master import Teacher
from tests.integration.conftest import ConfiguredSchedule, MasterHarness
from tests.integration.schedule_support import create_ready_plan


def _save(book: Workbook) -> bytes:
    output = BytesIO()
    book.save(output)
    return output.getvalue()


@dataclass
class Publication:
    harness: MasterHarness
    headers: dict[str, str]
    plan: dict[str, Any]
    original: bytes

    @property
    def path(self) -> str:
        return f"/api/v1/plans/{self.plan['id']}"

    def workbook(self) -> Workbook:
        return load_workbook(BytesIO(self.original))

    async def upload(
        self,
        content: bytes,
        *,
        action: str = "confirm",
        headers: dict[str, str] | None = None,
        filename: str = "修改后.xlsx",
    ) -> httpx2.Response:
        return await self.harness.client.post(
            f"{self.path}/excel/{action}",
            headers=headers if headers is not None else self.headers,
            files={"file": (filename, content)},
        )

    async def assert_untouched(self) -> None:
        async with self.harness.database.session() as db:
            for model, count in (
                (SchedulePlan, 1),
                (DefenseSlot, 2),
                (DefenseGroup, 2),
                (StudentAssignment, 2),
                (PanelAssignment, 4),
            ):
                assert await db.scalar(select(func.count()).select_from(model)) == count
            assert not await db.scalar(
                select(AuditLog.id).where(AuditLog.action == "plan.excel_import")
            )
        current = await self.harness.client.get(self.path, headers=self.headers)
        assert current.json() == self.plan


@pytest_asyncio.fixture
async def exported(
    master_harness: MasterHarness, configured_schedule: ConfiguredSchedule
) -> Publication:
    async with master_harness.database.session() as db:
        rules = await db.scalar(
            select(ActivityRuleSet).where(
                ActivityRuleSet.activity_id == configured_schedule.activity_id
            )
        )
        assert rules
        rules.students_per_group = 1
        rules.teacher_workload_limit = 1
        db.add_all(
            Teacher(
                department_id=master_harness.department_id,
                employee_number=f"00{i}",
                title="教授",
                name="同名评委",
                workload_limit=1,
                title_rank=5,
                is_active=True,
            )
            for i in range(3, 5)
        )
        await db.commit()
    return await _publish(master_harness, configured_schedule)


async def _publish(
    master_harness: MasterHarness, configured_schedule: ConfiguredSchedule
) -> Publication:
    headers, ready = await create_ready_plan(master_harness, configured_schedule)
    path = f"/api/v1/plans/{ready['id']}"
    published = await master_harness.client.post(f"{path}/publish", headers=headers)
    assert published.status_code == 200, published.text
    response = await master_harness.client.get(f"{path}/export", headers=headers)
    assert response.status_code == 200
    persisted = await master_harness.client.get(path, headers=headers)
    return Publication(master_harness, headers, persisted.json(), response.content)


async def test_excel_combined_changes_only_create_draft_after_confirm(
    exported: Publication,
) -> None:
    h = exported.harness
    book = exported.workbook()
    schedule = book["分组总表"]
    schedule["B2"], schedule["C2"], schedule["D2"] = date(2026, 10, 13), time(10, 15), time(12, 15)
    original_room = str(schedule["E2"].value)
    schedule["E2"] = "创新港/泓理楼/" + (
        "SCHED-101" if original_room.endswith("102") else "SCHED-102"
    )
    students = book["学生安排"]
    students["C2"], students["C3"] = students["C3"].value, students["C2"].value
    panel = book["教师安排"]
    # Exchange all panel members, then appoint the other teacher as each chair.
    for i in range(2, 6):
        panel[f"C{i}"] = schedule["A3" if i < 4 else "A2"].value
        panel[f"D{i}"] = "否" if panel[f"D{i}"].value == "是" else "是"
    content = _save(book)
    preview = await exported.upload(content, action="preview")
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert data["issues"] == [] and len(data["changes"]) == 8, data
    assert data["draft_id"] is data["version_number"] is None
    await exported.assert_untouched()
    saved = await exported.upload(content)
    assert saved.status_code == 200, saved.text
    result = saved.json()
    assert result["changes"] == data["changes"] and not result["issues"]
    assert result["version_number"] == 2 and result["draft_id"].isdecimal()
    draft_path = f"/api/v1/plans/{result['draft_id']}"
    draft = (await h.client.get(draft_path, headers=exported.headers)).json()
    assert draft["status"] == "draft" and draft["source_plan_id"] == exported.plan["id"]
    assert draft["validated_at"] is None
    one, two = draft["groups"]
    src1, src2 = exported.plan["groups"]
    assert one["slot_label"] == "2026-10-13 10:15–12:15" and one["room_id"] != src1["room_id"]
    for target, source in ((one, src2), (two, src1)):
        assert source["student_ids"] == target["student_ids"]
        assert source["teacher_ids"] == target["teacher_ids"]
        assert source["chair_id"] != target["chair_id"]
    assert (await h.client.get(exported.path, headers=exported.headers)).json() == exported.plan
    async with h.database.session() as db:
        log = await db.scalar(select(AuditLog).where(AuditLog.action == "plan.excel_import"))
        assert log and str(log.object_id) == draft["id"]
        assert log.after_summary and log.after_summary["changes"] == data["changes"]
    assert (
        await h.client.post(draft_path + "/publish", headers=exported.headers)
    ).status_code == 409
    for action in ("validate", "publish"):
        response = await h.client.post(f"{draft_path}/{action}", headers=exported.headers)
        assert response.status_code == 200, response.text
    old = await exported.upload(content)
    assert old.status_code == 409 and old.json()["error"]["code"] == "plan_not_published"
    stale = await h.client.post(
        f"{draft_path}/excel/confirm",
        headers=exported.headers,
        files={"file": ("旧版.xlsx", content)},
    )
    assert stale.status_code == 409, stale.text


async def test_excel_rejects_read_only_cells_foreign_metadata_and_invalid_assignments(
    exported: Publication,
) -> None:
    for sheet, address, value, hint in (
        ("分组总表", "H2", "临时学生", "学生安排"),
        ("分组总表", "G2", "某教师", "教师安排"),
        ("教师安排", "F2", "10:15-12:15", "分组总表"),
        ("学生安排", "A2", "外院学生", "A2"),
        ("学生安排", "C2", "不存在的组", "C2"),
        ("学生安排", "B2", "=1+1", "公式"),
        ("教室时段", "C2", "12:15", "分组总表"),
        ("分组总表", "C2", "14:00:33", "分钟"),
        ("分组总表", "C2", "23:59", "晚于"),
        ("分组总表", "E2", "创新港/泓理楼/外院", "本活动"),
        ("教师安排", "D2", "可以", "是否组长"),
    ):
        book = exported.workbook()
        book["分组总表"]["B2"] = date(2026, 10, 20)
        book[sheet][address] = value
        result = await exported.upload(_save(book))
        assert result.status_code == 200 and hint in result.json()["issues"][0], result.text
        assert not result.json()["draft_id"]
    for index in (2, 3, 4):
        book = exported.workbook()
        book["方案信息"][f"B{index}"] = 999
        result = await exported.upload(_save(book))
        assert (
            result.status_code == 409 and result.json()["error"]["code"] == "plan_workbook_mismatch"
        )
    for invalid in ("是", "否"):
        book = exported.workbook()
        book["教师安排"]["D2"] = book["教师安排"]["D3"] = invalid
        result = await exported.upload(_save(book))
        assert "恰好有一位组长" in result.json()["issues"][0]
    await exported.assert_untouched()


async def test_excel_swap_occupied_slots_as_one_batch_and_conflict_rolls_back(
    exported: Publication,
) -> None:
    book = exported.workbook()
    schedule = book["分组总表"]
    for col in ("B", "C", "D", "E"):
        schedule[f"{col}2"], schedule[f"{col}3"] = (
            schedule[f"{col}3"].value,
            schedule[f"{col}2"].value,
        )
    result = await exported.upload(_save(book), action="preview")
    assert result.status_code == 200 and not result.json()["issues"], result.text
    await exported.assert_untouched()
    for offset in (0, 15):
        book = exported.workbook()
        schedule = book["分组总表"]
        for col in ("B", "C", "D", "E"):
            schedule[f"{col}2"] = schedule[f"{col}3"].value
        if offset:
            start = time.fromisoformat(str(schedule["C3"].value))
            schedule["C2"] = time(hour=start.hour, minute=offset)
        for action in ("preview", "confirm"):
            response = await exported.upload(_save(book), action=action)
            assert response.status_code == 200 and "教室" in response.json()["issues"][0], (
                response.text
            )
            assert response.json()["draft_id"] is None
        await exported.assert_untouched()
    book = exported.workbook()
    book["分组总表"]["B2"] = date(2026, 10, 20)
    book["学生安排"]["C2"] = book["学生安排"]["C3"].value
    response = await exported.upload(_save(book))
    assert "学生数" in response.json()["issues"][0], response.text
    await exported.assert_untouched()


async def test_excel_rechecks_on_confirm_and_preserves_existing_assignment(
    exported: Publication,
) -> None:
    book = exported.workbook()
    book["分组总表"]["B2"] = "2026/10/21"
    book["分组总表"]["C2"] = 8.25 / 24
    book["分组总表"]["D2"] = 10.25 / 24
    content = _save(book)
    preview = await exported.upload(content, action="preview")
    assert preview.status_code == 200 and not preview.json()["issues"]
    assert "08:15–10:15" in preview.json()["changes"][0]
    async with exported.harness.database.session() as db:
        rules = await db.scalar(select(ActivityRuleSet))
        assert rules
        rules.chair_min_title_rank = 8
        await db.commit()
    response = await exported.upload(content)
    assert response.status_code == 200 and response.json()["issues"], response.text
    await exported.assert_untouched()


async def test_excel_rejects_wrong_file_unmodified_file_and_unauthorized_access(
    exported: Publication,
) -> None:
    book = exported.workbook()
    book.remove(book["教室时段"])
    for action in ("preview", "confirm"):
        original = await exported.upload(exported.original, action=action)
        assert "没有可导入" in original.json()["issues"][0]
        missing = await exported.upload(_save(book), action=action)
        assert "六张" in missing.json()["issues"][0]
        for name in ("teacher-user", "other-admin"):
            headers = await exported.harness.headers(name)
            response = await exported.upload(exported.original, action=action, headers=headers)
            assert response.status_code == 403, response.text
    for name, content, expected in (
        ("空.xlsx", b"", 422),
        ("错误.xlsx", b"not a zip", 422),
        ("带宏.xlsm", exported.original, 422),
        ("超限.xlsx", b"x" * (20 * 1024 * 1024 + 1), 413),
    ):
        response = await exported.upload(content, filename=name)
        assert response.status_code == expected, response.text
    await exported.assert_untouched()


async def test_excel_sorted_rows_and_repeat_teachers_target_the_intended_group(
    master_harness: MasterHarness, configured_schedule: ConfiguredSchedule
) -> None:
    async with master_harness.database.session() as db:
        rules = await db.scalar(select(ActivityRuleSet))
        assert rules
        rules.students_per_group = 1
        await db.commit()
    exported = await _publish(master_harness, configured_schedule)
    book = exported.workbook()
    # A teacher appears twice and the workbook is sorted differently from the export.
    for sheet in book.worksheets:
        rows = list(sheet.iter_rows(min_row=2, values_only=True))
        for i, values in enumerate(reversed(rows), start=2):
            for j, value in enumerate(values, start=1):
                sheet.cell(row=i, column=j).value = value
    result = await exported.upload(_save(book))
    assert "没有可导入" in result.json()["issues"][0], result.text
    await exported.assert_untouched()
    panel = book["教师安排"]
    assert panel["A2"].value == panel["A4"].value and panel["C2"].value != panel["C4"].value
    panel["C2"] = panel["C4"].value
    duplicate = await exported.upload(_save(book))
    assert "重复" in duplicate.json()["issues"][0]
    await exported.assert_untouched()
    panel["C2"] = panel["C3"].value
    panel["D2"], panel["D3"] = panel["D3"].value, panel["D2"].value
    result = await exported.upload(_save(book))
    assert not result.json()["issues"] and len(result.json()["changes"]) == 2, result.text
    draft = await master_harness.client.get(
        f"/api/v1/plans/{result.json()['draft_id']}",
        headers=exported.headers,
    )
    before = {g["code"]: g["chair_id"] for g in exported.plan["groups"]}
    changed = [g["code"] for g in draft.json()["groups"] if before[g["code"]] != g["chair_id"]]
    assert changed == [panel["C2"].value]
