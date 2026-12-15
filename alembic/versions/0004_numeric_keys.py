"""Replace entity UUIDs with globally unique record numbers.

This is a data migration. Run online with application writers stopped. Temporary
tables keep the converted rows separate until every table has been read. Only
the tables belonging to revision 0003 are rebuilt, in dependency order.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

# Explicitly freeze the affected schema here. In particular, request_id is a
# tracing string, while object_id and person_id are polymorphic entity keys.
KEYS = {
    "departments": "id",
    "users": "id",
    "academic_terms": "department_id id",
    "audit_logs": "actor_id object_id id",
    "directions": "department_id id",
    "import_batches": "department_id uploader_id confirmed_by_id id",
    "leave_records": "department_id person_id id",
    "majors": "department_id id",
    "refresh_tokens": "user_id id",
    "role_assignments": "user_id department_id id",
    "rooms": "department_id id",
    "teachers": "department_id user_id id",
    "course_occupancies": "department_id person_id academic_term_id id",
    "defense_activities": "department_id academic_term_id id",
    "room_availabilities": "room_id id",
    "students": "department_id major_id advisor_id id",
    "teacher_directions": "teacher_id direction_id",
    "activity_rooms": "activity_id room_id",
    "activity_rule_sets": "activity_id id",
    "defense_slots": "activity_id id",
    "schedule_jobs": "activity_id created_by_id result_plan_id id",
    "schedule_plans": "activity_id source_plan_id created_by_id id",
    "student_directions": "student_id direction_id",
    "constraint_exceptions": (
        "activity_id teacher_id student_id person_id slot_id requester_id approver_id id"
    ),
    "defense_groups": "plan_id slot_id room_id id",
    "panel_assignments": "plan_id group_id teacher_id id",
    "student_assignments": "plan_id group_id student_id id",
    "teacher_confirmations": "panel_assignment_id id",
    "reschedule_requests": "panel_assignment_id requester_id requested_slot_id reviewer_id draft_plan_id id",
}

BATCH_SIZE = 500


def _number_table() -> sa.Table:
    return sa.Table(
        "record_numbers",
        sa.MetaData(),
        sa.Column("number", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("legacy_id", sa.String(36), nullable=True),
        sa.PrimaryKeyConstraint("number", name="pk_record_numbers"),
        sa.UniqueConstraint("legacy_id", name="uq_record_numbers_legacy_id"),
        sqlite_autoincrement=True,
    )


def _collect_keys(conn: sa.Connection, source: sa.MetaData) -> set[str]:
    identifiers: set[str] = set()
    for table_name, names in KEYS.items():
        table = source.tables[table_name]
        query = sa.select(*(table.c[name] for name in names.split()))
        for row in conn.execute(query):
            identifiers.update(str(value) for value in row if value is not None)
    return identifiers


def _new_numbers(conn: sa.Connection, source: sa.MetaData) -> dict[str, int]:
    # A UUID can be a compact CHAR(32) on SQLite or a native UUID on PostgreSQL.
    # Mapping by the canonical spelling also covers orphaned audit references.
    ids = sorted({str(UUID(raw)) for raw in _collect_keys(conn, source)})
    table = _number_table()
    table.create(conn)
    mapping = {value: index for index, value in enumerate(ids, start=1)}
    for start in range(0, len(ids), BATCH_SIZE):
        conn.execute(
            table.insert(),
            [
                {"number": mapping[value], "legacy_id": value}
                for value in ids[start : start + BATCH_SIZE]
            ],
        )
    if ids and conn.dialect.name == "postgresql":
        conn.execute(
            sa.text("SELECT setval(pg_get_serial_sequence('record_numbers', 'number'), :n, true)"),
            {"n": len(ids)},
        )
    return mapping


def _old_uuids(conn: sa.Connection, source: sa.MetaData) -> dict[str, UUID]:
    mapping = {
        str(number): UUID(legacy) if legacy else uuid4()
        for number, legacy in conn.execute(sa.select(_number_table()))
    }
    # Accommodate records created via explicit primary keys as well.
    for key in _collect_keys(conn, source):
        if key not in mapping:
            mapping[key] = uuid4()
    return mapping


def _json_refs(value: Any, mapping: Mapping[str, Any], numeric: bool, field: str = "") -> Any:
    if isinstance(value, list):
        return [_json_refs(part, mapping, numeric, field) for part in value]
    if isinstance(value, dict):
        return {
            _json_refs(key, mapping, numeric, field): _json_refs(part, mapping, numeric, key)
            for key, part in value.items()
        }
    if isinstance(value, str):
        if numeric and len(value) in (32, 36):
            try:
                return str(mapping.get(str(UUID(value)), value))
            except ValueError:
                return value
        if not numeric and (field == "id" or field.endswith(("_id", "_ids"))):
            return str(mapping.get(value, value))
    return value


def _utc(value: str | datetime) -> datetime:
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)


def _fingerprint(row: dict[str, Any], old_person: int | UUID, new_person: int | UUID) -> None:
    """Keep imported course/leave rows idempotent after changing their person key."""
    if not all(key in row for key in ("source_fingerprint", "person_type", "starts_at", "ends_at")):
        return
    start, end = _utc(row["starts_at"]), _utc(row["ends_at"])

    def digest(person: int | UUID, extra: tuple[str, ...]) -> str:
        parts = (row["person_type"], person, start, end, *extra)
        data = json.dumps(parts, ensure_ascii=False, default=str, separators=(",", ":"))
        return hashlib.sha256(data.encode()).hexdigest()

    # Leave imports include the reason, manually entered leaves do not.
    for extra in [(), (row["reason"],)] if "reason" in row else [()]:
        if row["source_fingerprint"] == digest(old_person, extra):
            row["source_fingerprint"] = digest(new_person, extra)
            return


def _convert_row(
    original: Mapping[str, Any],
    keys: list[str],
    documents: list[str],
    mapping: Mapping[str, Any],
    numeric: bool,
) -> dict[str, Any]:
    row = dict(original)
    for name in keys:
        if row[name] is not None:
            old = UUID(str(row[name])) if numeric else int(row[name])
            row[name] = mapping[str(old)]
            if name == "person_id":
                _fingerprint(row, old, row[name])
    for name in documents:
        row[name] = _json_refs(row[name], mapping, numeric)
    if "preview" in row and isinstance(row["preview"], dict):
        commands = row["preview"].get("commands", [])
        for old_command, command in zip(
            original["preview"].get("commands", []), commands, strict=True
        ):
            if "source_fingerprint" in command and command.get("person_id"):
                previous = old_command["person_id"]
                _fingerprint(
                    command,
                    UUID(str(previous)) if numeric else int(previous),
                    int(command["person_id"]) if numeric else UUID(command["person_id"]),
                )
    return row


def _migrate(*, numeric: bool) -> None:
    conn = op.get_bind()
    if conn.dialect.name == "sqlite":
        # Legacy sqlite3 transaction control does not start a transaction on DDL.
        # A no-op DML statement obtains the writer lock before the first copy.
        conn.exec_driver_sql("UPDATE alembic_version SET version_num = version_num WHERE 0")
    elif conn.dialect.name == "postgresql":
        tables = ", ".join(KEYS) if numeric else ", ".join([*KEYS, "record_numbers"])
        conn.exec_driver_sql(f"LOCK TABLE {tables} IN ACCESS EXCLUSIVE MODE")
    else:
        raise RuntimeError("Revision 0004 supports online SQLite and PostgreSQL databases")

    source = sa.MetaData()
    source.reflect(bind=conn, only=list(KEYS))
    mapping = _new_numbers(conn, source) if numeric else _old_uuids(conn, source)
    target = sa.MetaData()
    temporary = sa.MetaData()
    for table in source.sorted_tables:
        changed = table.to_metadata(target)
        keys = KEYS[table.name].split()
        for name in keys:
            changed.c[name].type = sa.Integer() if numeric else sa.Uuid()
            changed.c[name].autoincrement = False
        # SQLite reflects UUIDs as CHAR(32). The temporary tables carry the
        # destination types, without indexes, constraints or generated defaults.
        buffer = sa.Table(
            f"_numeric_{table.name}",
            temporary,
            *(sa.Column(col.name, col.type) for col in changed.c),
            prefixes=["TEMPORARY"],
        )
        buffer.create(conn)
        documents = [col.name for col in table.c if isinstance(col.type, sa.JSON)]
        rows = conn.execute(sa.select(table)).mappings()
        for batch in rows.partitions(BATCH_SIZE):
            conn.execute(
                buffer.insert(),
                [_convert_row(row, keys, documents, mapping, numeric) for row in batch],
            )

    # 0001 used use_alter for this forward reference. Some PostgreSQL installs
    # skipped it on initial CREATE TABLE. Install it now that plans can go first.
    jobs = target.tables["schedule_jobs"]
    if not jobs.c.result_plan_id.foreign_keys:
        jobs.append_constraint(
            sa.ForeignKeyConstraint(
                ["result_plan_id"],
                ["schedule_plans.id"],
                ondelete="SET NULL",
                name="fk_schedule_jobs_result_plan_id_schedule_plans",
            )
        )

    source.drop_all(conn, checkfirst=False)
    target.create_all(conn, checkfirst=False)
    for table in target.sorted_tables:
        buffer = temporary.tables[f"_numeric_{table.name}"]
        conn.execute(table.insert().from_select(table.c.keys(), sa.select(buffer)))
        buffer.drop(conn)
    if not numeric:
        _number_table().drop(conn)
    if conn.dialect.name == "sqlite":
        violation = conn.exec_driver_sql("PRAGMA foreign_key_check").first()
        if violation:
            raise RuntimeError(f"Migration would leave an invalid reference in {violation[0]}")


def upgrade() -> None:
    _migrate(numeric=True)


def downgrade() -> None:
    _migrate(numeric=False)
