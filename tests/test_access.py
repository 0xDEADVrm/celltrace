import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from app import auth, synth, users
from app.db import DATA, Audit, Login, Session, User, engine
from app.evidence import check_integrity
from app.main import app
from tests.helpers import PASSWORD, signed_in

_generate = synth.generate
OPEN = {("GET", "/"), ("POST", "/api/login"), ("POST", "/api/logout")}
NOTE = {"note": "Checked the duty roster"}


@pytest.fixture(scope="module")
def people():
    return {"owner": signed_in("owner", "officer"), "other": signed_in("other", "officer"),
            "boss": signed_in("boss", "supervisor")}


@pytest.fixture(scope="module")
def case(people):
    """An investigated case, with one row of every kind."""
    synth.generate = lambda: _generate(seed=3, devices=120)
    try:
        c = people["owner"].post("/api/demo").json()["id"]
    finally:
        synth.generate = _generate
    run_plan(people["owner"], c)
    dev = people["owner"].get(f"/api/cases/{c}").json()["leads"][-1]["device"]
    assert request(people["owner"], c, dev).status_code == 200
    return c


def run_plan(client, c):
    client.post(f"/api/cases/{c}/investigate")
    s = client.get(f"/api/cases/{c}").json()["steps"]
    for x in [x for x in s if x["run"] == s[0]["run"]]:
        assert client.post(f"/api/steps/{x['id']}/decide", json={"approve": True}).status_code == 200


def request(client, c, device):
    return client.post(f"/api/cases/{c}/exclusions", json={
        "device": device, "category": "police", "reason": "Matched to the duty roster"})


def routes():
    return [(m, r.path) for r in app.routes if hasattr(r, "methods") for m in r.methods - {"HEAD"}]


def calls(client, c):
    """Every route with real ids from the case, and a body that is valid."""
    v = client.get(f"/api/cases/{c}").json()
    ids = {"case_id": c, "step_id": v["steps"][0]["id"], "lead_id": v["leads"][0]["id"],
           "evidence_id": v["evidence"][1]["id"], "exclusion_id": v["exclusions"][0]["id"],
           "tower_id": client.get(f"/api/cases/{c}/towers").json()[0]["id"]}
    body = {"/api/cases": {"title": "A case", "auth_ref": "REF"}, "incidents": {
        "label": "Extra", "lat": 13, "lon": 80, "start": 1, "end": 2}, "ask": {"question": "Show the top leads"},
        "review": {"status": "accepted", "note": "test"}, "restore": {"reason": "Matched to the roster"},
        "exclusions": {"device": v["leads"][0]["device"], "category": "police", "reason": "Matched to the roster"},
        "/api/steps/{step_id}/decide": {"approve": True},
        "/api/exclusions/{exclusion_id}/decide": {"approve": True} | NOTE}
    for m, path in routes():
        kw = {"json": body.get(path) or body.get(path.rsplit("/", 1)[-1]) or {}} if m == "POST" else {}
        if path.endswith("/evidence"):
            kw = {"data": {"kind": "towers", "source": "test"}, "files": {"file": ("x.csv", b"a")}}
        yield m, path, path.format(**ids), kw


def test_every_route_needs_a_login(people, case):
    checked = 0
    for m, path, url, kw in calls(people["owner"], case):
        if (m, path) not in OPEN:
            assert TestClient(app).request(m, url, **kw).status_code == 401, (m, path)
            checked += 1
    assert checked >= 19
    assert TestClient(app).get("/docs").status_code == TestClient(app).get("/openapi.json").status_code == 404


def test_another_officer_cannot_reach_any_part_of_the_case(people, case):
    before = people["owner"].get(f"/api/cases/{case}").json()
    checked = 0
    for m, path, url, kw in calls(people["owner"], case):
        if "{" in path:
            want = 403 if path == "/api/exclusions/{exclusion_id}/decide" else 404
            assert people["other"].request(m, url, **kw).status_code == want, (m, path)
            checked += 1
    assert checked >= 15
    assert case not in [c["id"] for c in people["other"].get("/api/cases").json()]
    assert people["owner"].get(f"/api/cases/{case}").json() == before


