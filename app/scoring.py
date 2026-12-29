"""Deterministic lead scoring. No language model touches these numbers.

The score is a triage priority from 0 to 100. It is NOT a probability of
involvement, and it says nothing about who was holding the device.
"""
import math
from collections import defaultdict

from sqlalchemy import func, select

from .db import Device, Event, Incident, Tower
from .evidence import ist
from .synth import dist_m

WEIGHTS = {"coincidence": 70, "unusual": 20, "silence": 10}
# How much of an incident counts, by what the records show for it.
CREDIT = {"during": 1.0, "around": .8, "no record": .25, "elsewhere": 0.0}
MAX_LINKED = 5  # an IMEI or SIM shared by more devices is probably copied or invalid
NEAREST_M = 3000
DAY = 86400


def incidents(db, case_id):
    return db.scalars(select(Incident).where(Incident.case_id == case_id).order_by(Incident.start)).all()


def incident_towers(db, case_id, radius_m):
    """Towers that could have served each incident.

    Estimated coverage is often too small, so the nearest tower of each operator
    is always included if it is reasonably close.
    """
    towers = db.scalars(select(Tower).where(Tower.case_id == case_id)).all()
    out = {}
    for i in incidents(db, case_id):
        far = {t.id: dist_m((t.lat, t.lon), (i.lat, i.lon)) for t in towers}
        near = {}
        for t in towers:
            if far[t.id] <= NEAREST_M and far[t.id] < far.get(near.get(t.operator), math.inf):
                near[t.operator] = t.id
        out[str(i.id)] = [t.id for t in towers if far[t.id] <= t.range_m + radius_m or near.get(t.operator) == t.id]
    return out


def links(db, case_id):
    """Device codes that share a handset or a SIM: {main code: [all codes]}, main code first."""
    rows = db.execute(select(Device.token, Device.phone, Device.sim).where(Device.case_id == case_id)
                      .order_by(Device.id)).all()
    shared, parent = defaultdict(list), {}
    for token, phone, sim in rows:
        for key in filter(None, (phone, sim)):
            shared[key].append(token)

    def root(t):
        while parent.get(t, t) != t:
            t = parent[t]
        return t

    order = {token: n for n, (token, _, _) in enumerate(rows)}
    for tokens in shared.values():
        if 1 < len(tokens) <= MAX_LINKED:
            for other in tokens[1:]:
                a, b = sorted((root(tokens[0]), root(other)), key=order.get)
                parent[b] = a
    out = defaultdict(list)
    for token in sorted(parent, key=order.get):
        out[root(token)].append(token)
    return {main: [main] + [t for t in codes if t != main] for main, codes in out.items()}


def main_codes(linked):
    return {code: main for main, codes in linked.items() for code in codes}


def co_located(db, case_id, towers, window_min):
    """Devices recorded near two or more incidents, after joining linked codes."""
    linked = links(db, case_id)
    main = main_codes(linked)
    hits, during, counts = defaultdict(lambda: defaultdict(list)), defaultdict(set), {}
    incs = incidents(db, case_id)
    for i in incs:
        rows = db.execute(select(Event.id, Event.device, Event.ts).where(
            Event.case_id == case_id, Event.tower_id.in_(towers[str(i.id)]),
            Event.ts.between(i.start - window_min * 60, i.end + window_min * 60))).all()
        for eid, dev, ts in rows:
            dev = main.get(dev, dev)
            hits[dev][str(i.id)].append(eid)
            if i.start <= ts <= i.end:
                during[dev].add(str(i.id))
        counts[str(i.id)] = len({main.get(d, d) for _, d, _ in rows})
    found = {d: dict(h) for d, h in sorted(hits.items()) if len(h) >= 2}
    # For an incident without a match: was the device recorded somewhere else at that time?
    codes = [c for d in found for c in linked.get(d, [d])]
    shows = {d: {k: "during" if k in during[d] else "around" for k in h} for d, h in found.items()}
    for i in incs:
        away = {main.get(d, d) for d in db.scalars(select(Event.device).where(
            Event.case_id == case_id, Event.device.in_(codes), Event.ts.between(i.start - 600, i.end + 600)))}
        for d in found:
            shows[d].setdefault(str(i.id), "elsewhere" if d in away else "no record")
    return {"devices_per_incident": counts, "candidates": found, "shows": shows,
            "linked": {d: linked[d] for d in found if d in linked}}


def _span(db, case_id):
    return db.execute(select(func.min(Event.ts), func.max(Event.ts)).where(Event.case_id == case_id)).one()


