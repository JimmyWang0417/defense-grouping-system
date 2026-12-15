from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import func, select

from defense_grouping.models.defense import DefenseSlot, SchedulePlan
from defense_grouping.models.governance import AuditLog
from defense_grouping.scheduling.service import build_scheduling_input
from tests.integration.schedule_support import create_ready_plan
from tests.integration.test_reschedule_requests import published_assignment


def custom(start="08:15", end="10:15"):
    return {"date": "2026-10-12", "start_time": start, "end_time": end}


@pytest.mark.asyncio
async def test_manual_minutes_create_isolated_draft_then_publish(
    master_harness, configured_schedule
):
    h = master_harness
    admin, teacher, plan, original, path, _ = await published_assignment(h, configured_schedule)
    url = f"/api/v1/plans/{plan['id']}/groups/{plan['groups'][0]['id']}"
    payload = {"version": plan["version"], "create_draft": True, "custom_time": custom()}
    assert (await h.client.patch(url, headers=teacher, json=payload)).status_code == 403
    other = await h.headers("other-admin")
    assert (await h.client.patch(url, headers=other, json=payload)).status_code in (403, 404)
    edited = await h.client.patch(url, headers=admin, json=payload)
    assert edited.status_code == 200, edited.text
    draft = edited.json()
    assert draft["source_plan_id"] == plan["id"] and draft["status"] == "draft"
    assert draft["groups"][0]["slot_label"] == "2026-10-12 08:15–10:15"
    assert len((await h.client.get(f"{path}/reschedule-options", headers=teacher)).json()) == 1
    async with h.database.session() as db:
        data = await build_scheduling_input(db, configured_schedule.activity_id, seed=10)
        assert len(data.slots) == 2
        audit = await db.scalar(select(AuditLog).where(AuditLog.action == "plan.adjust_group"))
        assert audit and audit.before_summary["time"] != audit.after_summary["time"]
    assert (await h.client.get("/api/v1/teacher/schedule", headers=teacher)).json()[0] == original
    draft_url = f"/api/v1/plans/{draft['id']}"
    assert (await h.client.post(f"{draft_url}/publish", headers=admin)).status_code == 409
    assert (await h.client.post(f"{draft_url}/validate", headers=admin)).status_code == 200
    assert (await h.client.post(f"{draft_url}/publish", headers=admin)).status_code == 200
    current = (await h.client.get("/api/v1/teacher/schedule", headers=teacher)).json()[0]
    assert current["start_time"] == "08:15:00" and current["end_time"] == "10:15:00"
    old = (await h.client.get(f"/api/v1/plans/{plan['id']}", headers=admin)).json()
    assert old["groups"][0]["slot_label"] == plan["groups"][0]["slot_label"]
    book = load_workbook(
        BytesIO((await h.client.get(f"{draft_url}/export", headers=admin)).content)
    )
    assert book["分组总表"]["C2"].value == "08:15"
    assert book["教师安排"]["F2"].value == "08:15-10:15"
    assert book["学生安排"]["E2"].value == "08:15-10:15"
    assert book["教室时段"]["C2"].value == "10:15"
    versions = (
        await h.client.get(
            f"/api/v1/activities/{configured_schedule.activity_id}/plans?summary=true",
            headers=admin,
        )
    ).json()
    assert [v["status"] for v in versions] == ["published", "archived"]
    assert all("groups" not in item for item in versions)


@pytest.mark.asyncio
async def test_invalid_adjustment_leaves_no_draft_or_slot(master_harness, configured_schedule):
    h = master_harness
    admin, _teacher, plan, _original, _path, target = await published_assignment(
        h, configured_schedule
    )
    url = f"/api/v1/plans/{plan['id']}/groups/{plan['groups'][0]['id']}"
    base = {"version": plan["version"], "create_draft": True}
    for body in [
        {"custom_time": custom("09:10", "08:00")},
        {"custom_time": custom("09:00:30", "10:00")},
        {"custom_time": custom(), "slot_id": target},
        {"custom_time": custom(), "teacher_ids": [], "chair_id": plan["groups"][0]["chair_id"]},
    ]:
        result = await h.client.patch(url, headers=admin, json={**base, **body})
        assert result.status_code in (409, 422), result.text
    async with h.database.session() as db:
        assert await db.scalar(select(func.count()).select_from(SchedulePlan)) == 1
        assert await db.scalar(select(func.count()).select_from(DefenseSlot)) == 2


@pytest.mark.asyncio
async def test_edit_ready_requires_recheck_and_rejects_old_version(
    master_harness, configured_schedule
):
    h = master_harness
    admin, plan = await create_ready_plan(h, configured_schedule)
    url = f"/api/v1/plans/{plan['id']}/groups/{plan['groups'][0]['id']}"
    body = {"version": plan["version"], "custom_time": custom()}
    first = await h.client.patch(url, headers=admin, json=body)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "draft" and first.json()["validated_at"] is None
    assert (await h.client.patch(url, headers=admin, json=body)).json()["error"][
        "code"
    ] == "optimistic_lock_conflict"


@pytest.mark.asyncio
async def test_competing_draft_cannot_overwrite_new_publication(
    master_harness, configured_schedule
):
    h = master_harness
    admin, _teacher, plan, *_ = await published_assignment(h, configured_schedule)
    url = f"/api/v1/plans/{plan['id']}/groups/{plan['groups'][0]['id']}"
    drafts = []
    for start in ("08:05", "08:10"):
        response = await h.client.patch(
            url,
            headers=admin,
            json={
                "version": plan["version"],
                "create_draft": True,
                "custom_time": custom(start),
            },
        )
        assert response.status_code == 200, response.text
        path = f"/api/v1/plans/{response.json()['id']}"
        drafts.append(path)
        assert (await h.client.post(path + "/validate", headers=admin)).status_code == 200
    assert (await h.client.post(drafts[0] + "/publish", headers=admin)).status_code == 200
    rejected = await h.client.post(drafts[1] + "/publish", headers=admin)
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "plan_source_changed"
    assert (await h.client.get(drafts[0], headers=admin)).json()["status"] == "published"


@pytest.mark.asyncio
async def test_exchange_moves_both_students_atomically_and_checks_membership(
    master_harness, configured_schedule
):
    from defense_grouping.models.defense import ActivityRuleSet

    h = master_harness
    async with h.database.session() as db:
        rules = await db.scalar(
            select(ActivityRuleSet).where(
                ActivityRuleSet.activity_id == configured_schedule.activity_id
            )
        )
        rules.students_per_group = 1
        await db.commit()
    admin, baseline = await create_ready_plan(h, configured_schedule)
    one, two = baseline["groups"]
    out, incoming = one["student_ids"][0], two["student_ids"][0]
    url = f"/api/v1/plans/{baseline['id']}/groups/{one['id']}"
    for invalid in ((out, out), (incoming, out), (out, "999999")):
        response = await h.client.patch(
            url,
            headers=admin,
            json={
                "version": baseline["version"],
                "exchange": {"outgoing": invalid[0], "incoming": invalid[1]},
            },
        )
        assert response.status_code == 422
    response = await h.client.patch(
        url,
        headers=admin,
        json={"version": baseline["version"], "exchange": {"outgoing": out, "incoming": incoming}},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "draft"
    assert [g["student_ids"] for g in result["groups"]] == [[incoming], [out]]
    assert [g["version"] for g in result["groups"]] == [one["version"] + 1, two["version"] + 1]
    assert (
        await h.client.post(f"/api/v1/plans/{baseline['id']}/validate", headers=admin)
    ).status_code == 200
