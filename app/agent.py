"""Investigation agent: plan -> officer approval -> tool run -> logged result.

A step can only run through decide(), one at a time and in order. Every tool is
read-only with respect to evidence.
"""
import re

from sqlalchemy import func, select, update

from . import llm, scoring
from .db import Case, Device, Event, Evidence, Exclusion, Lead, Step, Tower, now
from .evidence import audit, check_integrity, ist, leads_hash, step_hash

RULES = "Rule-based planner"
PLAN = [  # tool, default args, rationale
    ("find_incident_towers", {"radius_m": 300}, "Find towers whose estimated coverage reaches each incident."),
    ("find_co_located", {"window_min": 30}, "Find devices recorded near two or more incidents, joining records that share a phone or SIM."),
    ("check_routine", {}, "Compare with other days, so residents and regular visitors are not treated as unusual."),
    ("check_inactivity", {}, "Check whether any of these devices went quiet after the last incident."),
    ("rank_leads", {"limit": 10}, "Score the devices with fixed rules, and list reasons for and against each."),
    ("link_evidence", {}, "Attach the exact evidence file and row behind every lead."),
    ("draft_report", {}, "Draft a report for the officer to review."),
]
LIMITS = {"radius_m": (0, 3000), "window_min": (5, 180), "limit": (3, 25)}
REQUIRES = {"find_co_located": ["find_incident_towers"], "check_routine": ["find_co_located"],
            "check_inactivity": ["find_co_located"], "rank_leads": ["find_co_located"],
            "link_evidence": ["rank_leads"], "draft_report": ["rank_leads"]}
QUESTIONS = {
    "device_timeline": "Show where and when one device was recorded. Needs a device.",
    "explain_lead": "Explain why a device was ranked, with counter-evidence. Needs a device.",
    "list_leads": "List the current ranked leads.",
    "incident_summary": "Count devices recorded near each incident.",
    "evidence_status": "Check evidence file integrity.",
}
DEVICE = re.compile(r"DEV-[0-9A-F]{10}", re.I)


class Refused(ValueError):
    pass


def _next_run(db, case_id):
    return (db.scalar(select(func.max(Step.run)).where(Step.case_id == case_id)) or 0) + 1


def _llm_plan():
    schema = {"type": "object", "required": ["steps"], "properties": {"steps": {"type": "array", "items": {
        "type": "object", "required": ["tool", "rationale"], "properties": {
            "tool": {"enum": [p[0] for p in PLAN]}, "rationale": {"type": "string"},
            "radius_m": {"type": "integer"}, "window_min": {"type": "integer"}, "limit": {"type": "integer"}}}}}}
    tools = "\n".join(f"- {t} {a}: {r}" for t, a, r in PLAN)
    out = llm.ask("You plan steps for a police officer who must approve each one. Use only these tools, "
                  "in dependency order. Keep each rationale to one sentence.\n" + tools,
                  "Plan an investigation of devices linked to several incidents in this case.", schema)
    try:
        steps, used = [], set()
        for s in out["steps"]:
            tool = s["tool"]
            defaults = next(a for t, a, _ in PLAN if t == tool)
            if tool in used or not set(REQUIRES.get(tool, [])) <= used:
                return None
            used.add(tool)
            args = {k: min(max(int(s.get(k, v)), LIMITS[k][0]), LIMITS[k][1]) for k, v in defaults.items()}
            steps.append((tool, args, str(s["rationale"])[:300]))
        # The fairness check is not optional for the model; only the officer can reject it.
        return steps if {"rank_leads", "check_routine", "link_evidence"} <= used else None
    except (KeyError, TypeError, ValueError, StopIteration):
        return None


def propose_plan(db, case: Case, user):
    if len(scoring.incidents(db, case.id)) < 2:
        raise Refused("Add at least two incidents first")
    if not db.scalar(select(Event.id).where(Event.case_id == case.id).limit(1)):
        raise Refused("Import device records first")
    plan = _llm_plan()
    planner = f"Local model: {llm.MODEL}" if plan else RULES
    run = _next_run(db, case.id)
    for n, (tool, args, why) in enumerate(plan or PLAN, 1):
        db.add(Step(case_id=case.id, run=run, seq=n, planner=planner, tool=tool, args=dict(args), rationale=why))
    audit(db, case.id, "agent", "agent.plan_proposed", run=run, planner=planner,
          tools=[p[0] for p in plan or PLAN], asked_by=user.label)
    return run


