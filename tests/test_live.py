import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app import live, opencellid, phone, receiver, synth
from app.db import DATA, Audit, LivePhone, LivePoint, LiveSession, Login, Session, now
from app.evidence import check_integrity
from tests.helpers import signed_in

rx = TestClient(receiver.app)
LTE = {"type": "lte", "registered": True, "asu": 40, "dbm": -91, "level": 3, "ci": 21001, "pci": 7, "tac": 301,
       "mcc": 404, "mnc": 45, "rsrp": -91, "rsrq": -11}


@pytest.fixture(scope="module")
def officer():
    return signed_in("live", "officer")


@pytest.fixture
def case(officer, monkeypatch):
    monkeypatch.setattr(live, "receiver", lambda: {"host": "192.168.1.5", "port": 8443, "pin": "PIN="})
    generate = synth.generate
    monkeypatch.setattr(synth, "generate", lambda: generate(seed=4, devices=60))
    c = officer.post("/api/demo").json()["id"]
    assert officer.post(f"/api/cases/{c}/live/start", json={"minutes": 30}).status_code == 200
    return c


def code(officer, c):
    return officer.post(f"/api/cases/{c}/live/invite").json()["command"].split()[-1]


def join(c, **kw):
    return rx.post("/join", json={"code": c, "name": "Asha", "agreed": True, "gps": True} | kw)


def send(token, **body):
    with Session() as db:  # let tests send faster than a phone may
        db.execute(update(LivePhone).values(last_reading=None))
        db.commit()
    return rx.post("/reading", json=body, headers={"Authorization": "Bearer " + token})


def state(officer, c):
    return officer.get(f"/api/cases/{c}/live").json()


def test_live_reading_reaches_the_map_and_stays_out_of_the_case(officer, case):
    before = officer.get(f"/api/cases/{case}").json()
    t = officer.get(f"/api/cases/{case}/towers").json()[0]
    token = join(code(officer, case)).json()["token"]
    assert send(token, cell_id=t["cell_id"], radio="LTE", rsrp=-90, lat=t["lat"], lon=t["lon"]).status_code == 200
    assert send(token, cell_id=t["cell_id"], radio="LTE", rsrp=-90, lat=t["lat"] + 1, lon=t["lon"]).status_code == 200
    p = state(officer, case)["phones"][0]
    assert p["name"] == "Asha" and p["tower"]["operator"] == t["operator"] and p["last"]["rsrp"] == -90
    assert (p["inside"], p["checked"], len(p["trail"])) == (1, 2, 2)
    assert officer.get(f"/api/cases/{case}").json() == before
    assert officer.post(f"/api/cases/{case}/verify").json()["ok"]
    assert "Asha" not in officer.get(f"/cases/{case}/report").text


def test_nothing_without_agreement_and_codes_work_once(officer, case):
    c = code(officer, case)
    assert join(c, agreed=False).status_code == 403 and state(officer, case)["phones"] == []
    assert join("0" * 16).status_code == 403
    assert join(c).status_code == 200 and join(c).status_code == 403
    late = code(officer, case)
    with Session() as db:
        db.execute(update(LivePhone).where(LivePhone.consented.is_(None)).values(code_expires=now() - 1))
        db.commit()
    assert join(late).status_code == 403
    assert send("wrong").status_code == rx.post("/reading", json={}).status_code == 410


def test_location_is_dropped_unless_the_owner_agreed(officer, case):
    token = join(code(officer, case), gps=False).json()["token"]
    assert send(token, cell_id="404-45-301-21001", radio="LTE", lat=13.0, lon=80.2, imei="356789012345678").status_code == 200
    p = state(officer, case)["phones"][0]
    assert p["last"]["lat"] is None and p["trail"] == [] and p["tower"] is None and "3567890" not in json.dumps(p)


def test_owner_can_stop_and_delete(officer, case):
    token = join(code(officer, case), name="Zyxwvut").json()["token"]
    send(token, lat=13.0, lon=80.2)
    auth = {"Authorization": "Bearer " + token}
    assert rx.post("/leave", json={"delete": True}, headers=auth).status_code == 200
    p = state(officer, case)["phones"][0]
    assert p["stopped"] and p["readings"] == 0 and p["name"] == "Deleted"
    assert send(token, lat=13.0, lon=80.2).status_code == 410
    assert not [f for f in DATA.glob("celltrace.db*") if b"Zyxwvut" in f.read_bytes()]
    with Session() as db:  # the permanent log must not keep the name
        assert "Zyxwvut" not in json.dumps(db.scalars(select(Audit.detail).where(Audit.case_id == case)).all())
        assert not db.scalars(select(Audit).where(Audit.case_id == case, Audit.actor.contains("Zyxwvut"))).all()


