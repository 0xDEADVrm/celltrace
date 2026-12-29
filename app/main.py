import csv
import io
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import agent, auth, live, llm, radio, scoring, synth
from .auth import current_user, get_db, officer, supervisor
from .db import Audit, Case, Device, Event, Evidence, Exclusion, Incident, Lead, Signal, Step, Tower, User, now
from .evidence import (STORE, BadEvidence, audit, check_integrity, incident_facts, ingest, ist, verify_audit)

HERE = Path(__file__).parent
MAX_UPLOAD = 100 * 1024 * 1024
app = FastAPI(title="CellTrace", docs_url=None, redoc_url=None, openapi_url=None,
              dependencies=[Depends(auth.same_origin)])
# There is no HTTPS, so only local host names are served.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
pages = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=True)
pages.filters["ist"] = ist


@app.middleware("http")
async def headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if not request.url.path.startswith("/static"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(agent.Refused)
@app.exception_handler(BadEvidence)
def refused(_, e):
    return JSONResponse({"detail": str(e)}, 409)


@app.exception_handler(IntegrityError)
def conflict(_, e):
    return JSONResponse({"detail": "Another action was saved at the same moment. Try again"}, 409)


# Every route that touches a case goes through one of these. A case that the user
# may not see gives the same 404 as one that does not exist.
def visible(db, user: User, case_id):
    case = db.get(Case, case_id)
    if not case or not (user.role == "supervisor" or case.owner_id == user.id):
        raise HTTPException(404, "Not found")
    return case


def get_case(case_id: int, user=Depends(current_user), db=Depends(get_db)):
    return visible(db, user, case_id)


def my_case(case_id: int, user=Depends(officer), db=Depends(get_db)):
    return visible(db, user, case_id)


def find(db, user, model, row_id):
    """A row that belongs to a case, and that case."""
    row = db.get(model, row_id)
    if not row:
        raise HTTPException(404, "Not found")
    return row, visible(db, user, row.case_id)


def as_dict(row, *skip):
    return {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name not in skip}


def save_incident(db, case, user, values):
    row = Incident(case_id=case.id, **values)
    db.add(row)
    db.flush()
    audit(db, case.id, user.label, "incident.added", **incident_facts(row))


def exclusions(db, case_id):
    return [as_dict(x) for x in db.scalars(
        select(Exclusion).where(Exclusion.case_id == case_id).order_by(Exclusion.id.desc()))]


class NewCase(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    auth_ref: str = Field(min_length=3, max_length=100)


class NewIncident(BaseModel):
    label: str = Field(min_length=2, max_length=200)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    start: int
    end: int


class Decision(BaseModel):
    approve: bool


class Review(BaseModel):
    status: str = Field(pattern="^(accepted|rejected)$")
    note: str = Field(min_length=3, max_length=1000)


class NewExclusion(BaseModel):
    device: str = Field(pattern=r"^\s*[Dd][Ee][Vv]-[0-9A-Fa-f]{10}\s*$")
    category: str = Field(pattern="^(police|medical|fire|bank|other)$")
    reason: str = Field(min_length=10, max_length=1000)


class ExclusionDecision(BaseModel):
    approve: bool
    note: str = Field(min_length=10, max_length=1000)


class Restore(BaseModel):
    reason: str = Field(min_length=10, max_length=1000)


class Credentials(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=500)


class LiveStart(BaseModel):
    minutes: int = Field(60, ge=5, le=240)


@app.get("/")
def index():
    return FileResponse(HERE / "static" / "index.html")


@app.post("/api/login")
def login(body: Credentials, request: Request, db=Depends(get_db)):
    token = auth.sign_in(db, body.username, body.password)
    if not token:
        raise HTTPException(401, "Wrong username or password. After 5 failed attempts, an account is locked for 5 minutes")
    response = JSONResponse({"ok": True})
    response.set_cookie(auth.COOKIE, token, max_age=auth.LONGEST, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https")
    return response


@app.post("/api/logout")
def logout(request: Request, db=Depends(get_db)):
    auth.sign_out(db, request.cookies.get(auth.COOKIE, ""))
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth.COOKIE)
    return response


@app.get("/api/me")
def me(user=Depends(current_user)):
    return {"name": user.label, "role": user.role, "planner": f"Local model: {llm.MODEL}" if llm.enabled() else agent.RULES}


@app.get("/api/cases")
def cases(user=Depends(current_user), db=Depends(get_db)):
    waiting = dict(db.execute(select(Exclusion.case_id, func.count()).where(Exclusion.status == "pending")
                              .group_by(Exclusion.case_id)).all())
    rows = select(Case).order_by(Case.id.desc())
    if user.role != "supervisor":
        rows = rows.where(Case.owner_id == user.id)
    return [as_dict(c) | {"waiting": waiting.get(c.id, 0)} for c in db.scalars(rows)]


def open_case(db, user, **values):
    case = Case(officer=user.label, owner_id=user.id, **values)
    db.add(case)
    db.flush()
    audit(db, case.id, user.label, "case.created", title=case.title, authorisation=case.auth_ref, owner=user.id)
    return case


@app.post("/api/cases")
def create_case(body: NewCase, user=Depends(officer), db=Depends(get_db)):
    case = open_case(db, user, **body.model_dump())
    db.commit()
    return {"id": case.id}


@app.post("/api/demo")
def load_demo(user=Depends(officer), db=Depends(get_db)):
    data = synth.generate()
    case = open_case(db, user, title="Demo: linked ATM skimming incidents", auth_ref="SYNTHETIC-DEMO-ONLY",
                     synthetic=True)
    for i in data["incidents"]:
        save_incident(db, case, user, i)
    for kind, raw in data["files"].items():
        ingest(db, case, kind, f"synthetic_{kind}.csv", raw, "CellTrace synthetic generator", True, user.label)
    db.commit()
    return {"id": case.id}


@app.get("/api/cases/{case_id}")
def overview(case=Depends(get_case), db=Depends(get_db)):
    runs = db.scalars(select(Step).where(Step.case_id == case.id).order_by(Step.run.desc(), Step.seq)).all()
    steps = []
    for s in runs:
        d = as_dict(s)
        # Intermediate tables can be large; the page only needs these fields.
        d["result"] = {k: v for k, v in (s.result or {}).items() if k in ("summary", "narrative", "author", "sources")}
        steps.append(d)
    leads = []
    for x in agent.latest_leads(db, case.id):
        dev = db.scalar(select(Device).where(Device.case_id == case.id, Device.token == x.device))
        leads.append(as_dict(x) | {"imsi": dev.imsi, "imei": dev.imei, "iccid": dev.iccid})
    return {"case": as_dict(case), "steps": steps, "leads": leads, "exclusions": exclusions(db, case.id),
            "ranking_stale": agent.ranking_is_stale(db, case.id),
            "incidents": [as_dict(i) for i in scoring.incidents(db, case.id)],
            "evidence": [as_dict(e, "stored_as") for e in db.scalars(
                select(Evidence).where(Evidence.case_id == case.id).order_by(Evidence.id))],
            "devices": db.scalar(select(func.count(Device.id)).where(Device.case_id == case.id)),
            "events": db.scalar(select(func.count(Event.id)).where(Event.case_id == case.id))}


@app.post("/api/cases/{case_id}/incidents")
def add_incident(body: NewIncident, case=Depends(my_case), user=Depends(officer), db=Depends(get_db)):
    if not 0 <= body.end - body.start <= 7 * 86400:
        raise HTTPException(422, "The end must be after the start, and within 7 days")
    save_incident(db, case, user, body.model_dump())
    db.commit()
    return {"ok": True}


@app.post("/api/cases/{case_id}/evidence")
def upload(kind: str = Form(), source: str = Form(min_length=3, max_length=200), synthetic: bool = Form(False),
           file: UploadFile = File(), case=Depends(my_case), user=Depends(officer), db=Depends(get_db)):
    raw = file.file.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(413, "The file is larger than 100 MB")
    ev = ingest(db, case, kind, Path(file.filename or "upload.csv").name, raw, source, synthetic, user.label)
    db.commit()
    return {"id": ev.id, "rows": ev.rows, "skipped": ev.skipped, "sha256": ev.sha256}


@app.post("/api/cases/{case_id}/verify")
def verify(case=Depends(get_case), user=Depends(current_user), db=Depends(get_db)):
    result = check_integrity(db, case.id)
    audit(db, case.id, user.label, "integrity.checked" if result["ok"] else "integrity.failed",
          files=len(result["files"]), problems=result["problems"])
    db.commit()
    return result


@app.post("/api/evidence/{evidence_id}/simulate-tampering")
def tamper(evidence_id: int, target: str = Query("file", pattern="^(file|record)$"), user=Depends(officer),
           db=Depends(get_db)):
    """Demo only. Changes a synthetic file by one bit, or one database record by one second. Repeat to undo."""
    ev, case = find(db, user, Evidence, evidence_id)
    if not ev.synthetic or not case.synthetic:
        raise HTTPException(403, "Only available for the synthetic demo case")
    if target == "record":
        row = db.scalar(select(Event).where(Event.evidence_id == ev.id).order_by(Event.id).limit(1))
        if not row:
            raise HTTPException(409, "This file has no device records")
        row.ts ^= 1
        db.commit()
        return {"ok": True}
    path = STORE / ev.stored_as
    raw = bytearray(path.read_bytes())
    raw[len(raw) // 2] ^= 1
    path.write_bytes(raw)
    return {"ok": True}


@app.post("/api/cases/{case_id}/investigate")
def investigate(case=Depends(my_case), user=Depends(officer), db=Depends(get_db)):
    run = agent.propose_plan(db, case, user)
    db.commit()
    return {"run": run}


@app.post("/api/cases/{case_id}/ask")
def ask(body: Question, case=Depends(my_case), user=Depends(officer), db=Depends(get_db)):
    agent.propose_answer(db, case, user, body.question)
    db.commit()
    return {"ok": True}


@app.post("/api/steps/{step_id}/decide")
def decide(step_id: int, body: Decision, user=Depends(officer), db=Depends(get_db)):
    step, _ = find(db, user, Step, step_id)
    agent.decide(db, step, user, body.approve)
    db.commit()
    return {"status": step.status}


@app.post("/api/leads/{lead_id}/review")
def review(lead_id: int, body: Review, user=Depends(officer), db=Depends(get_db)):
    lead, case = find(db, user, Lead, lead_id)
    if lead.device in agent.active_exclusions(db, case.id):
        raise agent.Refused("This device is excluded. Restore it before reviewing it")
    lead.status, lead.note = body.status, body.note
    audit(db, case.id, user.label, f"lead.{body.status}", device=lead.device, run=lead.run, note=body.note)
    db.commit()
    return {"ok": True}


@app.post("/api/cases/{case_id}/exclusions")
def exclude(body: NewExclusion, case=Depends(my_case), user=Depends(officer), db=Depends(get_db)):
    agent.request_exclusion(db, case, user, body.device, body.category, body.reason)
    db.commit()
    return {"ok": True}


@app.post("/api/exclusions/{exclusion_id}/decide")
def decide_exclusion(exclusion_id: int, body: ExclusionDecision, user=Depends(supervisor), db=Depends(get_db)):
    row, case = find(db, user, Exclusion, exclusion_id)
    agent.decide_exclusion(db, case, user, row, body.approve, body.note)
    db.commit()
    return {"ok": True}


@app.post("/api/exclusions/{exclusion_id}/restore")
def restore(exclusion_id: int, body: Restore, user=Depends(officer), db=Depends(get_db)):
    row, case = find(db, user, Exclusion, exclusion_id)
    agent.restore(db, case, user, row, body.reason)
    db.commit()
    return {"ok": True}


@app.get("/api/cases/{case_id}/towers")
def towers(case=Depends(get_case), db=Depends(get_db)):
    sources = {e.id: e.source for e in db.scalars(select(Evidence).where(Evidence.case_id == case.id))}
    sampled = set(db.scalars(select(Signal.tower_id).distinct()))
    return [as_dict(t) | {"frequency": radio.resolve(t.radio, t.channel), "source": sources[t.evidence_id],
                          "has_signal": t.id in sampled}
            for t in db.scalars(select(Tower).where(Tower.case_id == case.id))]


@app.get("/api/towers/{tower_id}/signals")
def signals(tower_id: int, user=Depends(current_user), db=Depends(get_db)):
    find(db, user, Tower, tower_id)
    return [as_dict(s, "evidence_id", "tower_id") for s in db.scalars(
        select(Signal).where(Signal.tower_id == tower_id).order_by(Signal.ts))]


@app.get("/api/cases/{case_id}/history")
def history(start: int | None = None, end: int | None = None, operator: str = "", radio_type: str = "",
            cell_id: str = "", limit: int = Query(200, ge=1, le=1000), case=Depends(get_case),
            user=Depends(current_user), db=Depends(get_db)):
    where = [Event.case_id == case.id]
    if start is not None:
        where.append(Event.ts >= start)
    if end is not None:
        where.append(Event.ts <= end)
    if operator:
        where.append(Tower.operator == operator)
    if radio_type:
        where.append(Tower.radio == radio_type.upper())
    if cell_id:
        where.append(Tower.cell_id == cell_id.strip())
    joined = select(Event, Tower).join(Tower, Tower.id == Event.tower_id).where(*where)
    total = db.scalar(select(func.count()).select_from(joined.subquery()))
    rows = db.execute(joined.order_by(Event.ts).limit(limit)).all()
    audit(db, case.id, user.label, "history.queried", authorisation=case.auth_ref, matches=total, start=start,
          end=end, operator=operator, radio=radio_type, cell_id=cell_id)
    db.commit()
    return {"total": total, "rows": [
        {"time": ist(e.ts), "device": e.device, "event": e.kind, "cell_id": t.cell_id, "operator": t.operator,
         "radio": t.radio, "ref": f"E{e.evidence_id}:row {e.row_no}"} for e, t in rows]}


@app.get("/api/cases/{case_id}/audit")
def audit_log(case=Depends(get_case), db=Depends(get_db)):
    rows = db.scalars(select(Audit).where(Audit.case_id == case.id).order_by(Audit.id.desc()).limit(500))
    return {"chain": verify_audit(db), "entries": [as_dict(a) | {"time": ist(a.ts)} for a in rows]}


@app.get("/api/cases/{case_id}/live")
def live_state(case=Depends(get_case), db=Depends(get_db)):
    return live.state(db, case)


@app.post("/api/cases/{case_id}/live/start")
def live_start(body: LiveStart, case=Depends(my_case), user=Depends(officer), db=Depends(get_db)):
    live.start(db, case, user, body.minutes)
    db.commit()
    return {"ok": True}


@app.post("/api/cases/{case_id}/live/invite")
def live_invite(case=Depends(my_case), user=Depends(officer), db=Depends(get_db)):
    out = live.invite(db, case, user)
    db.commit()
    return out


@app.post("/api/cases/{case_id}/live/stop")
def live_stop(case=Depends(my_case), user=Depends(officer), db=Depends(get_db)):
    live.stop(db, case, user)
    db.commit()
    return {"ok": True}


@app.post("/api/cases/{case_id}/live/delete")
def live_delete(case=Depends(my_case), user=Depends(officer), db=Depends(get_db)):
    live.erase(db, case, user)
    db.commit()
    live.scrub()
    return {"ok": True}


def _safe(value):
    """Stop spreadsheet programs from treating a cell as a formula."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@app.get("/cases/{case_id}/report")
def report(format: str = Query("html", pattern="^(html|json|csv)$"), case=Depends(get_case),
           user=Depends(current_user), db=Depends(get_db)):
    leads = agent.latest_leads(db, case.id)
    draft = db.scalar(select(Step).where(Step.case_id == case.id, Step.tool == "draft_report", Step.status == "done",
                                         Step.run == (leads[0].run if leads else -1)))
    stale = agent.ranking_is_stale(db, case.id)
    check = check_integrity(db, case.id)
    files = check["files"]
    entry = audit(db, case.id, user.label, "report.exported", format=format)
    db.commit()
    evidence = {e.id: e for e in db.scalars(select(Evidence).where(Evidence.case_id == case.id))}
    data = {"case": as_dict(case), "generated": now(), "synthetic": any(e.synthetic for e in evidence.values()),
            "incidents": [as_dict(i) for i in scoring.incidents(db, case.id)],
            "evidence": [f | {"source": evidence[f["id"]].source, "synthetic": evidence[f["id"]].synthetic,
                              "uploaded": evidence[f["id"]].uploaded} for f in files],
            "integrity_ok": check["ok"], "integrity_problems": check["problems"], "audit_chain": verify_audit(db), "audit_head": entry.hash,
            "narrative": draft.result if draft and not stale else None,
            "ranking_stale": stale, "exclusions": exclusions(db, case.id), "leads": [as_dict(x) for x in leads]}
    if format == "json":
        return JSONResponse(data, headers={"Content-Disposition": f"attachment; filename=celltrace-{case.id}.json"})
    if format == "csv":
        f = io.StringIO()
        w = csv.writer(f)
        w.writerow(["synthetic_data", "integrity_ok", "rank", "device", "score", "status", "officer_note",
                    "reasons", "counter_evidence", "sources"])
        for x in leads:
            w.writerow(map(_safe, [data["synthetic"], data["integrity_ok"], x.rank, x.device, x.score, x.status,
                                   x.note, " | ".join(x.reasons), " | ".join(x.counter),
                                   " | ".join(s["ref"] for s in x.sources)]))
        for x in data["exclusions"]:
            if x["status"] == "active":
                w.writerow(map(_safe, [data["synthetic"], data["integrity_ok"], "", x["device"], "", "excluded",
                                       f"{x['category']}: {x['reason']} (approved by {x['decided_by']})", "", "", ""]))
        return Response(f.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=celltrace-{case.id}.csv"})
    return HTMLResponse(pages.get_template("report.html").render(**data))
