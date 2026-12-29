import json

import pytest
from sqlalchemy import text

from app import agent, llm, radio, synth
from app.db import DATA, Session, engine
from app.main import app
from tests.helpers import signed_in

client = signed_in("demo.officer", "officer")
boss = signed_in("demo.boss", "supervisor")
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


def exclude(case, device, category="police", reason="Matched to the duty roster"):
    """Request by the officer, approval by the supervisor."""
    r = client.post(f"/api/cases/{case}/exclusions", json={"device": device, "category": category, "reason": reason})
    if r.status_code != 200:
        return r
    x = view(case)["exclusions"][0]["id"]
    return boss.post(f"/api/exclusions/{x}/decide", json={"approve": True, "note": "Checked the roster"})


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
    case = client.post("/api/cases", json={"title": "Real case", "auth_ref": "REF-1"}).json()["id"]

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
    assert exclude(demo, dev).status_code == 200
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
    assert "approved by Test (demo.boss)" in steps(demo)[0]["result"]["summary"]

    x = v["exclusions"][0]["id"]
    assert client.post(f"/api/exclusions/{x}/restore", json={"reason": "Roster entry was wrong"}).status_code == 200
    assert client.post(f"/api/exclusions/{x}/restore", json={"reason": "Roster entry was wrong"}).status_code == 409
    assert view(demo)["ranking_stale"]
    investigate(demo)
    assert dev in [x["device"] for x in view(demo)["leads"]]
    log = client.get(f"/api/cases/{demo}/audit").json()
    assert log["chain"]["ok"] and {"exclusion.requested", "exclusion.approved", "device.restored"} <= {e["action"] for e in log["entries"]}


def test_exclusion_between_ranking_and_draft_blocks_the_draft(demo):
    client.post(f"/api/cases/{demo}/investigate")
    s = steps(demo)
    for x in s[:-1]:
        decide(x)
    dev = view(demo)["leads"][0]["device"]
    assert exclude(demo, dev, "medical").status_code == 200
    assert decide(s[-1]).status_code == 409
    assert decide(s[-1], approve=False).status_code == 200


@pytest.mark.parametrize("sql,problem", [
    ("update events set ts = ts + 40000 where id = (select max(id) from events where case_id = :c)", "imported records"),
    ("delete from events where id = (select max(id) from events where case_id = :c)", "imported records"),
    ("insert into events (case_id, evidence_id, row_no, device, tower_id, ts, kind) select case_id, evidence_id, "
     "999999, device, tower_id, ts, kind from events where case_id = :c limit 1", "imported records"),
    ("update towers set lat = lat + 0.01 where id = (select max(id) from towers where case_id = :c)", "imported records"),
    ("update devices set imsi = 'x' where id = (select max(id) from devices where case_id = :c)", "identifiers"),
    ("update incidents set start = start - 3600 where case_id = :c", "incidents"),
    ("insert into exclusions (case_id, device, category, reason, created, created_by, restore_reason, status) select "
     "case_id, device, 'police', 'forged', 1, 'x', '', 'active' from leads where case_id = :c limit 1", "exclusions"),
    ("update leads set score = 1 where case_id = :c", "leads"),
    ("update leads set status = 'rejected' where case_id = :c", "leads"),
    ("update steps set result = '{\"summary\": \"x\"}' where case_id = :c and seq = 2", "agent results"),
    ("update cases set auth_ref = 'OTHER' where id = :c", "case details"),
    # changing the stored hash as well does not help, because the audit log is the reference
    ("update evidence set sha256 = 'x' where case_id = :c", "no longer matches"),
])
def test_database_edits_are_detected_and_block_the_agent(demo, sql, problem):
    investigate(demo)
    assert client.post(f"/api/cases/{demo}/verify").json()["ok"]
    with Session() as db:
        assert db.execute(text(sql), {"c": demo}).rowcount
        db.commit()
    r = client.post(f"/api/cases/{demo}/verify").json()
    assert not r["ok"] and problem in " ".join(r["problems"])
    client.post(f"/api/cases/{demo}/investigate")
    s = steps(demo)[0]
    assert decide(s).status_code == 409
    assert steps(demo)[0]["status"] == "proposed" and steps(demo)[0]["decided_by"] is None
    assert "INTEGRITY FAILURE" in client.get(f"/cases/{demo}/report").text


def test_records_borrowed_from_another_case_are_detected(demo):
    other = client.post("/api/demo").json()["id"]
    with Session() as db:
        db.execute(text("insert into events (case_id, evidence_id, row_no, device, tower_id, ts, kind) select :c, "
                        "evidence_id, row_no, device, tower_id, ts, kind from events where case_id = :o limit 1"),
                   {"c": demo, "o": other})
        db.commit()
    assert not client.post(f"/api/cases/{demo}/verify").json()["ok"]