def test_supervisor_can_view_but_not_investigate(people, case):
    before = people["owner"].get(f"/api/cases/{case}").json()
    for m, path, url, kw in calls(people["owner"], case):
        if m == "GET":
            assert people["boss"].get(url).status_code == 200, path
        elif path not in ("/api/exclusions/{exclusion_id}/decide", "/api/cases/{case_id}/verify") and (m, path) not in OPEN:
            assert people["boss"].request(m, url, **kw).status_code == 403, path
    assert people["owner"].get(f"/api/cases/{case}").json() == before


def test_exclusion_needs_a_supervisor(people, case):
    owner, boss, url = people["owner"], people["boss"], f"/api/cases/{case}"
    v = owner.get(url).json()
    x = v["exclusions"][0]
    # A request changes nothing yet
    assert x["status"] == "pending" and x["device"] in [y["device"] for y in v["leads"]] and not v["ranking_stale"]
    assert request(owner, case, x["device"]).status_code == 409
    assert "Waiting. Not in effect" in owner.get(f"/cases/{case}/report").text
    assert ",excluded," not in owner.get(f"/cases/{case}/report?format=csv").text
    decide = f"/api/exclusions/{x['id']}/decide"
    assert owner.post(decide, json={"approve": True} | NOTE).status_code == 403
    assert owner.post(f"/api/exclusions/{x['id']}/restore", json={"reason": "Not needed now"}).status_code == 409
    assert boss.post(decide, json={"approve": True, "note": "ok"}).status_code == 422
    assert boss.post(decide, json={"approve": False} | NOTE).status_code == 200
    assert boss.post(decide, json={"approve": True} | NOTE).status_code == 409
    assert x["device"] in [y["device"] for y in owner.get(url).json()["leads"]]
    # After a refusal the officer can ask again
    assert request(owner, case, x["device"]).status_code == 200
    assert next(c for c in boss.get("/api/cases").json() if c["id"] == case)["waiting"] == 1
    x = owner.get(url).json()["exclusions"][0]
    assert boss.post(f"/api/exclusions/{x['id']}/decide", json={"approve": True} | NOTE).status_code == 200
    v = owner.get(url).json()
    assert x["device"] not in [y["device"] for y in v["leads"]] and v["ranking_stale"]
    html = owner.get(f"/cases/{case}/report").text
    assert "Approved by Test (boss)" in html and "Declined by Test (boss)" in html
    assert owner.post(f"{url}/verify").json()["ok"]


def test_nobody_decides_their_own_request(people, case):
    dev = people["owner"].get(f"/api/cases/{case}").json()["leads"][0]["device"]
    assert request(people["owner"], case, dev).status_code == 200
    x = people["owner"].get(f"/api/cases/{case}").json()["exclusions"][0]["id"]
    with Session() as db:  # the officer is promoted after asking
        db.execute(update(User).where(User.username == "owner").values(role="supervisor"))
        db.commit()
    try:
        r = people["owner"].post(f"/api/exclusions/{x}/decide", json={"approve": True} | NOTE)
    finally:
        with Session() as db:
            db.execute(update(User).where(User.username == "owner").values(role="officer"))
            db.commit()
    assert r.status_code == 409 and "different person" in r.json()["detail"]


@pytest.mark.parametrize("change", ["status = 'active'", "status = 'active', decided_by = 'Test (boss)', decided = 1",
                                    "reason = 'something else'", "created_by = 'Someone else'"])
def test_forged_approval_is_detected(people, case, change):
    with Session() as db:
        assert check_integrity(db, case)["ok"]
        assert db.execute(text(f"update exclusions set {change} where status = 'pending' and case_id = :c"),
                          {"c": case}).rowcount
        assert "The exclusions were changed" in " ".join(check_integrity(db, case)["problems"])
        db.rollback()


