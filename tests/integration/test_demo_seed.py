from pathlib import Path

import pytest
from sqlalchemy import select

from defense_grouping.db.base import Base
from defense_grouping.db.session import Database
from defense_grouping.models.defense import (
    DefenseGroup,
    DefenseSlot,
    PlanStatus,
    RescheduleRequest,
    SchedulePlan,
    TeacherConfirmation,
)
from defense_grouping.models.identity import User
from scripts import demo


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["1", "2"])
async def test_rehearsal_persists_the_requested_start_only_on_first_run(
    tmp_path: Path, monkeypatch, version
):
    url = f"sqlite+aiosqlite:///{tmp_path / 'demo.sqlite3'}"
    accounts = tmp_path / "演示账号.txt"
    monkeypatch.setattr(demo, "URL", url)
    monkeypatch.setattr(demo, "ACCOUNTS", accounts)
    monkeypatch.setattr(demo, "VERSION", version)
    db = Database(url)
    try:
        async with db.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        await demo.seed()
        initial = accounts.read_bytes()
        monkeypatch.setattr(demo, "VERSION", "1" if version == "2" else "2")
        await demo.seed()
        assert accounts.read_bytes() == initial
        async with db.session() as s:
            assert set(await s.scalars(select(User.username))) == set(demo.USERS)
            plans = list(
                await s.scalars(select(SchedulePlan).order_by(SchedulePlan.version_number))
            )
            assert len(plans) == int(version)
            final = plans[-1]
            assert final.status == PlanStatus.PUBLISHED
            first_slot = await s.scalar(
                select(DefenseSlot)
                .join(DefenseGroup, DefenseGroup.slot_id == DefenseSlot.id)
                .where(DefenseGroup.plan_id == final.id, DefenseGroup.code == "第 1 组")
            )
            assert first_slot.start_time.strftime("%H:%M") == (
                "10:15" if version == "2" else "08:00"
            )
            history = [
                r.value
                for r in await s.scalars(
                    select(RescheduleRequest.status).order_by(RescheduleRequest.id)
                )
            ]
            assert history == (["rejected", "applied"] if version == "2" else [])
            confirmations = [r.value for r in await s.scalars(select(TeacherConfirmation.status))]
            assert confirmations.count("confirmed") == int(version) - 1
    finally:
        await db.dispose()
