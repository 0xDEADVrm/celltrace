"""Check the ranking against planted answers: python evaluate.py [number of seeds]

These numbers describe our own synthetic generator. They are a sanity check and
do not predict accuracy on real records.
"""
import os
import sys
import tempfile

os.environ["CELLTRACE_DATA"] = tempfile.mkdtemp(prefix="celltrace-eval-")

import hashlib  # noqa: E402
import hmac  # noqa: E402
from concurrent.futures import ProcessPoolExecutor  # noqa: E402
from multiprocessing import get_context  # noqa: E402

from app import agent, synth  # noqa: E402
from app.db import Case, Incident, Session, Step  # noqa: E402
from app.evidence import _key, ingest  # noqa: E402
from sqlalchemy import select  # noqa: E402


def token(ident):
    return "DEV-" + hmac.new(_key(), "|".join(ident[:2]).encode(), hashlib.sha256).hexdigest()[:10].upper()


def investigate(db, case, routine=True):
    run_no = agent.propose_plan(db, case)
    for s in db.scalars(select(Step).where(Step.case_id == case.id, Step.run == run_no).order_by(Step.seq)).all():
        agent.decide(db, s, approve=routine or s.tool != "check_routine")
    leads = agent.latest_leads(db, case.id)
    return {x.device: x.rank for x in leads}, all(x.sources for x in leads)


def run(seed):
    data = synth.generate(seed)
    with Session() as db:
        case = Case(title="eval", officer="eval", auth_ref="SYNTHETIC", synthetic=True)
        db.add(case)
        db.flush()
        db.add_all(Incident(case_id=case.id, **i) for i in data["incidents"])
        for kind, raw in data["files"].items():
            ingest(db, case, kind, kind, raw, "synthetic", True, "eval")
        results = [investigate(db, case, routine=False), investigate(db, case)]
        agent.exclude(db, case, token(data["truth"]["responder"][0]), "police", "Known responder in evaluation")
        results.append(investigate(db, case))
        db.commit()
    return [({role: [rank.get(token(i)) for i in ids] for role, ids in data["truth"].items()}, cited)
            for rank, cited in results]


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    with ProcessPoolExecutor(min(8, os.cpu_count() or 1), mp_context=get_context("spawn")) as pool:
        results = list(pool.map(run, range(100, 100 + n)))
    for i, label in enumerate(("Without routine check", "With routine check", "With routine check and responder excluded")):
        print(f"{label} ({n} synthetic cases)")
        for role in ("target", "responder", "lost_phone", "rider", "resident"):
            ranks = [r for res in results for r in res[i][0][role]]
            print(f"  {role:11} first {sum(r == 1 for r in ranks):3}/{len(ranks)}   "
                  f"top five {sum(r is not None and r <= 5 for r in ranks):3}/{len(ranks)}")
        print(f"  every lead linked to source rows: {all(res[i][1] for res in results)}")
