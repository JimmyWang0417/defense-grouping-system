"""Round-trip a published plan without trusting the uploaded workbook as a roster."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.auth.permissions import Principal
from defense_grouping.governance.audit import write_audit
from defense_grouping.imports_exports.export_service import export_plan_workbook
from defense_grouping.imports_exports.plan_workbook import (
    GroupEdit,
    WorkbookIssue,
    compare_workbooks,
    read_workbook,
)
from defense_grouping.models.availability import Room
from defense_grouping.models.defense import (
    ActivityRoom,
    ActivityStatus,
    DefenseActivity,
    DefenseGroup,
    PlanStatus,
    SchedulePlan,
)
from defense_grouping.models.master import Student, Teacher
from defense_grouping.scheduling.adjustments import _manual_slot
from defense_grouping.scheduling.drafts import DraftGroup, _copy_plan
from defense_grouping.scheduling.jobs import get_plan_scoped
from defense_grouping.scheduling.plan_checks import check_persisted_plan
from defense_grouping.scheduling.reschedule import lock_activity


class PlanEditResult(BaseModel):
    changes: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    draft_id: str | None = None
    version_number: int | None = None


async def _resolve_groups(
    session: AsyncSession,
    activity: DefenseActivity,
    source: SchedulePlan,
    edits: dict[str, GroupEdit],
) -> list[DraftGroup]:
    source_slots = {
        code: slot_id
        for code, slot_id in await session.execute(
            select(DefenseGroup.code, DefenseGroup.slot_id).where(DefenseGroup.plan_id == source.id)
        )
    }
    rooms: dict[str, int | None] = {}
    for room in await session.scalars(
        select(Room)
        .join(ActivityRoom, ActivityRoom.room_id == Room.id)
        .where(
            ActivityRoom.activity_id == activity.id, Room.department_id == activity.department_id
        )
    ):
        label = f"{room.campus}/{room.building}/{room.name}"
        # Names may contain slashes. Never choose arbitrarily if the labels collide.
        rooms[label] = room.id if label not in rooms else None
    students = {
        number: key
        for number, key in await session.execute(
            select(Student.student_number, Student.id).where(
                Student.department_id == activity.department_id,
                Student.student_number.in_(s for g in edits.values() for s in g.students),
            )
        )
    }
    teachers = {
        number: key
        for number, key in await session.execute(
            select(Teacher.employee_number, Teacher.id).where(
                Teacher.department_id == activity.department_id,
                Teacher.employee_number.in_({t for g in edits.values() for t in g.teachers}),
            )
        )
    }
    groups: list[DraftGroup] = []
    for code, edit in edits.items():
        room_id = rooms.get(edit.room)
        if room_id is None:
            raise WorkbookIssue(
                f"「分组总表」E{edit.row} 请按“校区/楼宇/教室”填写本活动已选的唯一教室。"
            )
        slot_id = source_slots[code]
        if edit.interval is not None:
            slot_id = (await _manual_slot(session, activity.id, edit.interval)).id
        try:
            group = DraftGroup(
                code=code,
                slot_id=slot_id,
                room_id=room_id,
                students=[students[number] for number in edit.students],
                panel=[(teachers[number], chair) for number, chair in edit.teachers.items()],
            )
        except KeyError as exc:
            raise WorkbookIssue("师生名录已变动，请重新导出当前方案后核对学号和工号。") from exc
        groups.append(group)
    return groups


async def _check_source(session: AsyncSession, source: SchedulePlan) -> DefenseActivity:
    if source.status != PlanStatus.PUBLISHED:
        raise APIError(
            status_code=409,
            code="plan_not_published",
            message="只能回传当前已发布方案，请重新选择最新发布版本并导出工作簿。",
        )
    activity = await session.get(DefenseActivity, source.activity_id, populate_existing=True)
    if activity is None or activity.status == ActivityStatus.CLOSED:
        raise APIError(status_code=409, code="activity_closed", message="活动已结束或不存在")
    return activity


async def edit_plan_workbook(
    session: AsyncSession,
    principal: Principal,
    plan_id: int,
    content: bytes,
    *,
    confirm: bool,
    request_id: str,
) -> PlanEditResult:
    """Validate a fresh copy on every request. Only confirmation can commit it."""
    source = await get_plan_scoped(session, principal, plan_id)
    await _check_source(session, source)
    result = PlanEditResult()
    try:
        # Parse the untrusted upload before taking the short-lived activity lock.
        uploaded = await asyncio.to_thread(read_workbook, content)
        await lock_activity(session, source.activity_id)
        await session.refresh(source)
        activity = await _check_source(session, source)
        canonical = await asyncio.to_thread(
            read_workbook, await export_plan_workbook(session, source)
        )
        edits = compare_workbooks(canonical, uploaded, result.changes)
        groups = await _resolve_groups(session, activity, source, edits)
        draft = await _copy_plan(session, source, principal, groups=groups)
        await session.flush()
        draft.exception_snapshot = await check_persisted_plan(session, draft, editing=True)
        draft.quality_metrics = {"manually_adjusted": True}
        if confirm:
            await write_audit(
                session,
                actor_id=principal.user_id,
                action="plan.excel_import",
                object_type="schedule_plan",
                object_id=draft.id,
                request_id=request_id,
                before_summary={"plan_id": source.id, "version": source.version_number},
                after_summary={"version": draft.version_number, "changes": result.changes},
            )
            await session.commit()
            result.draft_id = str(draft.id)
            result.version_number = draft.version_number
    except WorkbookIssue as exc:
        result.issues.append(str(exc))
    except APIError as exc:
        if exc.code != "plan_validation_failed":
            raise
        result.issues.append(exc.message)
    finally:
        # Includes new manual slots, copied assignments, plan numbers and audit writes.
        if result.draft_id is None:
            await session.rollback()
    return result
