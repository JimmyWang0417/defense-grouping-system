from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from defense_grouping.governance.audit import (
    AuditMutationError,
    redact_summary,
    write_audit,
)
from defense_grouping.models.defense import DefenseSlot, SchedulePlan
from defense_grouping.models.governance import AuditLog
from defense_grouping.models.master import Student, Teacher
from tests.integration.schedule_support import create_ready_plan


@pytest.mark.asyncio
async def test_export_matches_published_plan(master_harness, configured_schedule) -> None:
    headers, ready = await create_ready_plan(master_harness, configured_schedule)
    published = await master_harness.client.post(
        f"/api/v1/plans/{ready['id']}/publish",
        headers=headers,
    )
    assert published.status_code == 200

    response = await master_harness.client.get(
        f"/api/v1/plans/{ready['id']}/export",
        headers=headers,
    )

    assert response.status_code == 200, response.text
    workbook = load_workbook(BytesIO(response.content), read_only=True)
    assert workbook.sheetnames == [
        "分组总表",
        "教师安排",
        "学生安排",
        "教室时段",
        "冲突与例外",
        "方案信息",
    ]
    assert workbook["分组总表"]["A2"].value == published.json()["groups"][0]["code"]
    assert workbook["方案信息"]["B2"].value == published.json()["version_number"]
    metadata = dict(workbook["方案信息"].iter_rows(min_row=2, values_only=True))
    assert metadata["状态"] == "已发布"
    assert metadata["活动名称"] == "Task 8 集成答辩"
    assert (
        metadata["加权总罚分（越低越好）"] == published.json()["quality_metrics"]["weighted_total"]
    )
    assert metadata["最大组与最小组人数差"] == 0
    assert not any("_" in name for name in metadata)


@pytest.mark.asyncio
async def test_export_resolves_scoped_exceptions_and_formats_literal_text(
    master_harness, configured_schedule
) -> None:
    headers, ready = await create_ready_plan(master_harness, configured_schedule)
    published = await master_harness.client.post(
        f"/api/v1/plans/{ready['id']}/publish", headers=headers
    )
    assert published.status_code == 200
    schedule = configured_schedule
    async with master_harness.database.session() as session:
        plan = await session.get(SchedulePlan, int(ready["id"]))
        plan.published_at = datetime(2026, 10, 11, 17, 5, 9, tzinfo=UTC)
        plan.quality_metrics = {"manually_adjusted": True}
        student = await session.get(Student, schedule.student_ids[0])
        student.student_number = "00001234"
        student.name = "姓名较长的测试学生甲"
        reviewer = await session.get(Teacher, schedule.teacher_ids[0])
        reviewer.employee_number = "00017"
        reviewer.name = "=1+1"
        # The advisor and the second time interval need not be in the displayed group.
        advisor = await session.get(Teacher, schedule.teacher_ids[2])
        advisor.employee_number = "00709"
        other_slot_id = next(
            key for key in schedule.slot_ids if key != int(ready["groups"][0]["slot_id"])
        )
        other_slot = await session.get(DefenseSlot, other_slot_id)
        expected_slot = (
            f"{other_slot.slot_date} {other_slot.start_time:%H:%M}-{other_slot.end_time:%H:%M}"
        )
        plan.exception_snapshot = [
            {
                "id": "301",
                "constraint_code": "advisor_conflict",
                "teacher_id": str(advisor.id),
                "student_id": student.id,
            },
            {
                "id": "302",
                "constraint_code": "course_conflict",
                "person_id": str(student.id),
                "slot_id": str(other_slot_id),
            },
            {
                "id": "303",
                "constraint_code": "leave_conflict",
                "person_id": reviewer.id,
                "slot_id": other_slot_id,
            },
            {"id": "304", "constraint_code": "workload_limit", "teacher_id": reviewer.id},
            {
                "id": "305",
                "constraint_code": "workload_limit",
                "teacher_id": master_harness.other_teacher_id,
            },
        ]
        await session.commit()

    response = await master_harness.client.get(
        f"/api/v1/plans/{ready['id']}/export", headers=headers
    )
    assert response.status_code == 200, response.text
    workbook = load_workbook(BytesIO(response.content))
    exceptions = workbook["冲突与例外"]
    assert list(exceptions.values) == [
        ("例外编号", "约束类型", "教师", "学生", "人员", "时段"),
        ("301", "导师回避", "00709 学生导师", "00001234 姓名较长的测试学生甲", None, None),
        ("302", "课程冲突", None, None, "学生 00001234 姓名较长的测试学生甲", expected_slot),
        ("303", "请假冲突", None, None, "教师 00017 =1+1", expected_slot),
        ("304", "教师工作量上限", "00017 =1+1", None, None, None),
        ("305", "教师工作量上限", "未找到教师档案", None, None, None),
    ]
    metadata = dict(workbook["方案信息"].iter_rows(min_row=2, values_only=True))
    assert metadata["是否手动调整"] == "是"
    assert "北京时间" in metadata["时间基准"]
    published_at = datetime.fromisoformat(metadata["发布时间"])
    assert published_at.utcoffset() == timedelta(hours=8)
    assert published_at.strftime("%Y-%m-%d %H:%M:%S") == "2026-10-12 01:05:09"
    teachers = workbook["教师安排"]
    assert teachers["A2"].value == "00017"
    assert teachers["B2"].value == "=1+1"
    assert teachers["B2"].data_type == "s"
    for sheet in workbook.worksheets:
        assert sheet.freeze_panes == "A2"
        assert sheet.auto_filter.ref == sheet.dimensions
        assert all(cell.data_type != "f" for row in sheet for cell in row)
    summary = workbook["分组总表"]
    assert summary["H2"].alignment.wrap_text
    assert "\n" in summary["H2"].value
    assert summary.row_dimensions[2].height >= 34
    assert exceptions.column_dimensions["E"].width >= 34