def baseline(db, case_id, towers, near, window_min):
    """On how many OTHER days was the device in the same area at the same time?

    Only days for which records were supplied count. A tower dump covers little
    more than the incidents, so for it the honest answer is "not known".
    """
    found, main = near["candidates"], main_codes(near["linked"])
    out = {d: {} for d in found}
    for i in incidents(db, case_id):
        key, a, width = str(i.id), i.start - window_min * 60, i.end - i.start + 2 * window_min * 60
        lo = _span(db, case_id)[0]
        first = a - ((a - lo) // DAY + 1) * DAY  # an earlier start of the same daily window
        offset = Event.ts - first
        day = offset - offset % DAY  # seconds from the first window to the start of this record's window
        supplied = {n // DAY: c for n, c in db.execute(select(day, func.count()).where(
            Event.case_id == case_id, offset >= 0, offset % DAY <= width).group_by(day))}
        own = (a - first) // DAY
        days = {n for n, c in supplied.items() if n != own and c >= .2 * supplied.get(own, 0)}
        wanted = [d for d in found if key in found[d]]
        codes = [c for d in wanted for c in near["linked"].get(d, [d])]
        present = defaultdict(set)
        if wanted:
            for dev, ts in db.execute(select(Event.device, Event.ts).where(
                    Event.case_id == case_id, Event.tower_id.in_(towers[key]), Event.device.in_(codes))):
                n, rest = divmod(ts - first, DAY)
                if n in days and rest <= width:
                    present[main.get(dev, dev)].add(n)
        for d in wanted:
            out[d][key] = {"other_days_present": len(present[d]), "days_compared": len(days)}
    return out


def silence(db, case_id, near, quiet_hours=72):
    """Regularly active devices with no records after the last incident."""
    lo, hi = _span(db, case_id)
    last_end = max(i.end for i in incidents(db, case_id))
    out = {}
    for d in near["candidates"]:
        ts = db.scalars(select(Event.ts).where(
            Event.case_id == case_id, Event.device.in_(near["linked"].get(d, [d])))).all()
        last = max(ts)
        before = {(t - lo) // DAY for t in ts if t <= last_end}
        regular = len(before) >= .8 * max(1, math.ceil((last_end - lo) / DAY))
        out[d] = {"last_seen": last, "records_end": hi, "regular_before": regular,
                  "silent": regular and last <= last_end + DAY and hi - last >= quiet_hours * 3600}
    return out


def rank(db, case_id, near, base, quiet, limit, skip=()):
    """base / quiet are None when the officer rejected that step."""
    incs = {str(i.id): i for i in incidents(db, case_id)}
    name = {k: i.label.split(":")[0] for k, i in incs.items()}
    leads = []
    for d, hits in near["candidates"].items():
        if d in skip:
            continue
        shows, codes = near["shows"][d], near["linked"].get(d, [])
        credit = sum(CREDIT[s] for s in shows.values()) / len(incs)
        parts = {"coincidence": round(WEIGHTS["coincidence"] * credit, 1), "unusual": 0.0, "silence": 0.0}
        reasons = [f"Records place the device in the area of {len(hits)} of {len(incs)} incidents "
                   f"({', '.join(name[k] for k in hits)})"]
        counter = []
        if codes:
            reasons.append(f"Joined from {len(codes)} device codes that share a phone or SIM: {', '.join(codes)}")
            counter.append("Phone identifiers can be copied, so confirm that the joined codes are one device")
        around = [name[k] for k in incs if shows[k] == "around"]
        if around:
            counter.append(f"{', '.join(around)}: recorded only before or after the incident, "
                           "as a responder or passer-by would be")
        for k in incs:
            if shows[k] == "elsewhere":
                counter.append(f"{name[k]}: recorded in a different area at that time")
            elif shows[k] == "no record":
                counter.append(f"{name[k]}: no record anywhere at that time, so its location is unknown")
        if base is None:
            counter.append("Routine-presence check was not run, so this may be normal movement")
        else:
            surprise = 0
            for k, b in base[d].items():
                seen, days = b["other_days_present"], b["days_compared"]
                if days < 5:
                    counter.append(f"{name[k]}: records cover only {days} comparable other days, "
                                   "too few to judge what is normal")
                    continue
                surprise += math.log((seen + .5) / (days + 1)) / math.log(.5 / (days + 1))
                text = f"{name[k]}: present at that time of day on {seen} of {days} other days"
                if seen <= .15 * days:
                    reasons.append(text)
                else:
                    counter.append(text + ", which suggests routine presence")
            parts["unusual"] = round(WEIGHTS["unusual"] * max(0, surprise) / len(hits), 1)
        if quiet is None:
            counter.append("Inactivity check was not run")
        elif quiet[d]["silent"]:
            parts["silence"] = float(WEIGHTS["silence"])
            reasons.append(f"Regularly active before, but no records after {ist(quiet[d]['last_seen'])}")
            counter.append("Inactivity can also mean a lost phone, a new SIM, travel or missing records")
        else:
            counter.append(f"No sudden inactivity: last record {ist(quiet[d]['last_seen'])}")
        counter.append("Tower coverage spans hundreds of metres or more, so this does not show presence at the scene")
        leads.append({"device": d, "score": round(sum(parts.values()), 1), "parts": parts,
                      "reasons": reasons, "counter": counter})
    leads.sort(key=lambda x: (-x["score"], x["device"]))
    return leads[:limit]
