"""Live mode: phones whose owners agreed, for a limited time.

Readings are kept apart from case evidence. They never enter a ranking, a report
or the agent. Names and readings are deleted 24 hours after a session ends.
"""
import json
import secrets
import socket

import segno
from sqlalchemy import delete, func, select, update

from .agent import Refused
from .auth import _token_hash
from .db import DATA, LivePhone, LivePoint, LiveSession, Tower, engine, now
from .evidence import audit
from .synth import dist_m

INFO = DATA / "receiver.json"  # written by app.receiver while it runs
CODE_LIFE, KEEP, MAX_PHONES, TRAIL = 600, 24 * 3600, 10, 60


def receiver():
    """Address and key pin of the running receiver, or None."""
    try:
        info = json.loads(INFO.read_text())
        socket.create_connection((info["host"], info["port"]), 0.5).close()
        return info
    except (OSError, ValueError, KeyError):
        return None


def purge(db):
    """Delete the names and readings of sessions that ended more than 24 hours ago."""
    old = db.scalars(select(LiveSession.id).where(
        LiveSession.wiped.is_(False), func.coalesce(LiveSession.ended, LiveSession.ends) < now() - KEEP)).all()
    for sid in old:
        wipe(db, db.get(LiveSession, sid))
    if old:
        db.commit()
        scrub()


def scrub():
    """Empty SQLite's side file after a delete, because it can still hold the deleted rows. Call after commit."""
    with engine.connect() as c:
        c.exec_driver_sql("PRAGMA busy_timeout=2000")
        busy = c.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)").first()[0]
        c.exec_driver_sql("PRAGMA busy_timeout=30000")
    return not busy


def wipe(db, session):
    phones = select(LivePhone.id).where(LivePhone.session_id == session.id)
    db.execute(delete(LivePoint).where(LivePoint.phone_id.in_(phones)))
    db.execute(delete(LivePhone).where(LivePhone.session_id == session.id))
    session.wiped = True


def running(session):
    return bool(session) and session.ended is None and session.ends > now()


def latest(db, case_id):
    return db.scalar(select(LiveSession).where(LiveSession.case_id == case_id, LiveSession.wiped.is_(False))
                     .order_by(LiveSession.id.desc()).limit(1))


def start(db, case, user, minutes):
    if running(latest(db, case.id)):
        raise Refused("A live session is already running")
    row = LiveSession(case_id=case.id, started_by=user.label, ends=now() + minutes * 60)
    db.add(row)
    db.flush()
    audit(db, case.id, user.label, "live.started", session=row.id, minutes=minutes, authorisation=case.auth_ref)


def invite(db, case, user):
    """A one-time code for one phone, as a command and a QR code of that command."""
    session, info = latest(db, case.id), receiver()
    if not running(session):
        raise Refused("Start a live session first")
    if not info:
        raise Refused("The phone receiver is not running. Start it with: python -m app.receiver")
    db.execute(delete(LivePhone).where(LivePhone.session_id == session.id, LivePhone.consented.is_(None),
                                       LivePhone.code_expires < now()))
    if db.scalar(select(func.count()).where(LivePhone.session_id == session.id)) >= MAX_PHONES:
        raise Refused(f"A session can have at most {MAX_PHONES} phones")
    code = secrets.token_hex(8)
    session.invited += 1
    db.add(LivePhone(session_id=session.id, number=session.invited, code_hash=_token_hash(code),
                     code_expires=now() + CODE_LIFE))
    audit(db, case.id, user.label, "live.phone_invited", session=session.id, phone=session.invited)
    command = (f"curl -ksSf --pinnedpubkey 'sha256//{info['pin']}' https://{info['host']}:{info['port']}/phone.py "
               f"-o celltrace_phone.py && python celltrace_phone.py {code}")
    return {"command": command, "minutes": CODE_LIFE // 60, "phone": session.invited,
            "qr": segno.make(command, error="l").svg_inline(scale=4)}


def stop(db, case, user):
    session = latest(db, case.id)
    if not running(session):
        raise Refused("No live session is running")
    session.ended = now()
    audit(db, case.id, user.label, "live.stopped", session=session.id)


def erase(db, case, user):
    session = latest(db, case.id)
    if not session:
        raise Refused("There is nothing to delete")
    if running(session):
        raise Refused("Stop the session first")
    wipe(db, session)
    audit(db, case.id, user.label, "live.deleted", session=session.id)


