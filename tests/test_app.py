import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import agent, llm, radio, synth
from app.db import DATA, Session, engine
from app.main import app

client = TestClient(app)
_generate = synth.generate


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setattr(synth, "generate", lambda: _generate(seed=3, devices=120))
    return client.post("/api/demo").json()["id"]


def view(case):
    return client.get(f"/api/cases/{case}").json()


def steps(case):
    s = view(case)["steps"]
    return [x for x in s if x["run"] == max(y["run"] for y in s)]


def decide(step, approve=True):
    return client.post(f"/api/steps/{step['id']}/decide", json={"approve": approve})


def investigate(case, reject=()):
    assert client.post(f"/api/cases/{case}/investigate").status_code == 200
    for s in steps(case):
        assert decide(s, s["tool"] not in reject).status_code == 200


@pytest.mark.parametrize("args,band,dl,ul", [
    (("LTE", 1300), "B3", 1815.0, 1720.0), (("LTE", 38950), "B40", 2330.0, 2330.0),
    (("NR", 632000), "n78 / n77", 3480.0, 3480.0), (("NR", 428000), "n1", 2140.0, 1950.0),
    (("GSM", 60), "GSM 900", 947.0, 902.0), (("GSM", 512), "DCS 1800", 1805.2, 1710.2)])
def test_frequencies(args, band, dl, ul):
    r = radio.resolve(*args)
    assert (r["band"], r["downlink_mhz"], r["uplink_mhz"]) == (band, dl, ul)


def test_unknown_channel_is_not_guessed():
    assert not radio.resolve("LTE", None)["known"]
    assert not radio.resolve("LTE", 60000)["known"]


def test_full_investigation(demo):
    investigate(demo)
    v = view(demo)
    assert all(s["status"] == "done" for s in v["steps"])
    assert v["leads"] and all(x["sources"] and x["counter"] for x in v["leads"])
    report = client.get(f"/cases/{demo}/report")
    assert "SYNTHETIC DATA" in report.text and v["leads"][0]["device"] in report.text


def test_source_reference_points_to_the_real_row(demo):
    investigate(demo)
    lead = view(demo)["leads"][0]
    src = lead["sources"][0]
    ev, row = src["ref"][1:].split(":row ")
    with engine.connect() as c:
        stored = c.execute(text("select stored_as from evidence where id=:i"), {"i": ev}).scalar()
    line = (DATA / "evidence" / stored).read_text().splitlines()[int(row) - 1]
    assert src["cell_id"] in line and line.startswith(lead["imsi"][:5])


def test_nothing_runs_without_approval_or_out_of_order(demo):
    client.post(f"/api/cases/{demo}/investigate")
    s = steps(demo)
    assert all(x["status"] == "proposed" and not x["result"] for x in s)
    assert decide(s[1]).status_code == 409
    assert decide(s[0]).status_code == 200
    assert decide(s[0]).status_code == 409
    assert not view(demo)["leads"]


def test_rejected_steps(demo):
    investigate(demo, reject=["check_routine"])
    assert "Routine-presence check was not run" in " ".join(view(demo)["leads"][0]["counter"])
    investigate(demo, reject=["find_incident_towers"])
    assert {s["status"] for s in steps(demo)} == {"rejected", "skipped"}


def test_tampering_blocks_agent_and_marks_report(demo):
    ev = view(demo)["evidence"][1]["id"]
    client.post(f"/api/evidence/{ev}/simulate-tampering")
    assert [f["ok"] for f in client.post(f"/api/cases/{demo}/verify").json()["files"]] == [True, False, True]
    client.post(f"/api/cases/{demo}/investigate")
    r = decide(steps(demo)[0])
    assert r.status_code == 409 and "no longer matches" in r.json()["detail"]
    assert "INTEGRITY FAILURE" in client.get(f"/cases/{demo}/report").text
    client.post(f"/api/evidence/{ev}/simulate-tampering")
    assert decide(steps(demo)[0]).status_code == 200


def test_raw_identifiers_never_reach_the_database(demo):
    imsi, imei, iccid = _generate(seed=3, devices=120)["truth"]["target"][0]
    with engine.connect() as c:
        c.exec_driver_sql("pragma wal_checkpoint(truncate)")
    blob = (DATA / "celltrace.db").read_bytes()
    assert not any(x.encode() in blob for x in (imsi, imei, iccid))


def test_questions_need_approval(demo):
    investigate(demo)
    dev = view(demo)["leads"][0]["device"]
    for q, tool in ((f"Why is {dev} ranked?", "explain_lead"), (f"Where was {dev}?", "device_timeline"),
                    ("Was any evidence altered?", "evidence_status"), ("Show the top leads", "list_leads"),
                    ("How many devices were near each incident?", "incident_summary")):
        assert client.post(f"/api/cases/{demo}/ask", json={"question": q}).status_code == 200
        s = steps(demo)[0]
        assert s["tool"] == tool and s["status"] == "proposed"
        decide(s)
        assert steps(demo)[0]["result"]["summary"]
    assert client.post(f"/api/cases/{demo}/ask", json={"question": "Tell me a joke"}).status_code == 409


def test_review_and_exports(demo):
    investigate(demo)
    lead = view(demo)["leads"][0]["id"]
    assert client.post(f"/api/leads/{lead}/review", json={"status": "accepted", "note": ""}).status_code == 422
    client.post(f"/api/leads/{lead}/review", json={"status": "accepted", "note": "=HYPERLINK(1)"})
    assert "'=HYPERLINK(1)" in client.get(f"/cases/{demo}/report?format=csv").text
    data = client.get(f"/cases/{demo}/report?format=json").json()
    assert data["leads"][0]["status"] == "accepted" and data["synthetic"]


