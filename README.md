# CellTrace

Agentic AI for cell tower intelligence and digital forensics. This is a hackathon prototype. Use synthetic or public data only.

## Run

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --port 8000
```

Open http://127.0.0.1:8000 and choose **Load demo case**. After installation it runs without internet, except for the optional street map.

## Demo script

1. Load the demo case: 2,000 synthetic devices and 3 incidents.
2. Choose **Propose investigation plan**. Nothing runs until you approve each step.
3. Approve the steps, then open **Leads**. Show the reasons, points against and source rows.
4. Exclude the second lead as a police device, with a reason. Run a new plan and show that the device leaves the ranking but stays in the report.
5. Accept or reject a lead with a note, then open the report.
6. In **Evidence**, alter a stored file and check integrity. Propose a new plan and try to approve a step: the agent is blocked.
7. Restore the file and show the **Audit** tab.

## How it works

- The agent plans steps, runs approved tools, links evidence, drafts the report and answers questions.
- `app/scoring.py` calculates every score with fixed rules. A language model never changes a score.
- Score out of 100: near several incidents (50), unusual for that device (35), went inactive (15). It sets review order and is not a probability.
- An officer can exclude a device with a verified reason to be there, such as a responder. Each exclusion needs a reason, is logged, can be reversed and always appears in the report.
- Raw IMSI, IMEI and ICCID values are not written to the database. It keeps masked values and a keyed device code.
- Each audit entry includes the hash of the entry before it.

## Optional local language model

The default planner is rule-based. With [Ollama](https://ollama.com) running:

```bash
CELLTRACE_LLM=ollama CELLTRACE_LLM_MODEL=llama3.1:8b .venv/bin/uvicorn app.main:app --port 8000
```

The model can plan steps, choose the tool for a question and write the summary. Its output is validated, and CellTrace falls back to the rules if a check fails. This path has only been tested with stubbed replies, not a real model.

## Evidence formats (CSV)

| Type | Required columns |
|---|---|
| Towers | OpenCellID names: `radio, mcc, net, area, cell, lon, lat, range`. Optional: `operator, channel` |
| Devices | `imsi, imei, iccid, timestamp, cell_id, event` |
| Signals | `cell_id, timestamp, rsrp, rsrq, sinr` |

`cell_id` is `mcc-net-area-cell` without leading zeros. Times without a zone are read as IST. Import towers first.

## Tests and evaluation

```bash
.venv/bin/python -m pytest -q
```

```bash
.venv/bin/python evaluate.py 20
```

On 20 synthetic cases with one planted device each:

| Setup | Planted device first | In the top five |
|---|---|---|
| Without the routine check | 16 | 19 |
| With the routine check | 17 | 19 |
| With the routine check, responder excluded by an officer | 19 | 19 |

This checks our own generator and does not predict accuracy on real records. Known weaknesses:

- CellTrace does not recognise responders by itself. Until an officer excluded it, the responder was in the top five in all 20 cases.
- The routine check barely changed the results on this data.
- In one case the planted device was not in the top five in any setup.

## Not ready for real case data

- No login or roles. The case officer's name is used for every action, and the server accepts local connections only.
- One officer can exclude a device alone. Real use would need a second person to approve it.
- Stored evidence files contain the original identifiers and are not encrypted.
- Someone with full access to the machine could rewrite the whole audit chain, or remove its latest entries. Keep the hash from exported reports somewhere separate.
- OpenCellID data is imported as CSV. There is no live API connection.
- Tower positions are estimates, and OpenCellID does not supply channel numbers.
