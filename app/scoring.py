"""Deterministic lead scoring. No language model touches these numbers.

The score is a triage priority from 0 to 100. It is NOT a probability of
involvement, and it says nothing about who was holding the device.
"""
import math
from collections import defaultdict

from sqlalchemy import func, select

from .db import Event, Incident, Tower
from .evidence import ist
from .synth import dist_m

WEIGHTS = {"coincidence": 50, "unusual": 35, "silence": 15}
DAY = 86400


def incidents(db, case_id):
    return db.scalars(select(Incident).where(Incident.case_id == case_id).order_by(Incident.start)).all()


def incident_towers(db, case_id, radius_m):
    """Towers whose estimated coverage reaches within radius_m of each incident."""
    towers = db.scalars(select(Tower).where(Tower.case_id == case_id)).all()
    return {str(i.id): [t.id for t in towers if dist_m((t.lat, t.lon), (i.lat, i.lon)) <= t.range_m + radius_m]
            for i in incidents(db, case_id)}


def co_located(db, case_id, towers, window_min):
    """Devices seen in the time window at two or more incidents."""
    hits = defaultdict(lambda: defaultdict(list))
    counts = {}
    for i in incidents(db, case_id):
        rows = db.execute(select(Event.id, Event.device).where(
            Event.case_id == case_id, Event.tower_id.in_(towers[str(i.id)]),
            Event.ts.between(i.start - window_min * 60, i.end + window_min * 60))).all()
        for eid, dev in rows:
            hits[dev][str(i.id)].append(eid)
        counts[str(i.id)] = len({d for _, d in rows})
    return {"devices_per_incident": counts,
            "candidates": {d: dict(h) for d, h in sorted(hits.items()) if len(h) >= 2}}


def _span(db, case_id):
    return db.execute(select(func.min(Event.ts), func.max(Event.ts)).where(Event.case_id == case_id)).one()


def baseline(db, case_id, towers, candidates, window_min):
    """On how many OTHER days was the device in the same area at the same time?"""
    lo, hi = _span(db, case_id)
    out = {d: {} for d in candidates}
    for i in incidents(db, case_id):
        key, a, b = str(i.id), i.start - window_min * 60, i.end + window_min * 60
        shifts = [k for k in range(-60, 61) if k and a + k * DAY >= lo and b + k * DAY <= hi]
        wanted = [d for d in candidates if key in candidates[d]]
        days = defaultdict(set)
        if wanted:
            for dev, ts in db.execute(select(Event.device, Event.ts).where(
                    Event.case_id == case_id, Event.tower_id.in_(towers[key]), Event.device.in_(wanted))):
                k = round((ts - (a + b) / 2) / DAY)
                if k in shifts and a + k * DAY <= ts <= b + k * DAY:
                    days[dev].add(k)
        for d in wanted:
            out[d][key] = {"other_days_present": len(days[d]), "days_compared": len(shifts)}
    return out


def silence(db, case_id, candidates, quiet_hours=72):
    """Regularly active devices with no records after the last incident."""
    lo, hi = _span(db, case_id)
    last_end = max(i.end for i in incidents(db, case_id))
    out = {}
    for d in candidates:
        ts = db.scalars(select(Event.ts).where(Event.case_id == case_id, Event.device == d)).all()
        last = max(ts)
        before = {(t - lo) // DAY for t in ts if t <= last_end}
        regular = len(before) >= .8 * max(1, math.ceil((last_end - lo) / DAY))
        out[d] = {"last_seen": last, "records_end": hi, "regular_before": regular,
                  "silent": regular and last <= last_end + DAY and hi - last >= quiet_hours * 3600}
    return out


def rank(db, case_id, candidates, base, quiet, limit):
    """base / quiet are None when the officer rejected that step."""
    incs = {str(i.id): i for i in incidents(db, case_id)}
    leads = []
    for d, hits in candidates.items():
        names = [incs[k].label.split(":")[0] for k in hits]
        parts = {"coincidence": round(WEIGHTS["coincidence"] * len(hits) / len(incs), 1),
                 "unusual": 0.0, "silence": 0.0}
        reasons = [f"Records place the device in the area of {len(hits)} of {len(incs)} incidents "
                   f"({', '.join(names)})"]
        counter = []
        if len(hits) < len(incs):
            counter.append("No matching record at " + ", ".join(
                i.label.split(":")[0] for k, i in incs.items() if k not in hits))
        if base is None:
            counter.append("Routine-presence check was not run, so this may be normal movement")
        else:
            surprise = 0
            for k, b in base[d].items():
                p = (b["other_days_present"] + .5) / (b["days_compared"] + 1)
                best = -math.log10(.5 / (b["days_compared"] + 1))
                surprise += max(0, -math.log10(p)) / best if best > 0 else 0
                text = (f"{incs[k].label.split(':')[0]}: present at that time of day on "
                        f"{b['other_days_present']} of {b['days_compared']} other days")
                if b["days_compared"] < 5:
                    counter.append(f"{text}; too few days to judge what is normal")
                elif b["other_days_present"] <= .15 * b["days_compared"]:
                    reasons.append(text)
                else:
                    counter.append(text + ", which suggests routine presence")
            parts["unusual"] = round(WEIGHTS["unusual"] * surprise / len(hits), 1)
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
