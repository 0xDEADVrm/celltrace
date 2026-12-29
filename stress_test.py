"""Harder synthetic cases for the ranking.

    python stress_test.py [cases] [--devices N] [--first-seed N]
    python stress_test.py --template FOLDER     write a population with no offender
    python stress_test.py --case FOLDER         score a case that someone else designed

Unlike evaluate.py, every case here has innocent devices that stop being used,
visit incident areas by chance or respond to every incident. The amounts are
guesses, not measurements. Do not tune the score on the seeds you report.
"""
import argparse
import csv
import io
import json
import os
import random
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path

from evaluate import token  # sets a temporary data folder first
from app import scoring, synth
from app.db import Case, Device, Event, Incident, Session, Tower
from app.evidence import ingest
from sqlalchemy import delete, func, insert, or_, select, update

SCENARIOS = {
    "goes_inactive": "Regular phone, stops after the last incident (the easy case)",
    "stays_active": "Regular phone, keeps being used normally afterwards",
    "lives_nearby": "Regular phone, lives at one incident location and stays active",
    "burner": "Phone used only around the incidents",
    "two_of_three": "Stays active, and one incident left no record",
    "sim_swap": "Same phone with a new SIM for each incident",
    "phone_swap": "Same SIM in a new phone for each incident",
    "both_swapped": "New phone and new SIM for each incident (nothing to link)",
    "phone_at_home": "Leaves the phone at home (nothing to find)",
    "tower_dump": "Stays active, but only records within 2 hours of incidents were supplied",
}
METHODS = ("most incidents", "simple rule", "CellTrace score")
BACKGROUND = {"stopped_share": .03, "extra_responders": 2, "chance_at_two": 15, "chance_at_three": 2,
              "sim_changed_share": .03}
HOUR = 3600


def new_token(rnd):
    return "DEV-" + f"{rnd.getrandbits(40):010X}"


