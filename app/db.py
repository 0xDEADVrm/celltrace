import os
import time
from pathlib import Path

from sqlalchemy import (JSON, Boolean, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, create_engine, event)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

DATA = Path(os.environ.get("CELLTRACE_DATA", Path(__file__).parent.parent / "data"))
DATA.mkdir(parents=True, exist_ok=True)
engine = create_engine(f"sqlite:///{DATA / 'celltrace.db'}",
                       connect_args={"check_same_thread": False, "timeout": 30})
Session = sessionmaker(engine, expire_on_commit=False)


@event.listens_for(engine, "connect")
def _pragmas(conn, _):
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA secure_delete=ON")  # overwrite deleted live readings


def now():
    return int(time.time())


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(60))
    role: Mapped[str] = mapped_column(String(20))  # officer | supervisor
    password: Mapped[str] = mapped_column(String(200))  # salted scrypt hash
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    failed: Mapped[int] = mapped_column(default=0)
    locked_until: Mapped[int] = mapped_column(default=0)

    @property
    def label(self):
        return f"{self.name} ({self.username})"


class Login(Base):
    """An open session. Only a hash of the cookie is stored."""
    __tablename__ = "logins"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    last_seen: Mapped[int]
    expires: Mapped[int]


class Case(Base):
    __tablename__ = "cases"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    officer: Mapped[str] = mapped_column(String(100))
    auth_ref: Mapped[str] = mapped_column(String(100))
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    owner_id: Mapped[int | None]  # the officer who may work on it
    created: Mapped[int] = mapped_column(default=now)


class Incident(Base):
    __tablename__ = "incidents"
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)
    label: Mapped[str] = mapped_column(String(200))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    start: Mapped[int]
    end: Mapped[int]


class Evidence(Base):
    __tablename__ = "evidence"
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)
    filename: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))  # towers | devices | signals
    source: Mapped[str] = mapped_column(String(200))
    synthetic: Mapped[bool] = mapped_column(Boolean)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int]
    stored_as: Mapped[str] = mapped_column(String(100))
    rows: Mapped[int] = mapped_column(default=0)
    skipped: Mapped[int] = mapped_column(default=0)
    uploaded: Mapped[int] = mapped_column(default=now)


class Tower(Base):
    __tablename__ = "towers"
    __table_args__ = (UniqueConstraint("case_id", "cell_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)
    evidence_id: Mapped[int] = mapped_column(ForeignKey("evidence.id"))
    cell_id: Mapped[str] = mapped_column(String(60))  # mcc-mnc-area-cell
    operator: Mapped[str] = mapped_column(String(60))
    radio: Mapped[str] = mapped_column(String(10))
    lat: Mapped[float]
    lon: Mapped[float]
    range_m: Mapped[int]
    channel: Mapped[int | None]


class Event(Base):
    """One device record. Raw identifiers are never stored here."""
    __tablename__ = "events"
    __table_args__ = (Index("ix_ev_tower_ts", "tower_id", "ts"), Index("ix_ev_dev", "case_id", "device"))
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"))
    evidence_id: Mapped[int] = mapped_column(ForeignKey("evidence.id"))
    row_no: Mapped[int]
    device: Mapped[str] = mapped_column(String(20))
    tower_id: Mapped[int] = mapped_column(ForeignKey("towers.id"))
    ts: Mapped[int]
    kind: Mapped[str] = mapped_column(String(20))


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (UniqueConstraint("case_id", "token"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"))
    token: Mapped[str] = mapped_column(String(20))
    imsi: Mapped[str] = mapped_column(String(20))
    imei: Mapped[str] = mapped_column(String(20))
    iccid: Mapped[str] = mapped_column(String(24))
    # Keyed codes for the handset (IMEI) and SIM (IMSI) alone, used to link records after a swap.
    phone: Mapped[str] = mapped_column(String(20), default="")
    sim: Mapped[str] = mapped_column(String(20), default="")


class Signal(Base):
    __tablename__ = "signals"
    id: Mapped[int] = mapped_column(primary_key=True)
    evidence_id: Mapped[int] = mapped_column(ForeignKey("evidence.id"))
    tower_id: Mapped[int] = mapped_column(ForeignKey("towers.id"), index=True)
    row_no: Mapped[int]
    ts: Mapped[int]
    rsrp: Mapped[float]
    rsrq: Mapped[float]
    sinr: Mapped[float]


class Step(Base):
    __tablename__ = "steps"
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)
    run: Mapped[int]
    seq: Mapped[int]
    planner: Mapped[str] = mapped_column(String(60))
    question: Mapped[str] = mapped_column(Text, default="")
    tool: Mapped[str] = mapped_column(String(40))
    args: Mapped[dict] = mapped_column(JSON, default=dict)
    rationale: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="proposed")
    result: Mapped[dict | None] = mapped_column(JSON)
    decided_by: Mapped[str | None] = mapped_column(String(100))


class Lead(Base):
    __tablename__ = "leads"
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)
    run: Mapped[int]
    rank: Mapped[int]
    device: Mapped[str] = mapped_column(String(20))
    score: Mapped[float]
    parts: Mapped[dict] = mapped_column(JSON)
    reasons: Mapped[list] = mapped_column(JSON)
    counter: Mapped[list] = mapped_column(JSON)
    sources: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    note: Mapped[str] = mapped_column(Text, default="")


class Exclusion(Base):
    """A device to rule out, such as a responder. Rows are never deleted.

    An officer requests it and a supervisor decides. Only "active" rows affect a ranking.
    """
    __tablename__ = "exclusions"
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)
    device: Mapped[str] = mapped_column(String(20))
    category: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(Text)
    created: Mapped[int] = mapped_column(default=now)
    created_by: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | active | declined | restored
    decided: Mapped[int | None]
    decided_by: Mapped[str | None] = mapped_column(String(100))
    decision_note: Mapped[str | None] = mapped_column(Text)
    restored: Mapped[int | None]
    restored_by: Mapped[str | None] = mapped_column(String(100))
    restore_reason: Mapped[str] = mapped_column(Text, default="")