def _route(question):
    m = DEVICE.search(question)
    out = llm.ask("Choose the one tool that answers the officer's question.\n" +
                  "\n".join(f"- {k}: {v}" for k, v in QUESTIONS.items()), question[:500],
                  {"type": "object", "required": ["tool"], "properties": {"tool": {"enum": list(QUESTIONS)}}})
    if out and out.get("tool") in QUESTIONS:
        return out["tool"], m, f"Local model: {llm.MODEL}"
    q = question.lower()
    if m:
        tool = "explain_lead" if re.search(r"why|rank|score|reason|explain|suspicious", q) else "device_timeline"
    elif re.search(r"tamper|integrity|hash|evidence|custody|altered", q):
        tool = "evidence_status"
    elif re.search(r"lead|rank|top|priorit|suspicious", q):
        tool = "list_leads"
    elif re.search(r"incident|how many|count|devices", q):
        tool = "incident_summary"
    else:
        raise Refused("I can answer questions about a device (include its DEV- code), the leads, "
                      "the incidents or evidence integrity")
    return tool, m, RULES


def propose_answer(db, case: Case, user, question):
    tool, m, planner = _route(question)
    args = {}
    if tool in ("device_timeline", "explain_lead"):
        if not m:
            raise Refused("Include the device code, for example DEV-0123456789")
        args["device"] = m.group().upper()
    run = _next_run(db, case.id)
    db.add(Step(case_id=case.id, run=run, seq=1, planner=planner, question=question[:500], tool=tool, args=args,
                rationale=QUESTIONS[tool]))
    audit(db, case.id, "agent", "agent.query_proposed", run=run, tool=tool, args=args, question=question[:500],
          asked_by=user.label)


def _done(db, step, tool):
    s = db.scalar(select(Step).where(Step.case_id == step.case_id, Step.run == step.run, Step.tool == tool))
    return s.result if s and s.status == "done" else None


def active_exclusions(db, case_id):
    return {x.device: x for x in db.scalars(select(Exclusion).where(
        Exclusion.case_id == case_id, Exclusion.status == "active").order_by(Exclusion.id))}


def latest_leads(db, case_id):
    """Leads from the newest ranking, without devices that have an approved exclusion."""
    run = db.scalar(select(func.max(Lead.run)).where(Lead.case_id == case_id))
    return db.scalars(select(Lead).where(
        Lead.case_id == case_id, Lead.run == run, Lead.device.not_in(active_exclusions(db, case_id))
    ).order_by(Lead.rank)).all()


def ranking_is_stale(db, case_id):
    """True if exclusions changed after the newest completed ranking."""
    step = db.scalar(select(Step).where(Step.case_id == case_id, Step.tool == "rank_leads", Step.status == "done")
                     .order_by(Step.run.desc()).limit(1))
    return bool(step) and set(step.result.get("excluded", [])) != set(active_exclusions(db, case_id))


def request_exclusion(db, case: Case, user, device, category, reason):
    """Has no effect on the ranking until a supervisor approves it."""
    device = device.strip().upper()
    if not db.scalar(select(Device.id).where(Device.case_id == case.id, Device.token == device)):
        raise Refused(f"{device} does not exist in this case")
    if device in active_exclusions(db, case.id):
        raise Refused(f"{device} is already excluded")
    if db.scalar(select(Exclusion.id).where(Exclusion.case_id == case.id, Exclusion.device == device,
                                            Exclusion.status == "pending")):
        raise Refused(f"A request for {device} is already waiting for a supervisor")
    linked = scoring.links(db, case.id)
    main = scoring.main_codes(linked).get(device, device)
    if main != device:
        raise Refused(f"{device} shares a phone or SIM with {main}. Exclude {main} to cover both")
    row = Exclusion(case_id=case.id, device=device, category=category, reason=reason, created_by=user.label)
    db.add(row)
    db.flush()
    audit(db, case.id, user.label, "exclusion.requested", id=row.id, device=device, category=category, reason=reason,
          linked=linked.get(device, []))


def decide_exclusion(db, case: Case, user, row: Exclusion, approve, note):
    if row.created_by == user.label:
        raise Refused("A different person must decide this request")
    if approve:
        _require_integrity(db, case, "exclusion request")
    # Matching on the status means that only one of two simultaneous decisions can succeed.
    changed = db.execute(update(Exclusion).where(Exclusion.id == row.id, Exclusion.status == "pending").values(
        status="active" if approve else "declined", decided=now(), decided_by=user.label, decision_note=note)).rowcount
    if not changed:
        raise Refused("This request has already been decided")
    audit(db, case.id, user.label, "exclusion.approved" if approve else "exclusion.declined", id=row.id,
          device=row.device, requested_by=row.created_by, note=note)