def test_normal_use_keeps_integrity(demo):
    investigate(demo)
    lead = view(demo)["leads"]
    client.post(f"/api/leads/{lead[0]['id']}/review", json={"status": "accepted", "note": "follow up"})
    assert exclude(demo, lead[-1]["device"], "fire").status_code == 200
    client.post(f"/api/cases/{demo}/incidents", json={"label": "Extra", "lat": 13, "lon": 80, "start": 1, "end": 2})
    client.post(f"/api/exclusions/{view(demo)['exclusions'][0]['id']}/restore", json={"reason": "Wrong crew phone"})
    client.post(f"/api/cases/{demo}/exclusions", json={"device": lead[-1]["device"], "category": "fire",
                                                       "reason": "Fire crew phone"})
    boss.post(f"/api/exclusions/{view(demo)['exclusions'][0]['id']}/decide",
              json={"approve": False, "note": "Not on the crew list"})
    r = client.post(f"/api/cases/{demo}/verify").json()
    assert r["ok"], r["problems"]


def test_demo_record_change_can_be_undone(demo):
    ev = view(demo)["evidence"][1]["id"]
    for expected in (False, True):
        client.post(f"/api/evidence/{ev}/simulate-tampering?target=record")
        assert client.post(f"/api/cases/{demo}/verify").json()["ok"] is expected


def small_case(devices, towers=("3,80.200,13.000", "4,80.300,13.100")):
    """Two incidents, one tower at each, and the given device rows."""
    case = client.post("/api/cases", json={"title": "Linking", "auth_ref": "REF-2"}).json()["id"]
    head = "radio,mcc,net,area,cell,lon,lat,range\n"
    files = {"towers": head + "".join(f"LTE,1,1,2,{t},500\n" for t in towers),
             "devices": "imsi,imei,iccid,timestamp,cell_id,event\n" + "\n".join(devices) + "\n"}
    for kind, body in files.items():
        r = client.post(f"/api/cases/{case}/evidence", data={"kind": kind, "source": "test", "synthetic": "true"},
                        files={"file": ("x.csv", body)})
        assert r.status_code == 200, r.text
    for label, lat, lon, start in (("One", 13.0, 80.2, 1767268800), ("Two", 13.1, 80.3, 1767441600)):
        client.post(f"/api/cases/{case}/incidents", json={"label": label, "lat": lat, "lon": lon, "start": start,
                                                          "end": start + 1800})
    return case


ONE, TWO = "2026-01-01T17:40:00+05:30,1-1-2-3,call", "2026-01-03T17:40:00+05:30,1-1-2-4,call"
IMEI = "35209900176148"


@pytest.mark.parametrize("rows,found", [
    ([f"001010000000001,{IMEI}1,1,{ONE}", f"001010000000002,{IMEI}0,2,{TWO}"], 1),  # new SIM, same phone
    ([f"001010000000001,{IMEI}1,1,{ONE}", f"001010000000001,352099001761999,1,{TWO}"], 1),  # new phone, same SIM
    ([f"001010000000001,{IMEI}1,1,{ONE}", f"001010000000002,352099001761999,2,{TWO}"], 0),  # nothing shared
    ([f"001010000000001,000000000000000,1,{ONE}", f"001010000000002,000000000000000,2,{TWO}"], 0),  # invalid IMEI
    ([f"00101000000000{n},{IMEI}1,1,{ONE if n < 4 else TWO}" for n in range(1, 8)], 0),  # copied IMEI
])
def test_linking_after_a_swap(rows, found):
    case = small_case(rows)
    investigate(case)
    leads = view(case)["leads"]
    assert len(leads) == found
    if found:
        assert "Joined from 2 device codes" in " ".join(leads[0]["reasons"])
        assert "can be copied" in " ".join(leads[0]["counter"])
        codes = [w.strip(",") for w in leads[0]["reasons"][1].split() if w.startswith("DEV-")]
        body = {"category": "police", "reason": "Matched to the duty roster"}
        r = client.post(f"/api/cases/{case}/exclusions", json=body | {"device": codes[1]})
        assert r.status_code == 409 and codes[0] in r.json()["detail"]
        assert client.post(f"/api/cases/{case}/exclusions", json=body | {"device": codes[0]}).status_code == 200
        x = view(case)["exclusions"][0]["id"]
        assert boss.post(f"/api/exclusions/{x}/decide", json={"approve": True, "note": "Checked the roster"}).is_success
        assert not view(case)["leads"] and client.post(f"/api/cases/{case}/verify").json()["ok"]


def test_missing_days_are_not_reported_as_absence():
    case = small_case([f"001010000000001,{IMEI}1,1,{ONE}", f"001010000000001,{IMEI}1,1,{TWO}"])
    investigate(case)
    lead = view(case)["leads"][0]
    assert lead["parts"]["unusual"] == 0 and "too few to judge" in " ".join(lead["counter"])


def test_nearest_tower_counts_even_if_its_range_is_too_short():
    row = [f"001010000000001,{IMEI}1,1,{ONE}", f"001010000000001,{IMEI}1,1,{TWO}"]
    case = small_case(row, towers=("3,80.200,13.015", "4,80.300,13.100"))  # 1.7 km away, range 500 m
    investigate(case)
    assert len(view(case)["leads"]) == 1


