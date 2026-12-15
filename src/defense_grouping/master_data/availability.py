"""Validate personal constraints and room windows. Transactions belong to the caller."""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.errors import APIError
from defense_grouping.auth.permissions import Principal
from defense_grouping.db.base import as_utc
from defense_grouping.master_data.schemas import (
    IntervalUpdate,
    IntervalWrite,
    LeaveCreate,
    LeaveUpdate,
    OccupancyCreate,
    OccupancyUpdate,
    RoomAvailabilityCreate,
    RoomAvailabilityRead,
    RoomAvailabilityUpdate,
)
from defense_grouping.master_data.service import (
    check_version,
    find_person_in_department,
    interval_fingerprint,
    normalized_utc,
    require_department_scope,
)
from defense_grouping.models.availability import (
    CourseOccupancy,
    LeaveRecord,
    LeaveStatus,
    Room,
    RoomAvailability,
)
from defense_grouping.models.master import AcademicTerm, Department


async def _lock_scope(
    session: AsyncSession, principal: Principal, department_id: int, requested: int | None
) -> None:
    require_department_scope(principal, department_id)
    if requested is not None and requested != department_id:
        require_department_scope(principal, requested)
        raise APIError(
            status_code=422,
            code="interval_department_mismatch",
            message="不能将已有记录转到其他院系，请为目标院系单独登记。",
        )
    # Serialize competing inserts as well as edits before checking overlapping
    # intervals. A no-op write works for SQLite and for PostgreSQL.
    await session.execute(
        update(Department)
        .where(Department.id == department_id)
        .values(updated_at=Department.updated_at)
        .execution_options(synchronize_session=False)
    )


def _conflict(label: str, field: str) -> APIError:
    return APIError(
        status_code=409,
        code="interval_overlap",
        message=f"{label}与已有记录重叠，请调整时间或编辑原记录。",
        fields={field: "请核对已登记的起止时间"},
    )


async def _flush(session: AsyncSession, label: str, field: str) -> None:
    try:
        await session.flush()
    except IntegrityError as error:
        raise _conflict(label, field) from error


async def save_person_interval(
    session: AsyncSession,
    principal: Principal,
    row: CourseOccupancy | LeaveRecord,
    payload: OccupancyCreate | OccupancyUpdate | LeaveCreate | LeaveUpdate,
) -> None:
    creating = isinstance(payload, IntervalWrite)
    department_id = (
        payload.department_id if isinstance(payload, IntervalWrite) else row.department_id
    )
    await _lock_scope(session, principal, department_id, payload.department_id)
    if isinstance(payload, IntervalUpdate):
        existing = await session.get(
            type(row), row.id, populate_existing=True, with_for_update=True
        )
        if existing is None:
            raise APIError(status_code=404, code="interval_not_found", message="记录已删除，请刷新")
        check_version(row.version, payload.version)
        if (
            payload.person_type
            and payload.person_type != row.person_type
            and payload.person_id is None
        ):
            raise APIError(
                status_code=422, code="missing_person", message="切换人员类型后请重新选择人员"
            )

    kind = payload.person_type or row.person_type
    person = await find_person_in_department(
        session,
        department_id,
        kind,
        payload.person_id if payload.person_id is not None else row.person_id,
        number_only=payload.number_only if payload.person_id is not None else False,
    )
    if not person.is_active:
        raise APIError(
            status_code=422,
            code="person_inactive",
            message="所选人员已停用",
            fields={"person_id": "请选择在用的教师或学生"},
        )
    start = normalized_utc(payload.starts_at) if payload.starts_at else as_utc(row.starts_at)
    end = normalized_utc(payload.ends_at) if payload.ends_at else as_utc(row.ends_at)
    if end <= start:
        raise APIError(
            status_code=422,
            code="invalid_interval",
            message="结束时间必须晚于开始时间",
            fields={"ends_at": "结束时间必须晚于开始时间"},
        )
    values = payload.model_dump(
        exclude_unset=True,
        exclude={"version", "department_id", "person_id", "person_type", "starts_at", "ends_at"},
    )
    if isinstance(row, CourseOccupancy):
        label = "这次课程占用"
        term_id = values.get("academic_term_id", row.academic_term_id)
        if term_id is not None:
            term = await session.get(AcademicTerm, term_id)
            if term is None or term.department_id != department_id:
                raise APIError(
                    status_code=422,
                    code="term_department_mismatch",
                    message="学期不存在或不属于所选院系",
                    fields={"academic_term_id": "请选择本院的学期"},
                )
        first = values.get("start_section", row.start_section)
        last = values.get("end_section", row.end_section)
        if first and last and last < first:
            raise APIError(
                status_code=422,
                code="invalid_sections",
                message="结束节次不能早于开始节次",
                fields={"end_section": "结束节次不能早于开始节次"},
            )
    else:
        label = "这条请假记录"
        if "reason" in values:
            values["reason"] = values["reason"].strip()
            if len(values["reason"]) < 2:
                raise APIError(
                    status_code=422,
                    code="invalid_leave_reason",
                    message="请假原因至少填写两个字",
                    fields={"reason": "请假原因至少填写两个字"},
                )

    # A class and a leave may both explain why someone is unavailable. Only
    # overlapping entries of the same kind conflict; adjacent ranges are valid.
    model = type(row)
    duplicates = select(model.id).where(
        model.department_id == department_id,
        model.person_type == kind,
        model.person_id == person.id,
        model.starts_at < end,
        model.ends_at > start,
    )
    if not creating:
        duplicates = duplicates.where(model.id != row.id)
    if isinstance(row, LeaveRecord):
        inactive = (LeaveStatus.REJECTED, LeaveStatus.REVOKED)
        if values.get("status", row.status) in inactive:
            duplicates = duplicates.where(
                LeaveRecord.starts_at == start, LeaveRecord.ends_at == end
            )
        else:
            duplicates = duplicates.where(
                LeaveRecord.status.not_in(inactive)
                | ((LeaveRecord.starts_at == start) & (LeaveRecord.ends_at == end))
            )
    if await session.scalar(duplicates.limit(1)) is not None:
        raise _conflict(label, "starts_at")

    row.department_id, row.person_type, row.person_id = department_id, kind, person.id
    row.starts_at, row.ends_at = start, end
    row.source_fingerprint = interval_fingerprint(kind, person.id, start, end)
    for name, value in values.items():
        setattr(row, name, value)
    if not creating:
        row.version += 1
    session.add(row)
    await _flush(session, label, "starts_at")


