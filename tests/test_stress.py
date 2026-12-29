import random

import pytest

import stress_test as st
from app import synth
from app.db import Event, Session
from sqlalchemy import select


@pytest.fixture
def world():
    data = synth.generate(5, devices=150)
    with Session() as db:
        case = st.load(db, data["incidents"], data["files"])
        yield st.World(db, case, data, random.Random(5))
        db.rollback()


@pytest.mark.parametrize("scenario", st.SCENARIOS)
def test_scenarios_plant_what_they_describe(world, scenario):
    db, incs = world.db, world.incidents
    save = db.begin_nested()
    devices = st.add_offender(world, scenario)
    times = db.scalars(select(Event.ts).where(Event.device.in_(devices))).all()
    # Incidents where one offender device used the tower nearest to the scene during the crime.
    nearest = {i.id: {min((t for t in world.towers if t.cell_id.split("-")[1] == n), key=lambda t: synth.dist_m(
        (t.lat, t.lon), (i.lat, i.lon))).id for n in "123"} for i in incs}
    hits = max(sum(db.scalar(select(Event.id).where(
        Event.device == d, Event.ts.between(i.start, i.start + 1800), Event.tower_id.in_(nearest[i.id])).limit(1))
        is not None for i in incs) for d in devices)
    after = [t for t in times if t > incs[-1].end + 86400]
    everyone = db.scalars(select(Event.ts).where(Event.case_id == world.case.id)).all()
    save.rollback()
    assert hits == {"two_of_three": 2, "sim_swap": 1, "phone_swap": 1, "both_swapped": 1, "phone_at_home": 0}.get(scenario, 3)
    assert bool(after) == (scenario not in ("goes_inactive", "burner", "tower_dump"))
    assert len(devices) == (3 if "swap" in scenario else 1)
    if scenario == "burner":
        assert len(times) == 9
    if scenario == "tower_dump":
        assert all(any(i.start - 7200 <= t <= i.end + 7200 for i in incs) for t in everyone)


def test_blind_case_folder(tmp_path, capsys):
    folder = tmp_path / "case"
    st.write_template(folder, devices=100)
    with pytest.raises(SystemExit):
        st.score_folder(folder)
    imsi, imei, iccid = synth.generate(9000, devices=100)["truth"]["target"][0]
    assert imsi not in (folder / "devices.csv").read_text()
    rows = [x for x in synth.generate(9000, devices=100)["files"]["devices"].decode().splitlines(True) if x.startswith(imsi)]
    with open(folder / "devices.csv", "a") as f:
        f.writelines(rows)
    (folder / "truth.csv").write_text(f"imsi,imei\n{imsi},{imei}\n")
    st.score_folder(folder)
    assert "offender rank: 1" in capsys.readouterr().out