def test_actions_are_logged_under_the_signed_in_person(people, case):
    people["boss"].get(f"/api/cases/{case}/history")
    entry = people["owner"].get(f"/api/cases/{case}/audit").json()["entries"][0]
    assert entry["action"] == "history.queried" and entry["actor"] == "Test (boss)"
    c = people["owner"].post("/api/cases", json={"title": "Named", "auth_ref": "REF", "officer": "Someone else"}).json()
    assert people["owner"].get(f"/api/cases/{c['id']}").json()["case"]["officer"] == "Test (owner)"


def test_lockout_and_password_storage():
    signed_in("locked", "officer")
    c = TestClient(app)

    def attempt(password, name="locked"):
        return c.post("/api/login", json={"username": name, "password": password})
    messages = {attempt("wrong password").text for _ in range(auth.MAX_FAILED)}
    assert attempt(PASSWORD).status_code == 401  # correct, but locked
    assert messages == {attempt(PASSWORD, "nobody").text}  # does not reveal which accounts exist
    with Session() as db:
        db.execute(update(User).where(User.username == "locked").values(locked_until=0))
        db.commit()
    assert attempt(PASSWORD).status_code == 200
    token = c.cookies[auth.COOKIE]
    with engine.connect() as conn:
        conn.exec_driver_sql("pragma wal_checkpoint(truncate)")
    blob = (DATA / "celltrace.db").read_bytes()
    assert PASSWORD.encode() not in blob and token.encode() not in blob


def test_cookie_and_sign_out():
    signed_in("leaver", "officer")
    c = TestClient(app)
    header = c.post("/api/login", json={"username": "Leaver", "password": PASSWORD}).headers["set-cookie"].lower()
    assert "httponly" in header and "samesite=strict" in header
    token = c.cookies[auth.COOKIE]
    assert c.get("/api/me").json()["role"] == "officer"
    c.post("/api/logout")
    stolen = TestClient(app, cookies={auth.COOKIE: token})
    assert stolen.get("/api/me").status_code == 401


@pytest.mark.parametrize("values", [{"last_seen": 1}, {"expires": 1}])
def test_sessions_expire(values):
    c = signed_in("sleeper", "officer")
    with Session() as db:
        uid = db.scalar(select(User.id).where(User.username == "sleeper"))
        db.execute(update(Login).where(Login.user_id == uid).values(**values))
        db.commit()
    assert c.get("/api/me").status_code == 401


def test_requests_from_other_sites_are_refused(people):
    body = {"title": "Forged", "auth_ref": "REF"}
    for origin, code in (("http://localhost:9999", 403), ("https://evil.example", 403), ("null", 403),
                         ("http://testserver", 200)):
        assert people["owner"].post("/api/cases", json=body, headers={"Origin": origin}).status_code == code


def test_account_commands(capsys):
    users.main(["demo"])
    found = dict(re.findall(r"username: (\S+)\s+password: (\S+)", capsys.readouterr().out))
    assert set(found) == {"officer", "supervisor"}
    c = TestClient(app)
    assert c.post("/api/login", json={"username": "officer", "password": found["officer"]}).status_code == 200
    users.main(["disable", "officer"])
    assert c.get("/api/me").status_code == 401
    assert c.post("/api/login", json={"username": "officer", "password": found["officer"]}).status_code == 401
    with Session() as db:
        with pytest.raises(ValueError):
            auth.save_user(db, "short", "Test", "officer", "short")
        assert "account.disabled" in db.scalars(select(Audit.action)).all()


def test_reassigning_a_case_in_the_database_is_detected(people, case):
    with Session() as db:
        db.execute(text("update cases set owner_id = (select id from users where username = 'other') where id = :c"),
                   {"c": case})
        assert "The case details were changed" in check_integrity(db, case)["problems"]
        db.rollback()