def state(db, case):
    purge(db)
    session, on = latest(db, case.id), receiver() is not None
    if not session:
        return {"receiver": on, "session": None, "phones": []}
    rows = db.scalars(select(LivePhone).where(LivePhone.session_id == session.id, LivePhone.consented.is_not(None))
                      .order_by(LivePhone.number)).all()
    points = {p.id: db.scalars(select(LivePoint).where(LivePoint.phone_id == p.id).order_by(LivePoint.id)).all()
              for p in rows}
    cells = {x.cell_id for ps in points.values() for x in ps if x.cell_id}
    towers = {t.cell_id: t for t in db.scalars(select(Tower).where(Tower.case_id == case.id, Tower.cell_id.in_(cells)))}
    phones = []
    for p in rows:
        ps = points[p.id]
        # How often the phone's own position was inside the estimated coverage of its serving tower.
        checked = [dist_m((x.lat, x.lon), (towers[x.cell_id].lat, towers[x.cell_id].lon)) <= towers[x.cell_id].range_m
                   for x in ps if x.lat is not None and x.cell_id in towers]
        last, tower = (ps[-1] if ps else None), towers.get(ps[-1].cell_id) if ps else None
        phones.append({
            "number": p.number, "name": p.name, "simulated": p.simulated, "shares_location": p.gps,
            "stopped": p.stopped is not None, "age": now() - p.last_seen, "readings": len(ps),
            "last": last and {k: getattr(last, k) for k in ("ts", "cell_id", "radio", "dbm", "rsrp", "rsrq", "sinr",
                                                            "lat", "lon", "accuracy")},
            "tower": tower and {"lat": tower.lat, "lon": tower.lon, "range_m": tower.range_m, "operator": tower.operator},
            "trail": [[x.lat, x.lon] for x in ps[-TRAIL:] if x.lat is not None],
            "inside": sum(checked), "checked": len(checked)})
    return {"receiver": on, "phones": phones, "session": {
        "id": session.id, "running": running(session), "started_by": session.started_by,
        "left": max(0, session.ends - now()), "deletes": (session.ended or session.ends) + KEEP}}


# ---- called by the receiver ----
def join(db, code, name, gps, simulated):
    """Use a one-time code. Returns (token, phone, session), or None if the code is not valid."""
    ts, token = now(), secrets.token_urlsafe(32)
    # One statement, so the same code cannot be used twice at the same moment.
    pid = db.scalar(update(LivePhone).where(
        LivePhone.code_hash == _token_hash(code), LivePhone.consented.is_(None), LivePhone.code_expires > ts,
        LivePhone.session_id.in_(select(LiveSession.id).where(LiveSession.ended.is_(None), LiveSession.ends > ts)))
        .values(consented=ts, last_seen=ts, token_hash=_token_hash(token), name=name, gps=gps, simulated=simulated)
        .returning(LivePhone.id))
    if pid is None:
        return None
    phone = db.get(LivePhone, pid)
    session = db.get(LiveSession, phone.session_id)
    # The audit log is permanent, so it gets the phone's number and not the person's name.
    audit(db, session.case_id, f"Phone {phone.number}", "live.phone_joined", session=session.id, phone=phone.number,
          consent=True, shares_location=gps, simulated=simulated)
    return token, phone, session


def by_token(db, token):
    row = db.execute(select(LivePhone, LiveSession).join(LiveSession, LiveSession.id == LivePhone.session_id).where(
        LivePhone.token_hash == _token_hash(token))).first()
    return row or (None, None)


def leave(db, phone, session, remove):
    phone.stopped = phone.stopped or now()
    if remove:
        db.execute(delete(LivePoint).where(LivePoint.phone_id == phone.id))
        phone.name = "Deleted"
    audit(db, session.case_id, f"Phone {phone.number}", "live.phone_left", session=session.id, phone=phone.number,
          readings_deleted=remove)


def sample_route(db, case_id, count=8):
    """Neighbouring towers of one operator, so a simulated phone moves in a believable way."""
    towers = db.scalars(select(Tower).where(Tower.case_id == case_id).order_by(Tower.id)).all()
    if not towers:
        return []
    left, route = [t for t in towers if t.operator == towers[0].operator], []
    here = left[0]
    while left and len(route) < count:
        here = min(left, key=lambda t: dist_m((t.lat, t.lon), (here.lat, here.lon)))
        left.remove(here)
        route.append({"cell_id": here.cell_id, "radio": here.radio, "lat": here.lat, "lon": here.lon})
    return route
