from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, ExecutionContext, Integer, MetaData, String, Table
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utc_now() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    """Normalize SQLite's naive UTC values and PostgreSQL's aware values."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


# A single database-owned series prevents collisions in polymorphic person_id
# and audit references. An old UUID only occurs in rows imported by revision 0004.
record_numbers = Table(
    "record_numbers",
    Base.metadata,
    Column("number", Integer, primary_key=True, autoincrement=True),
    Column("legacy_id", String(36), unique=True, nullable=True),
    sqlite_autoincrement=True,
)


def next_record_number(context: ExecutionContext) -> int:
    result = context.connection.execute(record_numbers.insert().values(legacy_id=None))
    key = result.inserted_primary_key
    if key is None:
        raise RuntimeError("无法分配记录编号")
    return int(key[0])


class NumberedRecord:
    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=False, default=next_record_number
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )


class VersionMixin:
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
