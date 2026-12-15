from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from defense_grouping.api.dependencies import get_db_session
from defense_grouping.auth.permissions import Principal, require_roles
from defense_grouping.governance.approval_service import (
    can_approve_exceptions,
    decide_exception,
    get_exception_scoped,
    request_exception,
    revoke_exception,
)
from defense_grouping.governance.schemas import (
    AuditPage,
    AuditRead,
    ExceptionListItem,
    ExceptionRead,
    ExceptionRequest,
)
from defense_grouping.master_data.service import require_department_scope
from defense_grouping.models.defense import DefenseActivity
from defense_grouping.models.governance import ApprovalStatus, AuditLog, ConstraintException
from defense_grouping.models.identity import Role, User

router = APIRouter(prefix="/api/v1")

ScopedAdmin = Annotated[
    Principal,
    Depends(require_roles(Role.SYSTEM_ADMIN, Role.ACADEMIC_ADMIN)),
]
SystemAdmin = Annotated[Principal, Depends(require_roles(Role.SYSTEM_ADMIN))]
Session = Annotated[AsyncSession, Depends(get_db_session)]


@router.post("/exceptions", response_model=ExceptionRead, status_code=201)
async def create_exception(
    payload: ExceptionRequest,
    request: Request,
    principal: ScopedAdmin,
    session: Session,
) -> ExceptionRead:
    return ExceptionRead.model_validate(
        await request_exception(session, principal, payload, request.state.request_id)
    )


@router.get("/exceptions", response_model=list[ExceptionListItem])
async def list_exceptions(
    activity_id: int,
    principal: ScopedAdmin,
    session: Session,
) -> list[ExceptionListItem]:
    activity = await session.get(DefenseActivity, activity_id)
    if activity is None:
        return []
    require_department_scope(principal, activity.department_id)
    rows = list(
        await session.scalars(
            select(ConstraintException)
            .where(ConstraintException.activity_id == activity_id)
            .order_by(ConstraintException.created_at.desc())
        )
    )
    if not rows:
        return []
    can_approve = await can_approve_exceptions(session, principal, activity.department_id)
    requesters = dict(
        (
            await session.execute(
                select(User.id, User.username).where(
                    User.id.in_(item.requester_id for item in rows)
                )
            )
        )
        .tuples()
        .all()
    )
    return [
        ExceptionListItem.model_validate(item).model_copy(
            update={
                "requester_name": requesters.get(item.requester_id),
                "can_approve_exceptions": can_approve,
            }
        )
        for item in rows
    ]


@router.post("/exceptions/{exception_id}/approve", response_model=ExceptionRead)
async def approve_exception(
    exception_id: int,
    request: Request,
    principal: ScopedAdmin,
    session: Session,
) -> ExceptionRead:
    exception = await get_exception_scoped(session, principal, exception_id)
    return ExceptionRead.model_validate(
        await decide_exception(
            session,
            principal,
            exception,
            ApprovalStatus.APPROVED,
            request.state.request_id,
        )
    )


@router.post("/exceptions/{exception_id}/reject", response_model=ExceptionRead)
async def reject_exception(
    exception_id: int,
    request: Request,
    principal: ScopedAdmin,
    session: Session,
) -> ExceptionRead:
    exception = await get_exception_scoped(session, principal, exception_id)
    return ExceptionRead.model_validate(
        await decide_exception(
            session,
            principal,
            exception,
            ApprovalStatus.REJECTED,
            request.state.request_id,
        )
    )


@router.post("/exceptions/{exception_id}/revoke", response_model=ExceptionRead)
async def revoke_exception_route(
    exception_id: int,
    request: Request,
    principal: ScopedAdmin,
    session: Session,
) -> ExceptionRead:
    exception = await get_exception_scoped(session, principal, exception_id)
    return ExceptionRead.model_validate(
        await revoke_exception(session, principal, exception, request.state.request_id)
    )


@router.get("/audit-logs", response_model=AuditPage)
async def audit_logs(
    _principal: SystemAdmin,
    session: Session,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    actor_id: int | None = None,
    action: str | None = None,
    object_type: str | None = None,
    object_id: int | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    request_id: str | None = None,
) -> AuditPage:
    statement = select(AuditLog)
    if actor_id:
        statement = statement.where(AuditLog.actor_id == actor_id)
    if action:
        statement = statement.where(AuditLog.action == action)
    if object_type:
        statement = statement.where(AuditLog.object_type == object_type)
    if object_id:
        statement = statement.where(AuditLog.object_id == object_id)
    if created_from:
        statement = statement.where(AuditLog.created_at >= created_from)
    if created_to:
        statement = statement.where(AuditLog.created_at <= created_to)
    if request_id:
        statement = statement.where(AuditLog.request_id == request_id)
    total = int(
        await session.scalar(select(func.count()).select_from(statement.order_by(None).subquery()))
        or 0
    )
    rows = list(
        await session.scalars(
            statement.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    actors = dict(
        (
            await session.execute(
                select(User.id, User.username).where(
                    User.id.in_(item.actor_id for item in rows if item.actor_id)
                )
            )
        )
        .tuples()
        .all()
    )
    return AuditPage(
        items=[
            AuditRead.model_validate(item).model_copy(
                update={"actor_name": actors.get(item.actor_id) if item.actor_id else None}
            )
            for item in rows
        ],
        page=page,
        page_size=page_size,
        total=total,
    )
