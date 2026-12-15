"""Checks shared by activity maintenance and spreadsheet updates."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.master_data.schemas import SlotRead
from defense_grouping.models.defense import (
    ActivityRoom,
    DefenseGroup,
    DefenseSlot,
    PlanStatus,
    RescheduleRequest,
    SchedulePlan,
)
from defense_grouping.models.governance import ConstraintException
from defense_grouping.scheduling.reschedule import OPEN_STATUSES


@dataclass(frozen=True)
class SlotLock:
    code: str
    message: str


async def slot_locks(session: AsyncSession, activity_id: int) -> dict[int, SlotLock]:
    """Find dependencies for all slots, including custom and historical slots."""
    locks: dict[int, SlotLock] = {}
    for key in await session.scalars(
        select(ConstraintException.slot_id)
        .where(
            ConstraintException.activity_id == activity_id, ConstraintException.slot_id.is_not(None)
        )
        .distinct()
    ):
        if key is not None:
            locks[key] = SlotLock(
                "slot_exception_in_use", "此时段有关联的例外审批记录，请新增一个时段。"
            )
    for key in await session.scalars(
        select(DefenseSlot.id)
        .join(RescheduleRequest, RescheduleRequest.requested_slot_id == DefenseSlot.id)
        .where(DefenseSlot.activity_id == activity_id, RescheduleRequest.status.in_(OPEN_STATUSES))
        .distinct()
    ):
        locks[key] = SlotLock("slot_requested", "教师申请调到此时段，请先在调时审批中处理申请。")

    uses = await session.execute(
        select(DefenseGroup.slot_id, SchedulePlan.status, SchedulePlan.published_at)
        .join(SchedulePlan, SchedulePlan.id == DefenseGroup.plan_id)
        .where(SchedulePlan.activity_id == activity_id)
        .distinct()
    )
    guidance = "请到「方案管理」选择答辩组，通过「调整时间」另存草稿。"
    for key, status, published in uses:
        if published is not None or status in (PlanStatus.PUBLISHED, PlanStatus.ARCHIVED):
            locks[key] = SlotLock(
                "published_slot_immutable", "已发布或归档的方案使用了此时段。" + guidance
            )
        elif key not in locks or locks[key].code != "published_slot_immutable":
            locks[key] = SlotLock("slot_in_use", "已有方案使用此时段。" + guidance)
    return locks


async def require_editable_slot(session: AsyncSession, slot: DefenseSlot) -> None:
    """Writers must lock the activity before inspecting its dependencies."""
    lock = (await slot_locks(session, slot.activity_id)).get(slot.id)
    if lock:
        raise APIError(status_code=409, code=lock.code, message=lock.message)


async def selected_room_ids(session: AsyncSession, activity_id: int) -> set[int]:
    return set(
        await session.scalars(
            select(ActivityRoom.room_id).where(ActivityRoom.activity_id == activity_id)
        )
    )


async def used_room_ids(session: AsyncSession, activity_id: int) -> set[int]:
    return set(
        await session.scalars(
            select(DefenseGroup.room_id)
            .join(SchedulePlan, SchedulePlan.id == DefenseGroup.plan_id)
            .where(SchedulePlan.activity_id == activity_id)
            .distinct()
        )
    )


async def standard_slots(session: AsyncSession, activity_id: int) -> list[SlotRead]:
    rows = await session.scalars(
        select(DefenseSlot)
        .where(DefenseSlot.activity_id == activity_id, DefenseSlot.is_custom.is_(False))
        .order_by(DefenseSlot.slot_date, DefenseSlot.start_time)
    )
    locks = await slot_locks(session, activity_id)
    return [
        SlotRead(
            id=row.id,
            activity_id=row.activity_id,
            date=row.slot_date,
            start_time=row.start_time,
            end_time=row.end_time,
            max_groups=row.max_groups,
            version=row.version,
            lock_reason=locks[row.id].message if row.id in locks else "",
        )
        for row in rows
    ]
