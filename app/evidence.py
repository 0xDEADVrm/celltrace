"""Evidence intake, integrity checks and the hash-chained audit log."""
import csv
import hashlib
import hmac
import io
import json
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import insert, select

from .db import (DATA, Audit, Case, Device, Event, Evidence, Exclusion, Incident, Lead, Signal, Step, Tower,
                 now)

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


def _code(prefix, text):
    return prefix + hmac.new(_key(), text.encode(), hashlib.sha256).hexdigest()[:10].upper()


def phone_code(imei):
    """The first 14 digits identify a handset; the last is a check digit that some records zero out."""
    digits = imei.strip()[:14]
    return _code("PH-", digits) if len(digits) == 14 and digits.isdigit() and len(set(digits)) > 1 else ""


def mask(value):
    value = value.strip()
    if len(value) < 10:
        return "*" * len(value)
    return value[:5] + "*" * (len(value) - 7) + value[-2:]


# ---- integrity ---------------------------------------------------------
def file_hash(ev):
    path = STORE / ev.stored_as
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _rows_hash(rows):
    h = hashlib.sha256()
    for r in rows:
        h.update(repr(tuple(r)).encode())
    return h.hexdigest()


def records_hash(db, ev_id, kind):
    """Hash of the database rows imported from one evidence file."""
    if kind == "towers":
        q = select(Tower.case_id, Tower.cell_id, Tower.operator, Tower.radio, Tower.lat, Tower.lon, Tower.range_m,
                   Tower.channel).where(Tower.evidence_id == ev_id).order_by(Tower.id)
    elif kind == "devices":
        q = select(Event.case_id, Event.row_no, Event.device, Tower.cell_id, Tower.case_id, Event.ts, Event.kind).join(
            Tower, Tower.id == Event.tower_id).where(Event.evidence_id == ev_id).order_by(Event.id)
    else:
        q = select(Signal.row_no, Tower.cell_id, Tower.case_id, Signal.ts, Signal.rsrp, Signal.rsrq, Signal.sinr).join(
            Tower, Tower.id == Signal.tower_id).where(Signal.evidence_id == ev_id).order_by(Signal.id)
    return _rows_hash(db.execute(q))


def devices_hash(db, case_id):
    return _rows_hash(db.execute(select(Device.token, Device.imsi, Device.imei, Device.iccid, Device.phone, Device.sim).where(
        Device.case_id == case_id).order_by(Device.id)))


def incident_facts(i):
    return {"id": i.id, "label": i.label, "lat": i.lat, "lon": i.lon, "start": i.start, "end": i.end}


def step_hash(step):
    return canonical([step.tool, step.args, step.result])


def leads_hash(db, case_id, run):
    return canonical([[x.rank, x.device, x.score, x.parts, x.reasons, x.counter, x.sources] for x in db.scalars(
        select(Lead).where(Lead.case_id == case_id, Lead.run == run).order_by(Lead.id))])


