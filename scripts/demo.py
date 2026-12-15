"""Start an isolated on-device rehearsal. It never reads or resets the working database."""

from __future__ import annotations

import asyncio
import os
import secrets
import subprocess
import sys
import time as clock
import urllib.request
from datetime import date, time
from pathlib import Path

import flet as ft
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from defense_grouping.auth.permissions import Principal
from defense_grouping.auth.security import hash_password
from defense_grouping.client.campus import reference
from defense_grouping.client.main import main as client_main
from defense_grouping.db.session import Database
from defense_grouping.models.availability import Room
from defense_grouping.models.defense import (
    ActivityRoom,
    ActivityRuleSet,
    DefenseActivity,
    DefenseGroup,
    DefenseSlot,
    PanelAssignment,
    PlanStatus,
    SchedulePlan,
    StudentAssignment,
)
from defense_grouping.models.identity import Role, RoleAssignment, User
from defense_grouping.models.master import Department, Direction, Major, Student, Teacher
from defense_grouping.scheduling.reschedule import (
    create_reschedule_request,
    review_reschedule_request,
)
from defense_grouping.scheduling.schemas import (
    GroupAdjustment,
    ManualTime,
    RescheduleCreate,
    RescheduleReview,
)
from defense_grouping.scheduling.service import (
    adjust_group,
    confirm_teacher_assignment,
    publish_plan,
    start_reschedule,
    teacher_schedule,
    validate_plan,
)

ROOT = Path(__file__).resolve().parents[1]
INSTANCE = os.environ.get("DEFENSE_DEMO_INSTANCE", "demo")
if not INSTANCE.isascii() or not INSTANCE.replace("-", "").isalnum():
    raise ValueError("演示实例名只允许英文字母、数字和连字符")
VERSION = os.environ.get("DEFENSE_DEMO_VERSION", "2" if INSTANCE == "demo" else "1")
if VERSION not in {"1", "2"}:
    raise ValueError("新建演示实例只支持从第 1 版或第 2 版开始")
RUN = ROOT / ".runtime" / INSTANCE
DB = RUN / "demo.sqlite3"
ACCOUNTS = RUN / "演示账号.txt"
URL = f"sqlite+aiosqlite:///{DB}"
API_PORT = int(os.environ.get("DEFENSE_API_PORT", "18765"))
WEB_PORT = int(os.environ.get("DEFENSE_WEB_PORT", "18501"))
API = f"http://127.0.0.1:{API_PORT}"
WEB = f"http://127.0.0.1:{WEB_PORT}"
USERS = {
    "ssad-academic": Role.ACADEMIC_ADMIN,
    "ssad-teacher": Role.TEACHER,
    "ssad-approver": Role.ACADEMIC_ADMIN,
    "ssad-admin": Role.SYSTEM_ADMIN,
}


async def prepare_showcase(
    session: AsyncSession, academic: Principal, teacher: Principal, slots: list[DefenseSlot]
) -> None:
    """Use the same reviews, validation and confirmations as the browser rehearsal."""
    (assignment,) = await teacher_schedule(session, teacher)
    declined = await create_reschedule_request(
        session,
        teacher,
        assignment.panel_assignment_id,
        RescheduleCreate(requested_slot_id=slots[2].id, reason="上午第一节有课，想换到下午两点。"),
        "demo-request-afternoon",
    )
    await review_reschedule_request(
        session,
        academic,
        declined.id,
        RescheduleReview(decision="rejected", note="科学馆102已安排第2组，建议改选上午十点。"),
        "demo-decline-afternoon",
    )
    accepted = await create_reschedule_request(
        session,
        teacher,
        assignment.panel_assignment_id,
        RescheduleCreate(
            requested_slot_id=slots[1].id, reason="上午第一节有课，改选十点后的场次。"
        ),
        "demo-request-morning",
    )
    await review_reschedule_request(
        session,
        academic,
        accepted.id,
        RescheduleReview(decision="approved", note="同意调整，预留十五分钟转场时间。"),
        "demo-approve-morning",
    )
    change = await start_reschedule(session, academic, accepted.id, "demo-start-draft")
    if change.draft_plan_id is None or change.draft_group_id is None:
        raise RuntimeError("调时申请没有生成完整的演示草稿")
    draft = await session.get_one(SchedulePlan, change.draft_plan_id)
    adjusted = await adjust_group(
        session,
        draft,
        change.draft_group_id,
        GroupAdjustment(
            version=draft.version,
            note="为第一场课程下课后预留转场时间。",
            custom_time=ManualTime(
                date=slots[1].slot_date, start_time=time(10, 15), end_time=time(12, 15)
            ),
        ),
        academic,
        "demo-adjust-time",
    )
    await validate_plan(session, adjusted)
    await publish_plan(session, adjusted, academic, "demo-second-publish")
    (final,) = await teacher_schedule(session, teacher)
    await confirm_teacher_assignment(session, teacher, final.panel_assignment_id)


