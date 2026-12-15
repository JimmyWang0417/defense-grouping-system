from __future__ import annotations

from datetime import datetime, timedelta

import httpx

from defense_grouping.client.api_client import ApiClient
from defense_grouping.client.session import MemoryRefreshTokenStore
from defense_grouping.client.views.approvals import (
    DATES,
    ApprovalsView,
    available_exception_actions,
)
from defense_grouping.client.views.availability import BEIJING
from tests.client.test_interactive_views import FakePage, page
from tests.integration.conftest import INTEGRATION_PASSWORD


async def test_exception_request_and_decision_show_scoped_people_and_times(
    master_harness, configured_schedule
) -> None:
    api = ApiClient(
        "http://testserver",
        token_store=MemoryRefreshTokenStore(),
        transport=httpx.ASGITransport(app=master_harness.app),
    )
    root = page(FakePage())
    try:
        applicant = await api.login("academic-admin", INTEGRATION_PASSWORD)
        applicant.selected_activity_id = str(configured_schedule.activity_id)
        view = ApprovalsView(root, api, applicant)
        await view.load()
        assert not view.feedback.error
        assert [item.text for item in view.pickers["student_id"].options] == [
            "SCHED-S001 · 答辩学生1",
            "SCHED-S002 · 答辩学生2",
        ]
        view.pickers["student_id"].value = str(configured_schedule.student_ids[0])
        view.change_student()
        assert view.pickers["teacher_id"].disabled
        assert view.pickers["teacher_id"].value == str(configured_schedule.teacher_ids[-1])
        view.reason.value = "学院已核实师资情况，需对该生导师回避规则申请例外。"
        expiry = (datetime.now(BEIJING) + timedelta(days=5)).strftime(DATES)
        view.expires_at.value = "2001-02-03 14:00"
        await view.create()
        assert view.expires_at.error and not view.rows
        view.expires_at.value = expiry
        await view.create()
        assert not view.feedback.error and len(view.rows) == 1
        row = view.rows[0]
        assert row["subject_type"] == "teacher_student"
        assert "答辩学生1" in view._summary(row) and "学生导师" in view._summary(row)
        assert view.revoke_button.disabled
        view.select(row)
        assert view.approve_button.disabled and view.reject_button.disabled
        assert not view.revoke_button.disabled
        await view.act("revoke")
        assert not view.feedback.error and row["status"] == "revoked"

        view.constraint_code.value = "course_conflict"
        view.change_constraint()
        assert view.subjects.controls == [view.pickers["person_id"], view.pickers["slot_id"]]
        assert view.pickers["slot_id"].options[0].text == "2026-10-12  08:00–10:00"
        view.pickers["person_id"].value = str(configured_schedule.teacher_ids[0])
        view.pickers["slot_id"].value = str(configured_schedule.slot_ids[0])
        view.reason.value = "教师已确认课程调整，申请在指定时段参加答辩。"
        payload = view._payload()
        assert payload is not None and payload["expires_at"].endswith("+08:00")
        assert "teacher_id" not in payload and "student_id" not in payload
        await view.create()
        assert view.rows[0]["status"] == "pending"
        assert "SCHED-T001 · 排组教师一" in view._summary(view.rows[0])

        admin = await api.login("system-admin", INTEGRATION_PASSWORD)
        admin.selected_activity_id = str(configured_schedule.activity_id)
        reviewer = ApprovalsView(root, api, admin)
        await reviewer.load()
        assert len(reviewer.pickers["teacher_id"].options) == 3
        assert all(
            "外院教师" not in option.text for option in reviewer.pickers["person_id"].options
        )
        record = reviewer.rows[0]
        assert record["requester_name"] == "academic-admin"
        assert reviewer.approve_button.disabled
        reviewer.select(record)
        assert not reviewer.approve_button.disabled and reviewer.revoke_button.disabled
        texts = reviewer.table_host.controls[0].content.controls[0].controls
        assert [item.value for item in texts[:2]] == ["课程冲突", "待审批"]
        assert expiry in texts[2].value and "academic-admin" in texts[2].value
        await reviewer.act("approve")
        assert not reviewer.feedback.error and record["status"] == "approved"
        assert record["requester_name"] == "academic-admin"
        assert reviewer.selected is None
        assert available_exception_actions(
            {**record, "status": "pending", "expires_at": "2000-01-01T13:45:00Z"}, admin
        ) == ("reject",)

        reviewer.constraint_code.value = "workload_limit"
        reviewer.change_constraint()
        assert reviewer.subjects.controls == [reviewer.pickers["teacher_id"]]
        assert not reviewer.pickers["teacher_id"].disabled
        reviewer.pickers["teacher_id"].value = str(configured_schedule.teacher_ids[0])
        reviewer.reason.value = "教师已确认可以在本场答辩承担额外评审工作。"
        workload = reviewer._payload()
        assert workload and workload["subject_type"] == "teacher" and "slot_id" not in workload
        admin.selected_activity_id = None
        await reviewer.create()
        assert reviewer.feedback.error
        assert len(reviewer.rows) == 2
    finally:
        await api.close()


async def test_department_authority_updates_read_only_actions_after_refresh(
    master_harness, configured_schedule
) -> None:
    from defense_grouping.client.components.view_state import control_by_key
    from tests.integration.test_approvals import advisor_exception_payload

    api = ApiClient(
        "http://testserver",
        token_store=MemoryRefreshTokenStore(),
        transport=httpx.ASGITransport(app=master_harness.app),
    )
    try:
        created = await master_harness.client.post(
            "/api/v1/exceptions",
            headers=await master_harness.headers(),
            json=advisor_exception_payload(configured_schedule),
        )
        assert created.status_code == 201
        admin = await master_harness.headers("system-admin")
        reviewer = await api.login("approver-admin", INTEGRATION_PASSWORD)
        reviewer.selected_activity_id = str(configured_schedule.activity_id)
        view = ApprovalsView(page(FakePage()), api, reviewer)

        async def grant(allowed: bool) -> None:
            result = await master_harness.client.put(
                f"/api/v1/users/{reviewer.user_id}/roles",
                headers=admin,
                json={
                    "roles": [
                        {
                            "role": "academic_admin",
                            "department_id": str(master_harness.department_id),
                            "can_approve_exceptions": allowed,
                        }
                    ]
                },
            )
            assert result.status_code == 200

        await view.load()
        assert view.rows[0]["can_approve_exceptions"] is True
        view.select(view.rows[0])
        assert view.approve_button.visible and view.reject_button.visible
        await grant(False)
        await view.act("approve")
        assert view.feedback.error
        assert not view.approve_button.visible and not view.reject_button.visible
        await view.load()
        row = view.rows[0]
        assert row["can_approve_exceptions"] is False and row["status"] == "pending"
        view.select(row)
        assert "本院系" in control_by_key(view.root, "approvals.read_only").value
        assert available_exception_actions(row, reviewer) == ()
        assert available_exception_actions({**row, "status": "approved"}, reviewer) == ()
        assert available_exception_actions({**row, "requester_id": reviewer.user_id}, reviewer) == (
            "revoke",
        )
        await grant(True)
        await view.load()
        view.select(view.rows[0])
        assert view.approve_button.visible and view.reject_button.visible
        await view.act("approve")
        assert not view.feedback.error and view.rows[0]["status"] == "approved"
        assert available_exception_actions(view.rows[0], reviewer) == ("revoke",)
    finally:
        await api.close()
