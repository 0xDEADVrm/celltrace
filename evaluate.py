"""Compare the ranking with a simple baseline: python evaluate.py [cases] [devices]

The author of this generator also wrote the score, so the results are circular.
They are a sanity check and do not predict accuracy on real records.
"""
import os
import sys
import tempfile

os.environ["CELLTRACE_DATA"] = tempfile.mkdtemp(prefix="celltrace-eval-")

import hashlib  # noqa: E402
import hmac  # noqa: E402
from concurrent.futures import ProcessPoolExecutor  # noqa: E402
from multiprocessing import get_context  # noqa: E402

from app import scoring, synth  # noqa: E402
from app.db import Case, Incident, Session  # noqa: E402
from app.evidence import _key, ingest  # noqa: E402

METHODS = ("Simple rule: inactive first, then most incidents", "CellTrace score",
           "CellTrace score without the routine check", "CellTrace score without the inactivity check")


def token(ident):
    return "DEV-" + hmac.new(_key(), "|".join(ident[:2]).encode(), hashlib.sha256).hexdigest()[:10].upper()


def run(job):
    seed, devices = job
    data = synth.generate(seed, devices=devices)
    with Session() as db:
        case = Case(title="eval", officer="eval", auth_ref="SYNTHETIC", synthetic=True)
        db.add(case)
        db.flush()
        db.add_all(Incident(case_id=case.id, **i) for i in data["incidents"])
        for kind in ("towers", "devices"):
            ingest(db, case, kind, kind, data["files"][kind], "synthetic", True, "eval")
        towers = scoring.incident_towers(db, case.id, 300)
        near = scoring.co_located(db, case.id, towers, 30)
        base = scoring.baseline(db, case.id, towers, near, 30)
        quiet = scoring.silence(db, case.id, near)
        target, responder = (token(data["truth"][r][0]) for r in ("target", "responder"))
        found, out = near["candidates"], []
        for removed in (None, responder):
            left = {d: h for d, h in found.items() if d != removed}
            lists = [sorted(left, key=lambda d: (not quiet[d]["silent"], -len(left[d]), d))]
            lists += [[x["device"] for x in scoring.rank(db, case.id, near, b, q, len(found), skip=[removed])]
                      for b, q in ((base, quiet), (None, quiet), (base, None))]
            out.append([order[:1] == [target] for order in lists])
        db.rollback()
        return len(found), target in found, out


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    devices = int(sys.argv[2]) if len(sys.argv) > 2 else 2000
    with ProcessPoolExecutor(min(8, os.cpu_count() or 1), mp_context=get_context("spawn")) as pool:
        results = list(pool.map(run, [(s, devices) for s in range(100, 100 + n)]))
    print(f"{n} synthetic cases, {devices} devices each")
    print(f"Devices near two or more incidents: {sum(r[0] for r in results) / n:.1f} on average, "
          f"{max(r[0] for r in results)} at most")
    print(f"Planted device among them: {sum(r[1] for r in results)}/{n}")
    print(f"{'Planted device ranked first':52}{'all':>7}{'responder excluded':>22}")
    for i, name in enumerate(METHODS):
        print(f"{name:52}{sum(r[2][0][i] for r in results):>4}/{n}{sum(r[2][1][i] for r in results):>19}/{n}")