async def seed() -> None:
    db = Database(URL)
    try:
        async with db.session() as session:
            if await session.scalar(select(User.id).limit(1)) is not None:
                return
            dept = Department(code="101", name="软件学院")
            session.add(dept)
            await session.flush()
            major = Major(department_id=dept.id, code="080902", name="软件工程")
            activity = DefenseActivity(
                department_id=dept.id,
                name="软件学院 · 2026 秋季本科答辩",
                academic_year="2026-2027",
                semester="秋",
            )
            session.add_all(
                [major, activity, Direction(department_id=dept.id, code="01", name="软件架构")]
            )
            users = {}
            credentials = []
            for username, role in USERS.items():
                password = secrets.token_urlsafe(12)
                credentials.append(f"{username}  {password}")
                user = User(
                    username=username,
                    password_hash=hash_password(password),
                    is_active=True,
                    must_change_password=False,
                )
                session.add(user)
                await session.flush()
                users[username] = user
                session.add(
                    RoleAssignment(
                        user_id=user.id,
                        role=role,
                        department_id=None if role == Role.SYSTEM_ADMIN else dept.id,
                        can_approve_exceptions=username == "ssad-approver",
                    )
                )
            teachers = [
                Teacher(
                    name=name,
                    employee_number=str(i + 1001),
                    department_id=dept.id,
                    user_id=users["ssad-teacher"].id if i == 0 else None,
                    title="教授" if i % 2 == 0 else "副教授",
                    title_rank=5 if i % 2 == 0 else 4,
                    workload_limit=3,
                )
                for i, name in enumerate(
                    ["白老师", "赵老师", "陈老师", "苏老师", "李老师", "吴老师"]
                )
            ]
            slots = [
                DefenseSlot(
                    activity_id=activity.id,
                    slot_date=date(2026, 12, 21),
                    start_time=time(h),
                    end_time=time(h + 2),
                    max_groups=2,
                )
                for h in (8, 10, 14, 16)
            ]
            rooms = [
                Room(
                    department_id=dept.id,
                    campus="兴庆校区",
                    building="科学馆",
                    name=str(101 + i),
                    capacity=20,
                )
                for i in range(3)
            ]
            # Reserve the rehearsal rooms separately from the venue reference.
            # Adding a catalogue entry must not make an unbooked room schedulable.
            sample_rooms = [
                Room(
                    department_id=dept.id,
                    campus=r.campus,
                    building=r.building,
                    name=r.name,
                    capacity=r.capacity,
                )
                for r in reference().rooms("兴庆校区", "主楼A")
                if r.designation in {"主楼A-102", "主楼A-103", "主楼A-202"}
            ]
            session.add_all(sample_rooms)
            admin = users["ssad-academic"]
            plan = SchedulePlan(
                activity_id=activity.id,
                version_number=1,
                created_by_id=admin.id,
                status=PlanStatus.DRAFT,
                solver_parameters={"seed": 20260918},
            )
            session.add_all(
                [
                    plan,
                    *teachers,
                    *rooms,
                    *slots,
                    ActivityRuleSet(
                        activity_id=activity.id,
                        rule_version=1,
                        students_per_group=4,
                        teachers_per_group=2,
                        chair_min_title_rank=4,
                        teacher_workload_limit=3,
                        soft_weights={
                            "balance_students": 100,
                            "balance_teacher_load": 50,
                            "direction_match": 30,
                            "compact_schedule": 20,
                            "exception_use": 500,
                        },
                    ),
                ]
            )
            await session.flush()
            session.add_all([ActivityRoom(activity_id=activity.id, room_id=r.id) for r in rooms])
            students = [
                Student(
                    name=name,
                    student_number=str(20230001 + i),
                    department_id=dept.id,
                    major_id=major.id,
                    grade="2023",
                    advisor_id=teachers[4 + i % 2].id,
                )
                for i, name in enumerate(
                    ["林知远", "陈嘉宁", "许一帆", "周雨晴", "杨思源", "梁子涵", "孙明轩", "王新月"]
                )
            ]
            session.add_all(students)
            for i in range(2):
                group = DefenseGroup(
                    code=f"第 {i + 1} 组",
                    plan_id=plan.id,
                    slot_id=slots[2 * i].id,
                    room_id=rooms[1].id,
                )
                session.add(group)
                await session.flush()
                session.add_all(
                    [
                        StudentAssignment(group_id=group.id, plan_id=plan.id, student_id=s.id)
                        for s in students[i * 4 : i * 4 + 4]
                    ]
                )
                session.add_all(
                    [
                        PanelAssignment(
                            group_id=group.id, plan_id=plan.id, teacher_id=t.id, is_chair=j == 0
                        )
                        for j, t in enumerate(teachers[i * 2 : i * 2 + 2])
                    ]
                )
            await session.flush()
            principal = Principal(admin.id, frozenset({Role.ACADEMIC_ADMIN}), frozenset({dept.id}))
            with ACCOUNTS.open("x", encoding="utf-8") as file:
                ACCOUNTS.chmod(0o600)
                file.write(
                    f"教务 {WEB}  教师 {WEB.replace('127.0.0.1', 'localhost')}\n账号和密码仅用于本机虚构数据演示。依次为教务、教师、审批教务、系统管理员。\n"
                    + "\n".join(credentials)
                    + "\n"
                )
            await validate_plan(session, plan)
            await publish_plan(session, plan, principal, "demo-initial-publish")
            if VERSION == "2":
                teacher_principal = Principal(
                    users["ssad-teacher"].id, frozenset({Role.TEACHER}), frozenset({dept.id})
                )
                await prepare_showcase(session, principal, teacher_principal, slots)
    finally:
        await db.dispose()


