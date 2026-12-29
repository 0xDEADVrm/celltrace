"""Receives readings from phones that joined a live session.

    python -m app.receiver            finds this computer's address on the local network
    python -m app.receiver --host 192.168.1.5

It is separate from the dashboard, which stays on this computer only. It serves
four routes over HTTPS. Phones check this computer's key before they send anything.
"""
import argparse
import base64
import hashlib
import ipaddress
import json
import socket
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from . import live
from .auth import get_db
from .db import DATA, LivePoint, Session, now

CERT, KEY = DATA / "receiver.crt", DATA / "receiver.key"
MAX_BODY, MIN_GAP = 4096, 2
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def small_bodies_only(request: Request, call_next):
    if request.method == "POST":
        size = request.headers.get("content-length", "")
        if not size.isdigit() or int(size) > MAX_BODY:
            return JSONResponse({"detail": "Request too large"}, 413)
    return await call_next(request)


class Join(BaseModel):
    code: str = Field(max_length=40)
    name: str = Field(min_length=1, max_length=20, pattern=r"^[\w .-]+$")
    agreed: bool
    gps: bool
    simulated: bool = False


class Reading(BaseModel):
    """Only these fields are read. Anything else a phone sends is ignored."""
    cell_id: str | None = Field(None, pattern=r"^\d{1,3}-\d{1,3}-\d{1,8}-\d{1,11}$")
    radio: str | None = Field(None, pattern="^(GSM|UMTS|LTE|NR)$")
    dbm: float | None = Field(None, ge=-160, le=0)
    rsrp: float | None = Field(None, ge=-160, le=0)
    rsrq: float | None = Field(None, ge=-50, le=30)
    sinr: float | None = Field(None, ge=-30, le=50)
    lat: float | None = Field(None, ge=-90, le=90)
    lon: float | None = Field(None, ge=-180, le=180)
    accuracy: float | None = Field(None, ge=0, le=100000)


class Leave(BaseModel):
    delete: bool = False


def phone_of(authorization: str = Header(""), db=Depends(get_db)):
    phone, session = live.by_token(db, authorization.removeprefix("Bearer "))
    if not phone:
        raise HTTPException(410, "This session has ended")
    return phone, session


@app.get("/phone.py")
def script():
    text = (Path(__file__).parent / "phone.py").read_text()
    info = json.loads(live.INFO.read_text())
    mark = 'SERVER, CERT = "", ""\n'
    return PlainTextResponse(text.replace(
        mark, f"SERVER, CERT = {json.dumps([info['host'], info['port']])}, {json.dumps(CERT.read_text())}\n", 1))


@app.post("/join")
def join(body: Join, db=Depends(get_db)):
    if not body.agreed:
        raise HTTPException(403, "The phone's owner did not agree")
    for attempt in range(5):
        try:
            found = live.join(db, body.code, body.name.strip() or "Phone", body.gps, body.simulated)
            db.commit()
            break
        except IntegrityError:  # another audit entry was written at the same moment
            db.rollback()
    else:
        raise HTTPException(503, "Busy. Try again")
    if not found:
        raise HTTPException(403, "This code is not valid. It may be used or expired. Ask for a new one")
    token, phone, session = found
    out = {"token": token, "phone": phone.number, "seconds": session.ends - now()}
    if body.simulated:  # a route through the case's own towers
        out["towers"] = live.sample_route(db, session.case_id)
    return out


@app.post("/reading")
def reading(body: Reading, who=Depends(phone_of), db=Depends(get_db)):
    phone, session = who
    if phone.stopped or not live.running(session):
        raise HTTPException(410, "This session has ended")
    if phone.last_reading and now() - phone.last_reading < MIN_GAP:
        raise HTTPException(429, "Too fast")
    values = body.model_dump()
    if not phone.gps or values["lat"] is None or values["lon"] is None:  # enforced here too, not only on the phone
        values |= {"lat": None, "lon": None, "accuracy": None}
    db.add(LivePoint(phone_id=phone.id, ts=now(), **values))
    phone.last_seen = phone.last_reading = now()
    db.commit()
    return {"seconds": session.ends - now()}


@app.post("/leave")
def leave(body: Leave, who=Depends(phone_of), db=Depends(get_db)):
    phone, session = who
    for attempt in range(5):
        try:
            live.leave(db, phone, session, body.delete)
            db.commit()
            if body.delete:
                live.scrub()
            return {"ok": True}
        except IntegrityError:
            db.rollback()
    raise HTTPException(503, "Busy. Try again")


def certificate():
    """Create this computer's key once. Phones pin it, so no certificate authority is needed."""
    if not (CERT.exists() and KEY.exists()):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "CellTrace receiver")])
        ts = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(ts - timedelta(days=1))
                .not_valid_after(ts + timedelta(days=365))
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(key, hashes.SHA256()))
        KEY.touch(mode=0o600)
        KEY.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
        CERT.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    public = x509.load_pem_x509_certificate(CERT.read_bytes()).public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(public).digest()).decode()


def local_address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))  # picks a network card; sends nothing
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def main():
    p = argparse.ArgumentParser(prog="python -m app.receiver")
    p.add_argument("--host", help="this computer's address on the local network")
    p.add_argument("--port", type=int, default=8443)
    a = p.parse_args()
    host = a.host or local_address()
    try:
        private = ipaddress.ip_address(host).is_private
    except ValueError:
        sys.exit("--host must be an IP address")
    if not private:
        sys.exit(f"{host} is a public internet address. Use a private Wi-Fi or hotspot address")
    if host.startswith("127."):
        print("No network found, so only this computer can connect. Join a Wi-Fi or hotspot, or use --host.")
    pin = certificate()
    with Session() as db:
        live.purge(db)
    live.INFO.write_text(json.dumps({"host": host, "port": a.port, "pin": pin}))
    print(f"Receiving phones at {host}:{a.port}. Press Ctrl+C to stop. The dashboard is not shared.", flush=True)
    try:
        uvicorn.run(app, host=host, port=a.port, ssl_certfile=str(CERT), ssl_keyfile=str(KEY), log_level="warning")
    finally:
        live.INFO.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