class LiveSession(Base):
    __tablename__ = "live_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)
    started: Mapped[int] = mapped_column(default=now)
    started_by: Mapped[str] = mapped_column(String(100))
    ends: Mapped[int]
    ended: Mapped[int | None]
    invited: Mapped[int] = mapped_column(default=0)
    wiped: Mapped[bool] = mapped_column(Boolean, default=False)


class LivePhone(Base):
    """A phone whose owner was invited. It counts only once "consented" is set. No phone identifiers."""
    __tablename__ = "live_phones"
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("live_sessions.id"), index=True)
    number: Mapped[int]
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    code_expires: Mapped[int]
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(20), default="")
    gps: Mapped[bool] = mapped_column(Boolean, default=False)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    consented: Mapped[int | None]
    last_seen: Mapped[int | None]
    last_reading: Mapped[int | None]
    stopped: Mapped[int | None]


class LivePoint(Base):
    __tablename__ = "live_points"
    id: Mapped[int] = mapped_column(primary_key=True)
    phone_id: Mapped[int] = mapped_column(ForeignKey("live_phones.id"), index=True)
    ts: Mapped[int]
    cell_id: Mapped[str | None] = mapped_column(String(60))
    radio: Mapped[str | None] = mapped_column(String(10))
    dbm: Mapped[float | None]
    rsrp: Mapped[float | None]
    rsrq: Mapped[float | None]
    sinr: Mapped[float | None]
    lat: Mapped[float | None]
    lon: Mapped[float | None]
    accuracy: Mapped[float | None]


class Audit(Base):
    __tablename__ = "audit"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[int] = mapped_column(Integer)
    case_id: Mapped[int | None]
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(60))
    detail: Mapped[dict] = mapped_column(JSON)
    # unique: two concurrent writers cannot both extend the same link
    prev_hash: Mapped[str] = mapped_column(String(64), unique=True)
    hash: Mapped[str] = mapped_column(String(64))


Base.metadata.create_all(engine)

# Columns added after the first version, for databases that already exist.
ADDED = {"devices": {"phone": "VARCHAR(20) NOT NULL DEFAULT ''", "sim": "VARCHAR(20) NOT NULL DEFAULT ''"},
         "cases": {"owner_id": "INTEGER"},
         "exclusions": {"status": "VARCHAR(20) NOT NULL DEFAULT 'pending'", "decided": "INTEGER",
                        "decided_by": "VARCHAR(100)", "decision_note": "TEXT", "restored_by": "VARCHAR(100)"}}
with engine.begin() as _c:
    for _table, _columns in ADDED.items():
        _have = {r[1] for r in _c.exec_driver_sql(f"PRAGMA table_info({_table})")}
        for _name, _type in _columns.items():
            if _name not in _have:
                _c.exec_driver_sql(f"ALTER TABLE {_table} ADD COLUMN {_name} {_type}")