def room_window_read(item: RoomAvailability, room: Room) -> RoomAvailabilityRead:
    return RoomAvailabilityRead(
        id=item.id,
        room_id=room.id,
        department_id=room.department_id,
        campus=room.campus,
        building=room.building,
        name=room.name,
        available_date=item.available_date,
        start_time=item.start_time,
        end_time=item.end_time,
        updated_at=as_utc(item.updated_at),
    )


async def save_room_window(
    session: AsyncSession,
    principal: Principal,
    payload: RoomAvailabilityCreate | RoomAvailabilityUpdate,
    window_id: int | None = None,
) -> RoomAvailabilityRead:
    if isinstance(payload, RoomAvailabilityUpdate):
        current = await session.scalar(
            select(Room.department_id)
            .join(RoomAvailability)
            .where(RoomAvailability.id == window_id)
        )
        if current is None:
            raise APIError(status_code=404, code="window_not_found", message="教室开放时段不存在")
        await _lock_scope(session, principal, current, payload.department_id)
        item = await session.get(
            RoomAvailability, window_id, populate_existing=True, with_for_update=True
        )
        if item is None:
            raise APIError(
                status_code=404, code="window_not_found", message="教室开放时段已删除，请刷新"
            )
        if as_utc(payload.updated_at) != as_utc(item.updated_at):
            raise APIError(
                status_code=409,
                code="optimistic_lock_conflict",
                message="开放时段已被修改，请刷新后重试",
            )
    else:
        current = payload.department_id
        await _lock_scope(session, principal, current, payload.department_id)
        item = RoomAvailability()
    room = await session.get(Room, payload.room_id or item.room_id)
    if room is None:
        raise APIError(status_code=422, code="room_not_found", message="请选择有效的教室")
    require_department_scope(principal, room.department_id)
    if room.department_id != current:
        raise APIError(
            status_code=422,
            code="room_department_mismatch",
            message="该教室不属于所选院系",
            fields={"room_id": "请选择本院教室"},
        )
    day = payload.available_date or item.available_date
    start = payload.start_time or item.start_time
    end = payload.end_time or item.end_time
    if start.tzinfo or end.tzinfo or end <= start:
        raise APIError(
            status_code=422,
            code="invalid_interval",
            message="请输入当天的北京时间，结束时间须晚于开始时间",
            fields={"end_time": "结束时间须晚于开始时间"},
        )
    overlapping = select(RoomAvailability.id).where(
        RoomAvailability.room_id == room.id,
        RoomAvailability.available_date == day,
        RoomAvailability.start_time < end,
        RoomAvailability.end_time > start,
    )
    if window_id is not None:
        overlapping = overlapping.where(RoomAvailability.id != window_id)
    if await session.scalar(overlapping.limit(1)) is not None:
        raise _conflict("教室开放时段", "start_time")
    item.room_id, item.available_date, item.start_time, item.end_time = room.id, day, start, end
    session.add(item)
    await _flush(session, "教室开放时段", "start_time")
    return room_window_read(item, room)