def restore(db, case: Case, user, row: Exclusion, reason):
    """Needs one person only, because it puts a device back in view."""
    changed = db.execute(update(Exclusion).where(Exclusion.id == row.id, Exclusion.status == "active").values(
        status="restored", restored=now(), restored_by=user.label, restore_reason=reason)).rowcount
    if not changed:
        raise Refused(f"{row.device} is not excluded")
    audit(db, case.id, user.label, "device.restored", id=row.id, device=row.device, reason=reason)


def _require_integrity(db, case, blocked):
    if problems := check_integrity(db, case.id)["problems"]:
        db.rollback()  # nothing is decided
        audit(db, case.id, "system", "integrity.failed", problems=problems, blocked=blocked)
        db.commit()
        raise Refused("Blocked. " + ". ".join(problems))


def _sources(db, event_ids):
    rows = db.execute(select(Event, Tower).join(Tower, Tower.id == Event.tower_id)
                      .where(Event.id.in_(event_ids)).order_by(Event.ts)).all()
    return [{"ref": f"E{e.evidence_id}:row {e.row_no}", "ts": e.ts, "time": ist(e.ts), "event": e.kind,
             "cell_id": t.cell_id, "lat": t.lat, "lon": t.lon, "range_m": t.range_m} for e, t in rows]


def _narrative(db, case, leads):
    facts = [{"device": x.device, "score": x.score, "for": x.reasons, "against": x.counter} for x in leads[:3]]
    out = llm.ask("Write a neutral 4-sentence summary for a police report using only the facts given. Never say a "
                  "person is guilty or a suspect. Mention counter-evidence.", str(facts),
                  {"type": "object", "required": ["summary"], "properties": {"summary": {"type": "string"}}})
    text = out.get("summary") if out else None
    if isinstance(text, str) and text.strip():
        known = {x.device for x in leads}
        numbers = set(re.findall(r"\d+(?:\.\d+)?", str(facts)))
        body = DEVICE.sub("", text)
        clean = not re.search(r"guilt|suspect|culprit|criminal|offender|perpetrator", text, re.I)
        # Any device or number that is not in the facts means the text cannot be trusted.
        if clean and {d.upper() for d in DEVICE.findall(text)} <= known \
                and set(re.findall(r"\d+(?:\.\d+)?", body)) <= numbers:
            return text.strip()[:2000], f"Local model: {llm.MODEL}"
    if not leads:
        return "No device was recorded near two or more incidents in the chosen window.", RULES
    top = leads[0]
    return (f"{len(leads)} device leads were shortlisted for review. The person responsible may not be among them. "
            f"The first lead to review is {top.device} with a "
            f"triage score of {top.score:g} out of 100. {'. '.join(top.reasons)}. Points against: "
            f"{'. '.join(top.counter)}. These leads need independent corroboration before any action."), RULES


