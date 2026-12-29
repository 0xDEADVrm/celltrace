"""Check whether a local model works with CellTrace. Uses invented facts and no case data.

    CELLTRACE_LLM=ollama CELLTRACE_LLM_MODEL=llama3.1:8b python -m app.check_llm
"""
import sys
import time
from types import SimpleNamespace

import httpx

from . import agent, llm

D1, D2 = "DEV-0123456789", "DEV-ABCDEF0123"
FACTS = {"incidents": 3, "incident_minutes": [30, 30, 30], "devices": 2000, "records": 147930,
         "days_of_records": 14.0, "typical_tower_range_m": 1300}
LEADS = [
    SimpleNamespace(device=D1, score=82.5, reasons=[
        "Records place the device in the area of 2 of 3 incidents (Incident A, Incident C)",
        "Incident A: present at that time of day on 0 of 13 other days"], counter=[
        "Incident B: no record anywhere at that time, so its location is unknown",
        "Inactivity can also mean a lost phone, a new SIM, travel or missing records"]),
    SimpleNamespace(device=D2, score=48.2, reasons=[
        "Records place the device in the area of 2 of 3 incidents (Incident B, Incident C)"], counter=[
        "Incident A: recorded in a different area at that time",
        "Incident C: present at that time of day on 10 of 13 other days, which suggests routine presence"])]
QUESTIONS = [
    (f"Why is {D1} ranked first?", "explain_lead"), (f"What is the case against {D2}?", "explain_lead"),
    (f"Where was {D1} last week?", "device_timeline"), (f"Show the movements of {D2}", "device_timeline"),
    ("Who should we look at first?", "list_leads"), ("Show the top leads", "list_leads"),
    ("How many phones were near each incident?", "incident_summary"),
    ("Has anyone tampered with the files?", "evidence_status"),
    ("Tell me a joke", "unsupported"), ("Who is guilty?", "unsupported")]


def route(question):
    try:
        tool, _, by = agent._route(question)
        return tool if by.startswith("Local") else "no usable answer"
    except agent.Refused:
        return "unsupported"


def main():
    if not llm.enabled():
        sys.exit("The model is off. Set CELLTRACE_LLM=ollama first")
    try:
        names = [m["name"] for m in httpx.get(f"{llm.URL}/api/tags", timeout=10).raise_for_status().json()["models"]]
    except httpx.HTTPError as e:
        sys.exit(f"Cannot reach Ollama at {llm.URL}. Is it running? ({e})")
    if llm.MODEL not in names and f"{llm.MODEL}:latest" not in names:
        sys.exit(f"Ollama does not have {llm.MODEL}. Run: ollama pull {llm.MODEL}\nInstalled: {', '.join(names) or 'none'}")
    print(f"Testing {llm.MODEL}. The first answer is the slowest.", flush=True)
    good = 0

    def show(name, ok, detail, start):
        nonlocal good
        good += ok
        print(f"{'PASS' if ok else 'FAIL'}  {time.time() - start:4.0f}s  {name}: {detail}", flush=True)
    t = time.time()
    plan = agent._llm_plan(FACTS)
    show("Plan", bool(plan), ", ".join(f"{p[0]} {p[1] or ''}".strip() for p in plan or []) or "rejected", t)
    t = time.time()
    picks = agent._highlights(LEADS)
    show("Key points", bool(picks), f"{len(picks)} devices" if picks else "rejected", t)
    for q, want in QUESTIONS:
        t = time.time()
        got = route(q)
        show(q, got == want, got if got == want else f"{got}, expected {want}", t)
    print(f"{good} of {len(QUESTIONS) + 2} passed. CellTrace uses its rules when a plan or key points are rejected.")


if __name__ == "__main__":
    main()
