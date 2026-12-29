"""Synthetic case generator.

Identifiers use the reserved test network code MCC 001, so they cannot match a
real subscriber. The planted answer is returned separately and is only used by
evaluate.py and the tests; the application never stores or reads it.
"""
import csv
import io
import math
import random
from datetime import datetime, timedelta

from .evidence import IST

CENTRE = (13.0600, 80.2300)
START = datetime(2026, 11, 2, tzinfo=IST)
OPERATORS = {1: "DemoNet A", 2: "DemoNet B", 3: "DemoNet C"}
CHANNELS = [("LTE", 1300), ("LTE", 38950), ("LTE", 3500), ("LTE", 100), ("NR", 632000), ("GSM", 60)]


def dist_m(a, b):
    dy = (a[0] - b[0]) * 111320
    dx = (a[1] - b[1]) * 111320 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(dx, dy)


def _csv(header, rows):
    f = io.StringIO()
    w = csv.writer(f, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return f.getvalue().encode()


def generate(seed=7, devices=2000, days=14):
    rnd = random.Random(seed)

    def place(km=9):
        r, t = km * math.sqrt(rnd.random()), rnd.random() * 2 * math.pi
        return CENTRE[0] + r * math.sin(t) / 111.32, CENTRE[1] + r * math.cos(t) / 108.4

    towers = []
    for net in OPERATORS:
        for i in range(-4, 5):
            for j in range(-4, 5):
                lat = CENTRE[0] + (i * 2.3 + rnd.uniform(-.6, .6)) / 111.32
                lon = CENTRE[1] + (j * 2.3 + rnd.uniform(-.6, .6)) / 108.4
                radio, ch = rnd.choice(CHANNELS)
                towers.append(dict(radio=radio, net=net, cell=1000 * net + len(towers), lat=round(lat, 6),
                                   lon=round(lon, 6), range=rnd.randrange(900, 1900, 50),
                                   channel=ch if rnd.random() < .7 else ""))
    by_net = {n: [t for t in towers if t["net"] == n] for n in OPERATORS}
    cid = lambda t: f"1-{t['net']}-100-{t['cell']}"  # MCC 001 normalises to 1
    cache = {}

    def tower_at(net, p):
        if (net, p) not in cache:
            cache[net, p] = min(by_net[net], key=lambda t: dist_m((t["lat"], t["lon"]), p))
        return cache[net, p]

    spots = []
    while len(spots) < 3:
        p = place(8)
        if all(dist_m(p, s) > 5500 for s in spots):
            spots.append(p)
    incidents = []
    for i, (p, day) in enumerate(zip(spots, (4, 7, 9))):
        s = START + timedelta(days=day, hours=rnd.choice([20, 21, 22]), minutes=rnd.randrange(0, 50, 5))
        incidents.append(dict(label=f"Incident {chr(65 + i)}: ATM card-skimming cash-out", lat=round(p[0], 6),
                              lon=round(p[1], 6), start=int(s.timestamp()), end=int(s.timestamp()) + 1800))
    t0, t_end = int(START.timestamp()), int(START.timestamp()) + days * 86400
    leisure = [place() for _ in range(60)] + spots

    events, truth = [], {}
    HOURS = [(7.5, "home"), (10, "work"), (13, "work"), (17.5, "work"), (20.5, "eve"), (22.3, "home")]
    roles = ["target", "rider", "rider", "responder", "lost_phone", "resident"]
    for d in range(devices):
        role = roles[d] if d < len(roles) else "ordinary"
        net = 1 + rnd.randrange(3)
        ident = (f"0010{net}{rnd.randrange(10**10):010d}", f"0010170{rnd.randrange(10**8):08d}",
                 f"8900{net}{rnd.randrange(10**14):014d}")
        if role != "ordinary":
            truth[role] = truth.get(role, []) + [ident]
        home, work = place(), place()
        if role == "resident":
            home = spots[0]
        stop = t_end
        if role == "target":
            stop = incidents[2]["end"] + rnd.randrange(600, 7200)
        elif role == "lost_phone":
            stop = incidents[2]["end"] + rnd.randrange(3600, 40000)
        mine = []

        def seen(ts, p, kind=None):
            if t0 <= ts < stop:
                mine.append((int(ts), cid(tower_at(net, p)), kind or rnd.choice(["data", "data", "call", "sms"])))

        for day in range(days):
            base = t0 + day * 86400
            for hour, where in HOURS:
                if rnd.random() < .12:
                    continue
                p = home if where == "home" else work if where == "work" else (
                    rnd.choice(leisure) if rnd.random() < .3 else home)
                seen(base + (hour + rnd.gauss(0, .5)) * 3600, p)
            if role == "rider":  # passes through the incident areas on most nights
                for s in spots:
                    if rnd.random() < .75:
                        seen(base + rnd.uniform(20, 23.4) * 3600, s)
        for n, inc in enumerate(incidents):
            near = lambda ts: abs(ts - (inc["start"] + 900)) < 4500
            if role == "target":
                mine = [e for e in mine if not near(e[0])]
                if n != 1 or rnd.random() < .8:  # sometimes no record exists for one incident
                    seen(inc["start"] + rnd.randrange(0, 900), spots[n], "data")
                    seen(inc["start"] + rnd.randrange(900, 1800), spots[n], "call")
            elif role == "responder":  # police or ambulance arriving afterwards
                mine = [e for e in mine if not near(e[0])]
                seen(inc["end"] + rnd.randrange(300, 1500), spots[n], "call")
            elif role == "lost_phone" and n == 2:
                seen(inc["start"] + 600, spots[n], "data")
        events += [(ts, *ident, c, k) for ts, c, k in mine]
    events.sort()

    signals = []
    for t in rnd.sample(towers, 24):
        base = rnd.uniform(-102, -84)
        for h in range(0, days * 24, 3):
            load = math.sin((h % 24 - 9) / 24 * 2 * math.pi)
            rsrp = base - 3 * load + rnd.gauss(0, 1.6)
            signals.append((cid(t), datetime.fromtimestamp(t0 + h * 3600, IST).isoformat(), round(rsrp, 1),
                            round(-10 - 2 * load + rnd.gauss(0, .7), 1), round(14 - 5 * load + rnd.gauss(0, 1.5), 1)))
    files = {
        "towers": _csv(["radio", "mcc", "net", "area", "cell", "unit", "lon", "lat", "range", "samples",
                        "operator", "channel"],
                       [(t["radio"], "001", t["net"], 100, t["cell"], 0, t["lon"], t["lat"], t["range"], 50,
                         OPERATORS[t["net"]], t["channel"]) for t in towers]),
        "devices": _csv(["imsi", "imei", "iccid", "timestamp", "cell_id", "event"],
                        [(a, b, c, datetime.fromtimestamp(ts, IST).isoformat(), tw, k)
                         for ts, a, b, c, tw, k in events]),
        "signals": _csv(["cell_id", "timestamp", "rsrp", "rsrq", "sinr"], signals),
    }
    return {"incidents": incidents, "files": files, "truth": truth}