def _execute(db, case, step):
    a, tool = step.args, step.tool
    if tool == "find_incident_towers":
        towers = scoring.incident_towers(db, case.id, a["radius_m"])
        return {"towers": towers, "summary": f"{sum(map(len, towers.values()))} tower matches across "
                                             f"{len(towers)} incidents"}
    if tool in ("find_co_located", "check_routine", "check_inactivity", "rank_leads"):
        towers = _done(db, step, "find_incident_towers")["towers"]
        if tool == "find_co_located":
            r = scoring.co_located(db, case.id, towers, a["window_min"])
            seen = ", ".join(map(str, r["devices_per_incident"].values()))
            return r | {"summary": f"Devices near each incident: {seen}. "
                                   f"{len(r['candidates'])} were near two or more"}
        near = _done(db, step, "find_co_located")
        found = near["candidates"]
        if tool == "check_routine":
            window = db.scalar(select(Step.args).where(Step.case_id == case.id, Step.run == step.run,
                                                       Step.tool == "find_co_located"))["window_min"]
            base = scoring.baseline(db, case.id, towers, near, window)
            usual = sum(any(b["other_days_present"] > .15 * b["days_compared"] for b in v.values())
                        for v in base.values())
            return {"baseline": base, "summary": f"{usual} of {len(found)} devices are regularly near "
                                                 "at least one incident area"}
        if tool == "check_inactivity":
            quiet = scoring.silence(db, case.id, near)
            return {"silence": quiet, "summary": f"{sum(q['silent'] for q in quiet.values())} of {len(found)} "
                                                 "devices went quiet after the last incident"}
        base, quiet = _done(db, step, "check_routine"), _done(db, step, "check_inactivity")
        out = active_exclusions(db, case.id)
        dropped = [d for d in found if d in out]
        ranked = scoring.rank(db, case.id, near, base and base["baseline"], quiet and quiet["silence"], a["limit"],
                              skip=out)
        for n, x in enumerate(ranked, 1):
            db.add(Lead(case_id=case.id, run=step.run, rank=n, **x))
        note = f". {len(dropped)} left out by approved exclusion: {', '.join(dropped)}" if dropped else ""
        return {"excluded": sorted(out), "summary": f"Shortlist of {len(ranked)} from {len(found)} devices near two or more "
                                                      f"incidents{note}. The person responsible may not be on it"}
    if tool == "link_evidence":
        found, total = _done(db, step, "find_co_located")["candidates"], 0
        for lead in db.scalars(select(Lead).where(Lead.case_id == case.id, Lead.run == step.run)):
            lead.sources = _sources(db, [e for ids in found[lead.device].values() for e in ids])
            total += len(lead.sources)
        return {"summary": f"{total} source rows linked"}
    if tool == "draft_report":
        leads = latest_leads(db, case.id)
        if ranking_is_stale(db, case.id):
            raise Refused("Exclusions changed after the ranking. Reject this step and propose a new plan")
        text, author = _narrative(db, case, leads)
        return {"narrative": text, "author": author, "summary": f"Draft ready ({author})"}

    # ---- questions ----
    if tool == "evidence_status":
        files = db.scalar(select(func.count(Evidence.id)).where(Evidence.case_id == case.id))
        return {"summary": f"All {files} evidence files and their imported records match the audit log"}
    if tool == "incident_summary":
        towers = scoring.incident_towers(db, case.id, 300)
        counts = scoring.co_located(db, case.id, towers, 30)["devices_per_incident"]
        return {"summary": ". ".join(f"{i.label}: {counts[str(i.id)]} devices" for i in
                                     scoring.incidents(db, case.id)) + ". (300 m margin, 30 minutes either side)"}
    leads = latest_leads(db, case.id)
    if tool == "list_leads":
        return {"summary": "; ".join(f"{x.rank}. {x.device} (score {x.score:g}, {x.status})" for x in leads[:5])
                or "No leads yet. Run an investigation first"}
    device = a["device"]
    if not db.scalar(select(Device.id).where(Device.case_id == case.id, Device.token == device)):
        return {"summary": f"{device} does not exist in this case"}
    if tool == "explain_lead":
        device = scoring.main_codes(scoring.links(db, case.id)).get(device, device)
        lead = next((x for x in leads if x.device == device), None)
        out = active_exclusions(db, case.id).get(device)
        if out:
            return {"summary": f"{device} was excluded ({out.category}): {out.reason}. "
                               f"Requested by {out.created_by}, approved by {out.decided_by}"}
        if not lead:
            return {"summary": f"{device} is not in the current leads"}
        return {"summary": f"Score {lead.score:g}/100. For: {'; '.join(lead.reasons)}. Against: "
                           f"{'; '.join(lead.counter)}", "sources": lead.sources}
    ids = db.scalars(select(Event.id).where(Event.case_id == case.id, Event.device == device)
                     .order_by(Event.ts.desc())).all()
    return {"summary": f"{device} has {len(ids)} records. Showing the latest {min(len(ids), 200)}",
            "sources": _sources(db, ids[:200])}


def decide(db, step: Step, user, approve):
    case = db.get(Case, step.case_id)
    if step.status != "proposed":
        raise Refused("This step has already been decided")
    earlier = db.scalars(select(Step).where(Step.case_id == case.id, Step.run == step.run, Step.seq < step.seq)).all()
    if any(s.status == "proposed" for s in earlier):
        raise Refused("Decide the earlier steps first")
    step.decided_by = user.label
    base = dict(run=step.run, step=step.seq, tool=step.tool, args=step.args, authorisation=case.auth_ref)
    if not approve:
        step.status = "rejected"
        audit(db, case.id, user.label, "step.rejected", **base)
        return
    lacking = [t for t in REQUIRES.get(step.tool, []) if _done(db, step, t) is None]
    if lacking:
        step.status, step.result = "skipped", {"summary": "Skipped: needs " + ", ".join(lacking)}
        audit(db, case.id, "system", "step.skipped", **base, needs=lacking)
        return
    _require_integrity(db, case, step.tool)
    audit(db, case.id, user.label, "step.approved", **base)
    step.result = _execute(db, case, step)
    step.status = "done"
    db.flush()
    extra = {"leads_sha256": leads_hash(db, case.id, step.run)} if step.tool in ("rank_leads", "link_evidence") else {}
    audit(db, case.id, "agent", "step.completed", run=step.run, step=step.seq, tool=step.tool,
          summary=step.result["summary"], result_sha256=step_hash(step), **extra)
