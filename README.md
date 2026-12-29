# CellTrace

[![Tests](https://github.com/0xDEADVrm/celltrace/actions/workflows/tests.yml/badge.svg)](https://github.com/0xDEADVrm/celltrace/actions/workflows/tests.yml)

**Agentic AI that shows the case for and against every cell tower lead.**

When linked crimes happen in several places, investigators look for phones that were near more than one. Many innocent people match too. CellTrace turns tower records into a shortlist that an officer can question, with the reasons, the points against and the source rows for each device.

Built by team 0xanniyan for the TN Police Hackathon 2026. This is a prototype. **Use synthetic or public data only.**

![CellTrace shortlist: a map of synthetic towers and incidents beside a ranked device, with reasons and points against](docs/images/leads.png)

## What it does

- **Argues both sides.** Every lead lists reasons, points against and the exact source rows.
- **Keeps the officer in charge.** The agent proposes each step, and nothing runs until the officer approves it.
- **Keeps AI away from the scores.** Fixed rules calculate every score. An optional local language model only plans steps and picks key points.
- **Stops if evidence changes.** Files, records and results are checked against a linked audit log before each step.
- **Needs two people to exclude a device.** An officer asks and a supervisor decides.
- **Shows live phones, with consent.** Owners agree on their own phone, and readings stay out of the case.

## Quick start

You need Python 3.13 or a similar version. On Windows, use `.venv\Scripts\python`.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m app.users demo
.venv/bin/python -m uvicorn app.main:app --port 8000
```

The third command prints the demo passwords once. Open http://127.0.0.1:8000, sign in as `officer` and choose **Load demo case**. The [full guide](docs/guide.md) covers the demo, the language model and Android phones.

## Results so far

Each row is 30 synthetic cases with one planted offender. The numbers show how often that device was in the top five.

| Offender | Simple rule | CellTrace | CellTrace ranked it first |
|---|---|---|---|
| Keeps using the phone | 26 | **30** | 9 |
| New SIM for each crime | 21 | **30** | 10 |
| Lives near one incident | 25 | **30** | 0 |
| One incident left no record | 0 | **0** | 0 |
| Phone left at home | not listed | **not listed** | not listed |

It can build a shortlist, but it cannot be trusted to put the right device first. We wrote both the cases and the score, and much of the gain relies on responders arriving only after an incident. See [all results and how they were tested](docs/technical.md#tests-and-evaluation).

## Live mode

![Live tab with two simulated phones moving between synthetic towers](docs/images/live.png)

Phones send their tower and signal every 5 seconds. The phones above are simulated. **It has not been tested on a real Android phone yet.**

## Limits

- Never tested on real call or tower records.
- A device near a tower does not prove who held it, or that they were at the scene.
- Not secure enough for real cases: evidence files are not encrypted, and there is no two-factor sign-in.

See the [full list](docs/technical.md#not-ready-for-real-case-data).

## Documents

| | |
|---|---|
| [Full guide](docs/guide.md) | Setup, demo, language model, phones and common problems |
| [Technical details](docs/technical.md) | Scoring, accounts, file formats, tests and limits |
| [Abstract](docs/abstract.md) | One-page summary |
| [Slides](docs/CellTrace-pitch.pptx) and [pitch guide](docs/pitch.md) | Presentation, timings and judge questions |

Built with Python, FastAPI, SQLAlchemy, SQLite, Leaflet and Chart.js.