def main() -> None:
    os.chdir(ROOT)
    RUN.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.environ.update(
        DEFENSE_DEMO="1",
        DEFENSE_DATABASE_URL=URL,
        DEFENSE_JWT_SECRET=secrets.token_urlsafe(48),
        DEFENSE_API_URL=API,
        DEFENSE_STORAGE_DIR=str(RUN / "storage"),
        FLET_FORCE_WEB_SERVER="true",
    )
    command.upgrade(Config("alembic.ini"), "head")
    asyncio.run(seed())
    backend = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "defense_grouping.api.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(API_PORT),
            "--log-level",
            "warning",
        ]
    )
    try:
        for _ in range(100):
            if backend.poll() is not None:
                raise RuntimeError(f"接口未启动，请检查 {API_PORT} 端口。")
            try:
                with urllib.request.urlopen(f"{API}/api/v1/health", timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                clock.sleep(0.2)
        else:
            raise RuntimeError("接口未能按时启动。")
        print(f"演示地址 {WEB}，本机账号见 {ACCOUNTS}", flush=True)
        ft.run(
            client_main,
            view=None,
            host="127.0.0.1",
            port=WEB_PORT,
            no_cdn=True,
            assets_dir=str(ROOT / "src/assets"),
        )
    finally:
        backend.terminate()
        backend.wait(timeout=8)


if __name__ == "__main__":
    main()
