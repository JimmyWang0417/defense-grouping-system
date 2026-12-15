from sqlalchemy import Integer, select

from defense_grouping.db.base import Base
from defense_grouping.models.identity import User
from defense_grouping.models.master import Teacher


def test_all_entity_keys_and_references_are_numbers():
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if (
                column.primary_key
                or column.foreign_keys
                or column.name in ("person_id", "object_id")
            ):
                assert isinstance(column.type, Integer), (table.name, column.name)


async def test_profile_binding_is_scoped_and_preserves_leading_zeroes(
    master_harness, configured_schedule
):
    h = master_harness
    system = await h.headers("system-admin")
    academic = await h.headers()
    async with h.database.session() as session:
        teacher = await session.get(Teacher, configured_schedule.teacher_ids[0])
        teacher.employee_number = "0012"
        uid = teacher.user_id
        await session.commit()
    path = f"/api/v1/users/{uid}/teacher-profile"
    assert (
        await h.client.put(path, headers=academic, json={"employee_number": None})
    ).status_code == 403
    assert (await h.client.put(path, headers=system, json={"employee_number": None})).json()[
        "teacher_number"
    ] is None
    teacher_auth = await h.headers("teacher-user")
    assert (await h.client.get("/api/v1/teacher/schedule", headers=teacher_auth)).status_code == 404
    linked = await h.client.put(path, headers=system, json={"employee_number": "0012"})
    assert linked.status_code == 200, linked.text
    assert linked.json()["teacher_name"] == "排组教师一"
    assert linked.json()["teacher_number"] == "0012" and linked.json()["id"].isdecimal()
    assert (await h.client.get("/api/v1/teacher/schedule", headers=teacher_auth)).status_code == 200
    async with h.database.session() as session:
        other = await session.scalar(select(User.id).where(User.username == "other-admin"))
    denied = await h.client.put(
        f"/api/v1/users/{other}/teacher-profile", headers=system, json={"employee_number": "0012"}
    )
    assert denied.status_code == 422