@pytest.mark.parametrize("how", ["stop", "time"])
def test_session_end_stops_phones_and_data_is_deleted(officer, case, how):
    token, unused = join(code(officer, case)).json()["token"], code(officer, case)
    send(token, lat=13.0, lon=80.2)
    url = f"/api/cases/{case}/live"
    assert officer.post(url + "/delete").status_code == 409
    if how == "stop":
        assert officer.post(url + "/stop").status_code == 200
    else:
        with Session() as db:
            db.execute(update(LiveSession).where(LiveSession.case_id == case).values(ends=now() - 1))
            db.commit()
    assert send(token, lat=13.0, lon=80.2).status_code == 410 and join(unused).status_code == 403
    assert officer.post(url + "/invite").status_code == 409
    assert state(officer, case)["phones"][0]["readings"] == 1
    if how == "stop":
        assert officer.post(url + "/delete").status_code == 200
    else:
        with Session() as db:
            db.execute(update(LiveSession).where(LiveSession.case_id == case).values(ends=now() - live.KEEP - 1))
            db.commit()
    assert state(officer, case)["session"] is None
    with Session() as db:
        ids = select(LiveSession.id).where(LiveSession.case_id == case)
        assert not db.scalar(select(func.count()).select_from(LivePhone).where(LivePhone.session_id.in_(ids)))
        assert not db.scalar(select(func.count()).select_from(LivePoint).where(
            LivePoint.phone_id.not_in(select(LivePhone.id))))
        assert check_integrity(db, case)["ok"]


def test_receiver_limits(officer, case):
    routes = {r.path for r in receiver.app.routes}
    assert routes == {"/phone.py", "/join", "/reading", "/leave"}
    token = join(code(officer, case)).json()["token"]
    auth = {"Authorization": "Bearer " + token}
    assert send(token, lat=99, lon=0).status_code == 422 and send(token, cell_id="<b>").status_code == 422
    assert rx.post("/join", json={"code": "x", "name": "<img>", "agreed": True, "gps": False}).status_code == 422
    assert rx.post("/reading", content=b"x" * 5000, headers=auth).status_code == 413
    assert rx.post("/reading", content=iter([b"x"]), headers=auth).status_code == 413  # no declared size
    assert send(token).status_code == 200
    assert rx.post("/reading", json={}, headers=auth).status_code == 429
    for _ in range(live.MAX_PHONES - 1):
        code(officer, case)
    assert officer.post(f"/api/cases/{case}/live/invite").status_code == 409


def test_open_live_tab_does_not_keep_the_login_alive(officer, case):
    from app.db import User

    def seen():
        with Session() as db:
            return db.scalar(select(Login.last_seen).join(User, User.id == Login.user_id).where(User.username == "live"))
    with Session() as db:
        db.execute(update(Login).values(last_seen=now() - 600))
        db.commit()
    old = seen()
    state(officer, case)
    assert seen() == old
    officer.get("/api/cases")
    assert seen() > old


@pytest.mark.parametrize("cells,want", [
    ([LTE | {"registered": False, "ci": 1}, LTE], ("404-45-301-21001", "LTE", -91)),
    ([{"type": "nr", "registered": True, "dbm": -95, "nci": 6871947673, "tac": 12, "mcc": "405", "mnc": "054",
       "ss_rsrp": -95, "ss_sinr": 14}], ("405-54-12-6871947673", "NR", -95)),
    ([{"type": "gsm", "registered": True, "dbm": -70, "cid": 5, "lac": 9, "mcc": 404, "mnc": 7}], ("404-7-9-5", "GSM", None)),
    ([{"type": "lte", "registered": True, "dbm": 2147483647}], None), ([], None), (None, None), ({"API_ERROR": "x"}, None)])
def test_phone_reads_only_the_serving_tower(cells, want):
    got = phone.serving_cell(cells)
    assert (got and (got["cell_id"], got["radio"], got["rsrp"])) == (want or {})
    if got:
        receiver.Reading(**got)


def test_phone_script_uses_only_the_standard_library():
    import ast
    import sys
    tree = ast.parse(Path(phone.__file__).read_text())
    used = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert used <= sys.stdlib_module_names and not [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]


@pytest.mark.parametrize("header", [True, False])
def test_opencellid_crop_can_be_imported(officer, tmp_path, header):
    import gzip
    lines = ["LTE,404,45,301,21001,0,80.25,13.06,900,12,1,1500000000,1600000000,0",
             "LTE,404,45,301,21002,0,77.20,28.61,900,12,1,1500000000,1600000000,0", "broken"]
    src, out = tmp_path / "404.csv.gz", tmp_path / "area.csv"
    src.write_bytes(gzip.compress("\n".join([",".join(opencellid.COLUMNS)] * header + lines).encode()))
    opencellid.main([str(src), "--lat", "13.06", "--lon", "80.25", "-o", str(out)])
    c = officer.post("/api/cases", json={"title": "Team test", "auth_ref": "CONSENT"}).json()["id"]
    r = officer.post(f"/api/cases/{c}/evidence", data={"kind": "towers", "source": "OpenCellID"},
                     files={"file": ("area.csv", out.read_bytes())}).json()
    assert (r["rows"], r["skipped"]) == (1, 0)
    assert officer.get(f"/api/cases/{c}/towers").json()[0]["cell_id"] == "404-45-301-21001"