def test_record_elsewhere_during_an_incident_counts_against_a_lead(demo):
    investigate(demo)
    text = " ".join(" ".join(x["counter"]) for x in view(demo)["leads"])
    assert "no record anywhere at that time" in text or "recorded in a different area" in text
    assert "may not be on it" in next(s for s in steps(demo) if s["tool"] == "rank_leads")["result"]["summary"]


def test_routine_check_counts_real_days(demo):
    """Compare with a plain Python count over the same records."""
    from app import scoring
    from app.db import Event
    with Session() as db:
        towers = scoring.incident_towers(db, demo, 300)
        near = scoring.co_located(db, demo, towers, 30)
        got = scoring.baseline(db, demo, towers, near, 30)
        events = db.query(Event.device, Event.tower_id, Event.ts).filter(Event.case_id == demo).all()
        main = scoring.main_codes(near["linked"])
        assert got
        for i in scoring.incidents(db, demo):
            a, b = i.start - 1800, i.end + 1800
            windows = {k: [e for e in events if a + k * 86400 <= e.ts <= b + k * 86400] for k in range(-20, 21)}
            days = [k for k, rows in windows.items() if k and rows and len(rows) >= .2 * len(windows[0])]
            assert 5 <= len(days) <= 13
            for d, result in got.items():
                if str(i.id) in result:
                    seen = sum(any(main.get(e.device, e.device) == d and e.tower_id in towers[str(i.id)]
                                   for e in windows[k]) for k in days)
                    assert result[str(i.id)] == {"other_days_present": seen, "days_compared": len(days)}


class FakeModel:
    """Answers like a model, chosen by what the request is for."""

    def __init__(self, monkeypatch, plan=None, pick=None, tool=None, during=None):
        self.plan, self.pick, self.tool, self.during = plan, pick, tool, during
        monkeypatch.setattr(llm, "enabled", lambda: True)
        monkeypatch.setattr(llm, "ask", self.ask)

    def ask(self, system, user, schema):
        if "steps" in schema["properties"]:
            return self.plan
        if "tool" in schema["properties"]:
            return {"tool": self.tool}
        if self.during:
            self.during()
        names = schema["properties"]["devices"]["items"]["properties"]["device"]["enum"]
        return {"devices": [{"device": d} | self.pick for d in names]} if self.pick else None


FULL = {"steps": [{"tool": p[0], "rationale": "Eliminate the guilty", "radius_m": 3000, "window_min": 1} for p in agent.PLAN]}


def test_model_plan_uses_fixed_wording_and_limits(demo, monkeypatch):
    FakeModel(monkeypatch, plan=FULL)
    client.post(f"/api/cases/{demo}/investigate")
    s = steps(demo)
    assert s[0]["planner"].startswith("Local model") and [x["rationale"] for x in s] == [p[2] for p in agent.PLAN]
    assert s[0]["args"] == {"radius_m": 600} and s[1]["args"] == {"window_min": 15}


@pytest.mark.parametrize("pick,used", [
    ({"for": [1], "against": [1, 2]}, True), ({"for": [1], "against": [99]}, False), ({"for": [0], "against": [1]}, False),
    ({"for": [], "against": [1]}, False), ({"for": [1]}, False), ({"for": ["guilty"], "against": [1]}, False)])
def test_report_only_contains_recorded_facts(demo, monkeypatch, pick, used):
    FakeModel(monkeypatch, plan=FULL, pick=pick)
    investigate(demo)
    r, leads = steps(demo)[-1]["result"], view(demo)["leads"][:3]
    assert ("chosen by local model" in r["author"]) == used and ("not usable" in r["author"]) != used
    text = r["narrative"]
    for x in leads if used else leads[:1]:
        assert x["reasons"][0] in text and x["counter"][0] in text
        text = text.replace(f"{x['device']} has a triage score of {x['score']:g} out of 100.", "")
        for fact in sorted(x["reasons"] + x["counter"], key=len, reverse=True):
            text = text.replace(fact, "")
    assert "DEV-" not in text and "guilty" not in text


def test_unsupported_question_is_refused(demo, monkeypatch):
    FakeModel(monkeypatch, tool="unsupported")
    r = client.post(f"/api/cases/{demo}/ask", json={"question": "Who is guilty?"})
    assert r.status_code == 409 and "I can answer" in r.json()["detail"]


def test_other_people_can_work_while_the_model_thinks(demo, monkeypatch):
    """An exclusion approved during the draft must succeed, and must stop the outdated draft."""
    fake = FakeModel(monkeypatch, plan=FULL, pick={"for": [1], "against": [1]})
    client.post(f"/api/cases/{demo}/investigate")
    s = steps(demo)
    for x in s[:-1]:
        assert decide(x).status_code == 200
    done = []
    fake.during = lambda: done.append(exclude(demo, view(demo)["leads"][-1]["device"]).status_code)
    r = decide(s[-1])
    assert done == [200] and r.status_code == 409 and "Exclusions changed" in r.json()["detail"]
    assert steps(demo)[-1]["status"] == "proposed" and client.post(f"/api/cases/{demo}/verify").json()["ok"]