def check_integrity(db, case_id):
    """Compare everything a ranking depends on with what the audit log recorded.

    The audit log is the reference, so changing a table and its stored hash is
    not enough. Someone who can rewrite the whole log can still defeat this,
    which is why the newest log hash should also be kept somewhere else.
    """
    db.flush()
    chain, case, problems = verify_audit(db), db.get(Case, case_id), []
    if not chain["ok"]:
        problems.append(f"The audit log was altered at entry {chain['broken_at']}")
    created, collected, incs, out, reviews, steps, leads, identifiers = None, {}, {}, {}, {}, {}, {}, None
    for a in db.scalars(select(Audit).where(Audit.case_id == case_id).order_by(Audit.id)):
        d = a.detail
        if a.action == "case.created":
            created = (d["title"], d["authorisation"], a.actor, d.get("owner"))
        elif a.action == "evidence.collected":
            collected[d["evidence"]] = d
            identifiers = d.get("identifiers", identifiers)
        elif a.action == "incident.added":
            incs[d.get("id")] = d
        elif a.action == "exclusion.requested":
            out[d["id"]] = [d["device"], d["category"], d["reason"], a.actor, "pending", None, None, None, ""]
        elif a.action in ("exclusion.approved", "exclusion.declined") and d["id"] in out:
            out[d["id"]][4:7] = ["active" if a.action.endswith("approved") else "declined", a.actor, d["note"]]
        elif a.action == "device.restored" and d.get("id") in out:
            out[d["id"]][4], out[d["id"]][7:] = "restored", [a.actor, d["reason"]]
        elif a.action in ("lead.accepted", "lead.rejected"):
            reviews[d["run"], d["device"]] = (a.action[5:], d["note"])
        elif a.action == "step.completed":
            steps[d["run"], d["step"]] = d.get("result_sha256")
            if "leads_sha256" in d:
                leads[d["run"]] = d["leads_sha256"]
    if created != (case.title, case.auth_ref, case.officer, case.owner_id):
        problems.append("The case details were changed")

    files, evidence = [], db.scalars(select(Evidence).where(Evidence.case_id == case_id).order_by(Evidence.id)).all()
    for ev in evidence:
        log = collected.get(ev.id, {})
        current = file_hash(ev)
        file_ok = current is not None and current == ev.sha256 == log.get("sha256")
        rows_ok = records_hash(db, ev.id, ev.kind) == log.get("records_sha256")
        files.append({"id": ev.id, "filename": ev.filename, "expected": log.get("sha256", ev.sha256),
                      "current": current, "file_ok": file_ok, "records_ok": rows_ok, "ok": file_ok and rows_ok})
        if not file_ok:
            problems.append(f"The stored file {ev.filename} no longer matches its original hash")
        if not rows_ok:
            problems.append(f"The imported records from {ev.filename} were changed in the database")
    ids = [e.id for e in evidence]
    if set(ids) != set(collected):
        problems.append("Evidence was added or removed outside CellTrace")
    for model, name in ((Event, "device records"), (Tower, "towers")):
        if db.scalar(select(model.id).where(model.case_id == case_id, model.evidence_id.not_in(ids)).limit(1)):
            problems.append(f"The database holds {name} that do not come from this case's evidence")
    if identifiers and devices_hash(db, case_id) != identifiers:
        problems.append("The device identifiers were changed in the database")
    now_incs = {i.id: incident_facts(i) for i in db.scalars(select(Incident).where(Incident.case_id == case_id))}
    if now_incs != incs:
        problems.append("The incidents were changed outside CellTrace")
    now_out = {x.id: [x.device, x.category, x.reason, x.created_by, x.status, x.decided_by, x.decision_note,
                      x.restored_by, x.restore_reason]
               for x in db.scalars(select(Exclusion).where(Exclusion.case_id == case_id))}
    if now_out != out:
        problems.append("The exclusions were changed outside CellTrace")
    done = {(s.run, s.seq): s for s in db.scalars(select(Step).where(Step.case_id == case_id, Step.status == "done"))}
    if set(done) != set(steps) or any(step_hash(s) != steps[k] for k, s in done.items()):
        problems.append("Saved agent results were changed outside CellTrace")
    rows = db.scalars(select(Lead).where(Lead.case_id == case_id)).all()
    if not {x.run for x in rows} <= set(leads) or any(leads_hash(db, case_id, r) != h for r, h in leads.items()) \
            or any((x.status, x.note) != reviews.get((x.run, x.device), ("pending", "")) for x in rows):
        problems.append("The leads or their review decisions were changed outside CellTrace")
    return {"ok": not problems, "problems": problems, "files": files, "audit": chain}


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
    extra = {"identifiers": devices_hash(db, case.id)} if kind == "devices" else {}
    audit(db, case.id, actor, "evidence.collected", records_sha256=records_hash(db, ev.id, kind), **extra, evidence=ev.id, filename=ev.filename, sha256=digest,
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
                                        imei=mask(imei)[:20], iccid=mask(iccid)[:24],
                                        phone=phone_code(imei), sim=_code("SIM-", imsi)))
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