def test_history_filters_and_logs_authorisation(demo):
    r = client.get(f"/api/cases/{demo}/history", params={"operator": "DemoNet A", "radio_type": "lte", "limit": 5}).json()
    assert r["total"] > 5 and len(r["rows"]) == 5 and all(x["operator"] == "DemoNet A" for x in r["rows"])
    log = client.get(f"/api/cases/{demo}/audit").json()["entries"][0]
    assert log["action"] == "history.queried" and log["detail"]["authorisation"] == "SYNTHETIC-DEMO-ONLY"


def test_upload_validation():
    case = client.post("/api/cases", json={"title": "Real case", "officer": "Insp A", "auth_ref": "REF-1"}).json()["id"]

    def up(kind, body):
        return client.post(f"/api/cases/{case}/evidence", data={"kind": kind, "source": "test file"},
                           files={"file": ("x.csv", body)})
    good = "radio,mcc,net,area,cell,lon,lat,range\nLTE,404,1,2,3,80.2,13.0,500\nLTE,404,1,2,4,999,13.0,500\n"
    assert "Missing columns" in up("towers", "a,b\n1,2\n").json()["detail"]
    assert up("devices", "imsi,imei,iccid,timestamp,cell_id,event\n1,1,1,2026-01-01,none,call\n").status_code == 409
    r = up("towers", good).json()
    assert (r["rows"], r["skipped"]) == (1, 1)
    assert up("towers", good).status_code == 409
    ev = view(case)["evidence"][0]["id"]
    assert len(view(case)["evidence"]) == 1
    assert client.post(f"/api/evidence/{ev}/simulate-tampering").status_code == 403


def test_llm_output_is_checked(demo, monkeypatch):
    monkeypatch.setattr(llm, "ask", lambda *a: {"steps": [{"tool": "rank_leads", "rationale": "skip ahead"}]})
    client.post(f"/api/cases/{demo}/investigate")
    assert steps(demo)[0]["planner"] == agent.RULES
    monkeypatch.setattr(llm, "ask", lambda *a: {"summary": "DEV-AAAAAAAAAA is guilty."})
    for s in steps(demo):
        decide(s)
    assert steps(demo)[-1]["result"]["author"] == agent.RULES


def test_audit_chain_detects_edits(demo):
    assert client.get(f"/api/cases/{demo}/audit").json()["chain"]["ok"]
    with Session() as db:
        row = db.execute(text("select id, detail from audit order by id limit 1")).one()
        db.execute(text("update audit set detail=:d where id=:i"), {"d": json.dumps({"x": 1}), "i": row.id})
        db.commit()
        chain = client.get(f"/api/cases/{demo}/audit").json()["chain"]
        db.execute(text("update audit set detail=:d where id=:i"), {"d": row.detail, "i": row.id})
        db.commit()
    assert not chain["ok"] and chain["broken_at"] == row.id


def test_exclusion_is_logged_visible_and_reversible(demo):
    investigate(demo)
    first = view(demo)["leads"][0]
    dev, url = first["device"], f"/api/cases/{demo}/exclusions"
    body = {"device": dev, "category": "police", "reason": "Matched to the duty roster"}
    assert client.post(url, json=body | {"reason": "ok"}).status_code == 422
    assert client.post(url, json=body | {"device": "DEV-0000000000"}).status_code == 409
    assert client.post(url, json=body).status_code == 200
    assert client.post(url, json=body).status_code == 409
    v = view(demo)
    assert dev not in [x["device"] for x in v["leads"]] and v["ranking_stale"]
    r = client.post(f"/api/leads/{first['id']}/review", json={"status": "accepted", "note": "test"})
    assert r.status_code == 409
    html = client.get(f"/cases/{demo}/report").text
    assert "Matched to the duty roster" in html and "Exclusions changed after this ranking" in html
    assert "No approved draft" in html  # the old summary may name the excluded device
    assert f"{dev},,excluded" in client.get(f"/cases/{demo}/report?format=csv").text

    investigate(demo)
    v = view(demo)
    assert dev not in [x["device"] for x in v["leads"]] and not v["ranking_stale"]
    assert dev in next(s for s in steps(demo) if s["tool"] == "rank_leads")["result"]["summary"]
    client.post(f"/api/cases/{demo}/ask", json={"question": f"Why is {dev} ranked?"})
    decide(steps(demo)[0])
    assert "was excluded by Demo Officer" in steps(demo)[0]["result"]["summary"]

    x = v["exclusions"][0]["id"]
    assert client.post(f"/api/exclusions/{x}/restore", json={"reason": "Roster entry was wrong"}).status_code == 200
    assert client.post(f"/api/exclusions/{x}/restore", json={"reason": "Roster entry was wrong"}).status_code == 409
    assert view(demo)["ranking_stale"]
    investigate(demo)
    assert dev in [x["device"] for x in view(demo)["leads"]]
    log = client.get(f"/api/cases/{demo}/audit").json()
    assert log["chain"]["ok"] and {"device.excluded", "device.restored"} <= {e["action"] for e in log["entries"]}


def test_exclusion_between_ranking_and_draft_blocks_the_draft(demo):
    client.post(f"/api/cases/{demo}/investigate")
    s = steps(demo)
    for x in s[:-1]:
        decide(x)
    dev = view(demo)["leads"][0]["device"]
    client.post(f"/api/cases/{demo}/exclusions", json={"device": dev, "category": "medical", "reason": "Ambulance crew phone"})
    assert decide(s[-1]).status_code == 409
    assert decide(s[-1], approve=False).status_code == 200
