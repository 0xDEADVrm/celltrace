"""Evidence intake, integrity checks and the hash-chained audit log."""
import csv
import hashlib
import hmac
import io
import json
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import insert, select

from .db import DATA, Audit, Case, Device, Event, Evidence, Signal, Tower, now

STORE = DATA / "evidence"
STORE.mkdir(exist_ok=True)
IST = timezone(timedelta(hours=5, minutes=30))
GENESIS = "0" * 64
REQUIRED = {
    "towers": {"radio", "mcc", "net", "area", "cell", "lon", "lat", "range"},  # OpenCellID names
    "devices": {"imsi", "imei", "iccid", "timestamp", "cell_id", "event"},
    "signals": {"cell_id", "timestamp", "rsrp", "rsrq", "sinr"},
}


class BadEvidence(ValueError):
    pass


def ist(ts):
    return datetime.fromtimestamp(ts, IST).strftime("%d %b %Y %H:%M IST")


# ---- audit chain -------------------------------------------------------
def _digest(prev, ts, case_id, actor, action, detail):
    body = json.dumps([prev, ts, case_id, actor, action, detail], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def audit(db, case_id, actor, action, **detail):
    db.flush()
    last = db.scalar(select(Audit).order_by(Audit.id.desc()).limit(1))
    prev, ts = (last.hash if last else GENESIS), now()
    row = Audit(ts=ts, case_id=case_id, actor=actor, action=action, detail=detail, prev_hash=prev,
                hash=_digest(prev, ts, case_id, actor, action, detail))
    db.add(row)
    db.flush()
    return row


def verify_audit(db):
    prev, count = GENESIS, 0
    for a in db.scalars(select(Audit).order_by(Audit.id)):
        if a.prev_hash != prev or a.hash != _digest(prev, a.ts, a.case_id, a.actor, a.action, a.detail):
            return {"ok": False, "entries": count, "broken_at": a.id, "head": None}
        prev, count = a.hash, count + 1
    return {"ok": True, "entries": count, "broken_at": None, "head": prev}


# ---- identifiers -------------------------------------------------------
def _key():
    path = DATA / "pseudonym.key"
    if not path.exists():
        path.write_bytes(secrets.token_bytes(32))
        path.chmod(0o600)
    return path.read_bytes()


def mask(value):
    value = value.strip()
    if len(value) < 10:
        return "*" * len(value)
    return value[:5] + "*" * (len(value) - 7) + value[-2:]


# ---- integrity ---------------------------------------------------------
def file_hash(ev):
    path = STORE / ev.stored_as
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def verify_case(db, case_id):
    out = []
    for ev in db.scalars(select(Evidence).where(Evidence.case_id == case_id).order_by(Evidence.id)):
        current = file_hash(ev)
        out.append({"id": ev.id, "filename": ev.filename, "expected": ev.sha256,
                    "current": current, "ok": current == ev.sha256})
    return out


# ---- import ------------------------------------------------------------
def _ts(text):
    dt = datetime.fromisoformat(text.strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return int(dt.timestamp())


def ingest(db, case: Case, kind, filename, raw: bytes, source, synthetic, actor):
    if kind not in REQUIRED:
        raise BadEvidence("Unknown evidence type")
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
        missing = REQUIRED[kind] - set(reader.fieldnames or [])
    except (UnicodeDecodeError, csv.Error) as e:
        raise BadEvidence(f"Not a readable CSV file: {e}") from e
    if missing:
        raise BadEvidence("Missing columns: " + ", ".join(sorted(missing)))
    digest = hashlib.sha256(raw).hexdigest()
    if db.scalar(select(Evidence.id).where(Evidence.case_id == case.id, Evidence.sha256 == digest)):
        raise BadEvidence("This exact file is already in the case")

    stored = f"{case.id}-{secrets.token_hex(8)}.csv"
    ev = Evidence(case_id=case.id, filename=filename[-200:], kind=kind, source=source, synthetic=synthetic,
                  sha256=digest, size=len(raw), stored_as=stored)
    db.add(ev)
    db.flush()
    try:
        ev.rows, ev.skipped = {"towers": _towers, "devices": _devices, "signals": _signals}[kind](
            db, case.id, ev.id, reader)
    except csv.Error as e:
        raise BadEvidence(f"Not a readable CSV file: {e}") from e
    if not ev.rows:
        raise BadEvidence("No usable rows. Import towers first, and check the cell IDs and timestamps")
    (STORE / stored).write_bytes(raw)
    audit(db, case.id, actor, "evidence.collected", evidence=ev.id, filename=ev.filename, sha256=digest,
          source=source, synthetic=synthetic, rows=ev.rows, skipped=ev.skipped, authorisation=case.auth_ref)
    return ev


def _towers(db, case_id, ev_id, reader):
    seen = set(db.scalars(select(Tower.cell_id).where(Tower.case_id == case_id)))
    rows, skipped = [], 0
    for r in reader:
        try:
            cid = "-".join(str(int(r[k])) for k in ("mcc", "net", "area", "cell"))
            lat, lon, rng = float(r["lat"]), float(r["lon"]), int(float(r["range"]))
            if cid in seen or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
            rows.append(dict(case_id=case_id, evidence_id=ev_id, cell_id=cid, radio=r["radio"].upper()[:10],
                             operator=(r.get("operator") or f"{int(r['mcc'])}-{int(r['net'])}")[:60],
                             lat=lat, lon=lon, range_m=max(rng, 0),
                             channel=int(r["channel"]) if r.get("channel") else None))
            seen.add(cid)
        except (ValueError, TypeError, AttributeError):
            skipped += 1
    if rows:
        db.execute(insert(Tower), rows)
    return len(rows), skipped


def _tower_ids(db, case_id):
    return dict(db.execute(select(Tower.cell_id, Tower.id).where(Tower.case_id == case_id)).all())


def _devices(db, case_id, ev_id, reader):
    towers, key = _tower_ids(db, case_id), _key()
    known = set(db.scalars(select(Device.token).where(Device.case_id == case_id)))
    tokens, rows, devices, skipped = {}, [], [], 0
    for n, r in enumerate(reader, start=2):  # row 1 is the header
        try:
            imsi, imei, iccid = r["imsi"].strip(), r["imei"].strip(), r["iccid"].strip()
            if not imsi.isdigit():
                raise ValueError
            ident = (imsi, imei)
            row = dict(case_id=case_id, evidence_id=ev_id, row_no=n, tower_id=towers[r["cell_id"].strip()],
                       ts=_ts(r["timestamp"]), kind=r["event"].strip()[:20])
            if ident not in tokens:
                digest = hmac.new(key, "|".join(ident).encode(), hashlib.sha256).hexdigest()
                tokens[ident] = "DEV-" + digest[:10].upper()
                if tokens[ident] not in known:
                    known.add(tokens[ident])
                    devices.append(dict(case_id=case_id, token=tokens[ident], imsi=mask(imsi)[:20],
                                        imei=mask(imei)[:20], iccid=mask(iccid)[:24]))
            rows.append(row | {"device": tokens[ident]})
        except (ValueError, KeyError, TypeError, AttributeError):
            skipped += 1
    if rows:
        if devices:
            db.execute(insert(Device), devices)
        db.execute(insert(Event), rows)
    return len(rows), skipped


def _signals(db, case_id, ev_id, reader):
    towers, rows, skipped = _tower_ids(db, case_id), [], 0
    for n, r in enumerate(reader, start=2):
        try:
            rows.append(dict(evidence_id=ev_id, row_no=n, tower_id=towers[r["cell_id"].strip()],
                             ts=_ts(r["timestamp"]), rsrp=float(r["rsrp"]), rsrq=float(r["rsrq"]),
                             sinr=float(r["sinr"])))
        except (ValueError, KeyError, TypeError, AttributeError):
            skipped += 1
    if rows:
        db.execute(insert(Signal), rows)
    return len(rows), skipped
