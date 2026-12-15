"""Exercise the real historical schema, without relying on current ORM models."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command

START = datetime(2026, 12, 14, 1, 15, tzinfo=UTC)
END = START + timedelta(hours=1)


def legacy(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"test/ssad/0003/{name}")


def fingerprint(person_id: int | UUID) -> str:
    encoded = json.dumps(("teacher", person_id, START, END), default=str, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def historical_value(column: sa.Column[Any], *, postgres: bool) -> Any:
    if isinstance(column.type, sa.Uuid | sa.CHAR):
        foreign = next(iter(column.foreign_keys), None)
        if column.name == "id":
            source = column.table.name
        elif foreign is not None:
            source = foreign.column.table.name
        else:
            source = {
                "object_id": "deleted-record",
                "person_id": "teachers",
                "result_plan_id": "schedule_plans",
            }[column.name]
        return legacy(source) if postgres else legacy(source).hex
    if isinstance(column.type, sa.DateTime):
        return END if column.name == "ends_at" else START
    if isinstance(column.type, sa.Date):
        return date(2026, 12, 14)
    if isinstance(column.type, sa.Time):
        return time(10) if column.name == "end_time" else time(9)
    if isinstance(column.type, sa.JSON):
        return {}
    if isinstance(column.type, sa.Boolean):
        return True
    if isinstance(column.type, sa.String):
        return "test"
    return 1


def seed_old_schema(conn: sa.Connection) -> None:
    schema = sa.MetaData()
    schema.reflect(bind=conn)
    postgres = conn.dialect.name == "postgresql"
    person = legacy("teachers")
    course = {
        "department_id": str(legacy("departments")),
        "person_id": str(person),
        "person_type": "teacher",
        "starts_at": START.isoformat(),
        "ends_at": END.isoformat(),
        "source_fingerprint": fingerprint(person),
    }
    overrides: dict[str, dict[str, Any]] = {
        "teachers": {"name": "张老师", "employee_number": "0012"},
        "students": {"name": "王同学", "student_number": "20230001"},
        "schedule_jobs": {"input_summary": {"teacher_ids": [str(person)]}},
        "schedule_plans": {
            "status": "published",
            "exception_snapshot": [
                {"teacher_id": str(person), "student_id": legacy("students").hex}
            ],
            "source_plan_id": None,
        },
        "audit_logs": {
            "request_id": str(person),
            "after_summary": {"changes": [{"draft_plan_id": str(legacy("schedule_plans"))}]},
        },
        "course_occupancies": {
            "person_type": "teacher",
            "source_fingerprint": fingerprint(person),
        },
        "import_batches": {
            "template_kind": "course",
            "status": "ready",
            "confirmed_by_id": None,
            "preview": {"commands": [course], "issues": [], "progress": 100},
        },
    }
    for table in schema.sorted_tables:
        if table.name == "alembic_version":
            continue
        row = {col.name: historical_value(col, postgres=postgres) for col in table.c}
        row.update(overrides.get(table.name, {}))
        conn.execute(table.insert(), row)
        if table.name == "schedule_plans":
            row.update(
                source_plan_id=row["id"],
                id=legacy("copy") if postgres else legacy("copy").hex,
                version_number=2,
                status="draft",
            )
            conn.execute(table.insert(), row)


def verify_numeric_schema(conn: sa.Connection) -> None:
    schema = sa.MetaData()
    schema.reflect(bind=conn)
    tables = schema.tables
    numbers = tables["record_numbers"]
    mapping = {old: number for number, old in conn.execute(sa.select(numbers))}
    assert sorted(mapping.values()) == list(range(1, len(mapping) + 1))

    def number(name: str) -> int:
        return mapping[str(legacy(name))]

    for table in schema.sorted_tables:
        if table.name in {"alembic_version", "record_numbers"}:
            continue
        rows = conn.execute(sa.select(table)).mappings().all()
        assert len(rows) == (2 if table.name == "schedule_plans" else 1)
        for column in table.c:
            if column.name == "id" or (column.name.endswith("_id") and column.name != "request_id"):
                assert isinstance(column.type, sa.Integer), f"{table.name}.{column.name}"
                assert all(
                    row[column.name] is None or isinstance(row[column.name], int) for row in rows
                )
    teacher = conn.execute(sa.select(tables["teachers"])).mappings().one()
    student = conn.execute(sa.select(tables["students"])).mappings().one()
    assert teacher["id"] == student["advisor_id"] == number("teachers")
    assert teacher["employee_number"] == "0012" and student["student_number"] == "20230001"
    assert student["id"] != teacher["id"]
    assert student["major_id"] == number("majors")
    plan = tables["schedule_plans"]
    copy = conn.execute(sa.select(plan).where(plan.c.version_number == 2)).mappings().one()
    assert copy["id"] == number("copy") and copy["source_plan_id"] == number("schedule_plans")
    assert copy["exception_snapshot"] == [
        {"teacher_id": str(teacher["id"]), "student_id": str(student["id"])}
    ]
    assert conn.scalar(sa.select(tables["schedule_jobs"].c.input_summary)) == {
        "teacher_ids": [str(teacher["id"])]
    }
    audit = conn.execute(sa.select(tables["audit_logs"])).mappings().one()
    assert audit["request_id"] == str(legacy("teachers"))
    assert audit["object_id"] == number("deleted-record")
    assert audit["after_summary"]["changes"][0]["draft_plan_id"] == str(number("schedule_plans"))
    imports = conn.execute(sa.select(tables["import_batches"])).mappings().one()
    assert imports["confirmed_by_id"] is None
    course = imports["preview"]["commands"][0]
    assert course["person_id"] == str(teacher["id"])
    assert course["source_fingerprint"] == fingerprint(teacher["id"])
    assert (
        conn.scalar(sa.select(tables["course_occupancies"].c.source_fingerprint))
        == course["source_fingerprint"]
    )
    assert conn.scalar(sa.select(tables["reschedule_requests"].c.panel_assignment_id)) == number(
        "panel_assignments"
    )
    next_number = conn.scalar(numbers.insert().values(legacy_id=None).returning(numbers.c.number))
    assert next_number == len(mapping) + 1


def config_for(path: Path) -> Config:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{path}")
    return config


def test_numeric_upgrade_keeps_rows_relations_json_and_next_number(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("DEFENSE_DATABASE_URL", raising=False)
    path = tmp_path / "old.sqlite"
    config = config_for(path)
    command.upgrade(config, "0003")
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        seed_old_schema(conn)
        assert not conn.exec_driver_sql("PRAGMA foreign_key_check").all()
    command.upgrade(config, "0004")
    command.check(config)
    with engine.begin() as conn:
        verify_numeric_schema(conn)
        assert not conn.exec_driver_sql("PRAGMA foreign_key_check").all()
    command.downgrade(config, "0003")
    with engine.connect() as conn:
        assert conn.scalar(sa.text("SELECT id FROM teachers")) == legacy("teachers").hex
        assert conn.scalar(sa.text("SELECT advisor_id FROM students")) == legacy("teachers").hex
        assert "record_numbers" not in sa.inspect(conn).get_table_names()
        assert not conn.exec_driver_sql("PRAGMA foreign_key_check").all()
    engine.dispose()


def test_invalid_reference_rolls_back_entire_numeric_migration(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("DEFENSE_DATABASE_URL", raising=False)
    path = tmp_path / "dangling.sqlite"
    config = config_for(path)
    command.upgrade(config, "0003")
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        seed_old_schema(conn)
        conn.execute(sa.text("UPDATE students SET major_id=:id"), {"id": legacy("missing").hex})
    with pytest.raises(RuntimeError, match="invalid reference"):
        command.upgrade(config, "0004")
    with engine.connect() as conn:
        assert conn.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0003"
        assert conn.scalar(sa.text("SELECT id FROM teachers")) == legacy("teachers").hex
        assert "record_numbers" not in sa.inspect(conn).get_table_names()
    engine.dispose()