@pytest.mark.asyncio
async def test_audit_redaction_and_query(master_harness) -> None:
    summary = {
        "username": "admin",
        "password": "secret",
        "nested": {"token": "jwt", "safe": "visible"},
        "items": [{"refresh_token": "refresh"}],
    }
    assert redact_summary(summary) == {
        "username": "admin",
        "password": "[REDACTED]",
        "nested": {"token": "[REDACTED]", "safe": "visible"},
        "items": [{"refresh_token": "[REDACTED]"}],
    }
    async with master_harness.database.session() as session:
        await write_audit(
            session,
            actor_id=None,
            action="test.redaction",
            object_type="test",
            object_id=None,
            request_id="audit-redaction-request",
            before_summary=None,
            after_summary=summary,
        )
        await session.commit()

    response = await master_harness.client.get(
        "/api/v1/audit-logs?action=test.redaction",
        headers=await master_harness.headers("system-admin"),
    )

    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["after_summary"]["password"] == "[REDACTED]"
    assert response.json()["items"][0]["after_summary"]["nested"]["token"] == "[REDACTED]"


@pytest.mark.asyncio
async def test_successful_write_request_has_request_id_audit(master_harness) -> None:
    request_id = "master-write-audit"
    response = await master_harness.client.post(
        "/api/v1/departments",
        headers={**(await master_harness.headers("system-admin")), "X-Request-ID": request_id},
        json={"code": "AUDIT", "name": "审计测试学院"},
    )
    assert response.status_code == 201

    logs = await master_harness.client.get(
        f"/api/v1/audit-logs?request_id={request_id}",
        headers=await master_harness.headers("system-admin"),
    )
    assert logs.status_code == 200
    assert logs.json()["total"] == 1
    assert logs.json()["items"][0]["request_id"] == request_id


@pytest.mark.asyncio
async def test_audit_records_cannot_be_updated_or_deleted(master_harness) -> None:
    async with master_harness.database.session() as session:
        record = await write_audit(
            session,
            actor_id=None,
            action="test.append-only",
            object_type="test",
            object_id=None,
            request_id="append-only-request",
            before_summary=None,
            after_summary={"value": "original"},
        )
        await session.commit()
        record_id = record.id

    async with master_harness.database.session() as session:
        record = await session.scalar(select(AuditLog).where(AuditLog.id == record_id))
        assert record is not None
        record.action = "test.mutated"
        with pytest.raises(AuditMutationError, match="cannot be updated"):
            await session.flush()
        await session.rollback()

    async with master_harness.database.session() as session:
        record = await session.scalar(select(AuditLog).where(AuditLog.id == record_id))
        assert record is not None
        await session.delete(record)
        with pytest.raises(AuditMutationError, match="cannot be deleted"):
            await session.flush()