class World:
    """One imported population, to which devices can be added directly."""

    def __init__(self, db, case, data, rnd):
        self.db, self.case, self.rnd = db, case, rnd
        self.incidents = scoring.incidents(db, case.id)
        self.towers = db.scalars(select(Tower).where(Tower.case_id == case.id)).all()
        self.lo, self.hi = db.execute(select(func.min(Event.ts), func.max(Event.ts))
                                      .where(Event.case_id == case.id)).one()
        self.day0 = int(synth.START.timestamp())
        self.evidence = db.scalar(select(Event.evidence_id).where(Event.case_id == case.id).limit(1))

    def place(self):
        t = self.rnd.choice(self.towers)
        return t.lat + self.rnd.uniform(-.008, .008), t.lon + self.rnd.uniform(-.008, .008)

    def add(self, device, net, visits):
        """visits: (timestamp, place). Each is recorded on the nearest tower of the network."""
        mine = [t for t in self.towers if t.cell_id.split("-")[1] == str(net)]
        rows = [dict(case_id=self.case.id, evidence_id=self.evidence, row_no=0, device=device, ts=int(ts),
                     kind="data", tower_id=min(mine, key=lambda t: synth.dist_m((t.lat, t.lon), p)).id)
                for ts, p in visits if self.lo <= ts <= self.hi]
        if rows:
            self.db.execute(insert(Event), rows)

    def identify(self, device, phone, sim):
        self.db.execute(insert(Device), [dict(case_id=self.case.id, token=device, imsi="", imei="", iccid="",
                                              phone=phone, sim=sim)])

    def life(self, home, stop=None):
        work, out = self.place(), []
        for day in range((self.hi - self.day0) // 86400 + 1):
            for hour, p in ((7.5, home), (10, work), (13, work), (17.5, work), (20.5, home), (22.3, home)):
                ts = self.day0 + day * 86400 + (hour + self.rnd.gauss(0, .5)) * HOUR
                if self.rnd.random() > .12 and (stop is None or ts < stop):
                    out.append((ts, p))
        return out

    def at(self, incident, count=2):
        return [(incident.start + self.rnd.randrange(0, 1800), (incident.lat, incident.lon)) for _ in range(count)]

    def without_incidents(self, visits):
        return [v for v in visits if not any(i.start - 1.25 * HOUR < v[0] < i.end + 1.25 * HOUR
                                             for i in self.incidents)]


def add_background(w):
    ordinary = w.db.scalars(select(Event.device).where(Event.case_id == w.case.id).distinct()
                            .order_by(Event.device)).all()
    w.rnd.shuffle(ordinary)
    stopped = int(len(ordinary) * BACKGROUND["stopped_share"])
    for d in ordinary[:stopped]:
        w.db.execute(delete(Event).where(Event.case_id == w.case.id, Event.device == d,
                                         Event.ts > w.rnd.randrange(w.lo + 86400, w.hi)))
    rest = iter(ordinary[stopped:])
    for _ in range(int(len(ordinary) * BACKGROUND["sim_changed_share"])):  # innocent people change SIMs too
        old, new = next(rest), new_token(w.rnd)
        w.identify(new, w.db.scalar(select(Device.phone).where(Device.case_id == w.case.id, Device.token == old)), new)
        w.db.execute(update(Event).where(Event.case_id == w.case.id, Event.device == old,
                                         Event.ts > w.rnd.randrange(w.lo + 86400, w.hi)).values(device=new))
    for _ in range(BACKGROUND["chance_at_two"]):
        d = next(rest)
        w.add(d, w.rnd.randint(1, 3), [v for i in w.rnd.sample(w.incidents, 2) for v in w.at(i, 1)])
    for _ in range(BACKGROUND["chance_at_three"]):
        w.add(next(rest), w.rnd.randint(1, 3), [v for i in w.incidents for v in w.at(i, 1)])
    for _ in range(BACKGROUND["extra_responders"]):
        w.add(new_token(w.rnd), w.rnd.randint(1, 3), w.without_incidents(w.life(w.place())) + [
            (i.end + w.rnd.randrange(300, 1500), (i.lat, i.lon)) for i in w.incidents])


def add_offender(w, scenario):
    """Returns the device codes that belong to the offender."""
    rnd, incs, net, dev = w.rnd, w.incidents, w.rnd.randint(1, 3), new_token(w.rnd)
    crimes = [v for i in incs for v in w.at(i)]
    home = (incs[0].lat, incs[0].lon) if scenario == "lives_nearby" else w.place()
    stop = incs[-1].end + rnd.randrange(600, 7200) if scenario == "goes_inactive" else None
    if scenario == "phone_at_home":
        w.add(dev, net, w.life(home) + [(i.start + 900, home) for i in incs])
    elif scenario == "burner":
        near = [(i.start - rnd.randrange(600, 5400), w.place()) for i in incs]
        w.add(dev, net, crimes + near)
    elif scenario in ("sim_swap", "phone_swap", "both_swapped"):
        devices = [new_token(rnd) for _ in incs]
        for d in devices:
            w.identify(d, dev if scenario == "sim_swap" else d, dev if scenario == "phone_swap" else d)
        usual = w.without_incidents(w.life(home))
        for n, i in enumerate(incs):
            a, b = (incs[n - 1].end if n else w.lo), (i.end + HOUR if n < 2 else w.hi)
            w.add(devices[n], net, w.at(i) + [v for v in usual if a < v[0] <= b])
        return devices
    else:
        if scenario == "two_of_three":
            missing = rnd.choice(incs)
            crimes = [v for i in incs if i is not missing for v in w.at(i)]
        w.add(dev, net, w.without_incidents(w.life(home, stop)) + crimes)
    if scenario == "tower_dump":
        near = [Event.ts.between(i.start - 2 * HOUR, i.end + 2 * HOUR) for i in incs]
        w.db.execute(delete(Event).where(Event.case_id == w.case.id, ~or_(*near)))
    return [dev]


def rankings(db, case_id):
    towers = scoring.incident_towers(db, case_id, 300)
    near = scoring.co_located(db, case_id, towers, 30)
    found = near["candidates"]
    if not found:
        return 0, [[], [], []]
    quiet = scoring.silence(db, case_id, near)
    base = scoring.baseline(db, case_id, towers, near, 30)
    return len(found), [
        sorted(found, key=lambda d: (-len(found[d]), d)),
        sorted(found, key=lambda d: (not quiet[d]["silent"], -len(found[d]), d)),
        [x["device"] for x in scoring.rank(db, case_id, near, base, quiet, len(found))]]


def best_rank(order, devices):
    return min((order.index(d) + 1 for d in devices if d in order), default=None)


def load(db, incidents, files):
    case = Case(title="stress", officer="test", auth_ref="SYNTHETIC", synthetic=True)
    db.add(case)
    db.flush()
    db.add_all(Incident(case_id=case.id, **i) for i in incidents)
    for kind in ("towers", "devices"):
        ingest(db, case, kind, kind, files[kind], "synthetic", True, "test")
    return case


def run(job):
    seed, devices = job
    data, out = synth.generate(seed, devices=devices), {}
    with Session() as db:
        case = load(db, data["incidents"], data["files"])
        # Remove the easy offender. The other planted innocents stay.
        db.execute(delete(Event).where(Event.case_id == case.id, Event.device == token(data["truth"]["target"][0])))
        w = World(db, case, data, random.Random(seed))
        add_background(w)
        for scenario in SCENARIOS:
            w.rnd = random.Random(f"{seed}-{scenario}")
            save = db.begin_nested()
            offender = add_offender(w, scenario)
            count, orders = rankings(db, case.id)
            out[scenario] = count, [best_rank(o, offender) for o in orders]
            save.rollback()
        db.rollback()
    return out


def report(results):
    n = len(results)
    print(f"{'Offender':15}{'devices near 2+':>16}{'offender in list':>18}   first / top five / top ten of {n} cases")
    print(f"{'':15}{'incidents, mean':>16}{'':>18}   " + "".join(f"{m:>18}" for m in METHODS + ("chance",)))
    for s in SCENARIOS:
        rows = [r[s] for r in results]
        listed = sum(r[1][0] is not None for r in rows)
        cells = [f"{sum(r[1][i] == 1 for r in rows)} / {sum((r[1][i] or 99) <= 5 for r in rows)}"
                 f" / {sum((r[1][i] or 99) <= 10 for r in rows)}"
                 for i in range(len(METHODS))]
        luck = [[min(1, k / r[0]) for k in (1, 5, 10)] for r in rows if r[1][0] is not None]
        cells.append(" / ".join(f"{sum(x[k] for x in luck):.0f}" for k in range(3)))
        print(f"{s:15}{sum(r[0] for r in rows) / n:>16.1f}{f'{listed}/{n}':>18}   " + "".join(f"{c:>18}" for c in cells))


def write_template(folder, seed=9000, devices=2000):
    folder.mkdir(parents=True, exist_ok=False)
    data = synth.generate(seed, devices=devices)
    target = data["truth"]["target"][0][0].encode()
    lines = data["files"]["devices"].splitlines(keepends=True)
    (folder / "devices.csv").write_bytes(b"".join(x for x in lines if not x.startswith(target + b",")))
    (folder / "towers.csv").write_bytes(data["files"]["towers"])
    (folder / "incidents.json").write_text(json.dumps(data["incidents"], indent=1))
    (folder / "truth.csv").write_text("imsi,imei\n")
    print(f"Wrote {folder}. Add the offender's rows to devices.csv and their identifiers to truth.csv.")


def score_folder(folder):
    truth = [(r["imsi"], r["imei"]) for r in csv.DictReader(io.StringIO((folder / "truth.csv").read_text()))]
    if not truth:
        raise SystemExit("truth.csv has no offender")
    with Session() as db:
        case = load(db, json.loads((folder / "incidents.json").read_text()),
                    {k: (folder / f"{k}.csv").read_bytes() for k in ("towers", "devices")})
        count, orders = rankings(db, case.id)
        db.rollback()
    print(f"{count} devices near two or more incidents")
    for name, order in zip(METHODS, orders):
        print(f"{name:18}offender rank: {best_rank(order, [token(t) for t in truth]) or 'not in the list'}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cases", nargs="?", type=int, default=30)
    p.add_argument("--devices", type=int, default=2000)
    p.add_argument("--first-seed", type=int, default=1000)
    p.add_argument("--template", type=Path)
    p.add_argument("--case", type=Path)
    a = p.parse_args()
    if a.template:
        write_template(a.template)
    elif a.case:
        score_folder(a.case)
    else:
        with ProcessPoolExecutor(min(8, os.cpu_count() or 1), mp_context=get_context("spawn")) as pool:
            report(list(pool.map(run, [(s, a.devices) for s in range(a.first_seed, a.first_seed + a.cases)])))
