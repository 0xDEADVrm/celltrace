# CellTrace

Agentic AI for cell tower intelligence and digital forensics. This is a hackathon prototype. Use synthetic or public data only.

See the [abstract](docs/abstract.md), the [pitch slides](docs/CellTrace-pitch.pptx) and the [pitch and demo guide](docs/pitch.md). For step-by-step setup, including phones and the language model, see the **[full guide](docs/guide.md)**.

## Run

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.users demo
.venv/bin/uvicorn app.main:app --port 8000
```

`app.users demo` creates one officer and one supervisor and prints their passwords once. Run it again to replace them. Open http://127.0.0.1:8000, sign in as the officer and choose **Load demo case**. After installation it runs without internet, except for the optional street map.

## Demo script

1. Load the demo case: 2,000 synthetic devices and 3 incidents.
2. Choose **Propose investigation plan**. Nothing runs until you approve each step.
3. Approve the steps, then open **Leads**. Show the reasons, points against and source rows.
4. Request an exclusion for the second lead as a police device. Sign in as the supervisor in a private window and approve it. Reload the officer's page, run a new plan and show that the device leaves the ranking but stays in the report.
5. Accept or reject a lead with a note, then open the report.
6. In **Evidence**, alter one database record and check integrity. Propose a new plan and try to approve a step: the agent is blocked.
7. Restore the record and show the **Audit** tab.

## Accounts and approvals

| | Officer | Supervisor |
|---|---|---|
| See cases | Own cases only | All |
| Create cases, add evidence, run the agent, review leads | Own cases only | No |
| Request or restore an exclusion | Own cases only | No |
| Approve or decline an exclusion | No | Yes, but never their own request |
| Search history, check integrity, export reports | Own cases only | All |

Add real accounts with a password prompt:

```bash
.venv/bin/python -m app.users add asha --name "Asha K" --role officer
```

`list` shows accounts and `disable USERNAME` closes one. Passwords need 12 characters and are stored as salted scrypt hashes. Five failed sign-ins lock an account for 5 minutes. Sessions end after an hour without use, or after 12 hours. Every action is logged under the signed-in person.

Cases made before accounts existed have no owner, so only a supervisor can open them.

## How it works

- The agent plans steps, runs approved tools, links evidence, drafts the report and answers questions.
- `app/scoring.py` calculates every score with fixed rules. A language model never changes a score.
- Score out of 100: near several incidents (70), unusual for that device (20), went inactive (10). It sets review order and is not a probability. The weights are judgement, not measured.
- An incident counts fully if the device was recorded during it, and less if only before or after. For a missed incident, a record in another area counts against the device; no record at all counts as unknown.
- Records that share a phone (first 14 digits of the IMEI) or a SIM (IMSI) are joined. An identifier shared by more than 5 device codes is treated as copied or invalid.
- The nearest tower of each operator within 3 km is always checked, because estimated coverage is often too small.
- An officer can ask to exclude a device with a verified reason to be there, such as a responder. It stays in the ranking until a supervisor approves. Requests, decisions and restorations are logged and appear in the report. Restoring needs one person, because it puts a device back in view.
- Raw IMSI, IMEI and ICCID values are not written to the database. It keeps masked values and a keyed device code.
- Each audit entry includes the hash of the entry before it. Before every agent step, CellTrace compares the stored files, imported records, incidents, exclusions, leads and saved results with that log. Any mismatch blocks the agent and marks the report.

## Optional local language model

The default planner is rule-based. With [Ollama](https://ollama.com) running:

```bash
CELLTRACE_LLM=ollama CELLTRACE_LLM_MODEL=llama3.1:8b .venv/bin/uvicorn app.main:app --port 8000
```

The model plans the steps and settings, chooses the tool for a question, and picks the key points for the report. It only chooses from fixed options, and none of its own sentences are shown. In early tests with a real model, its free-text summaries read well but contained false statements. If an answer is not usable, CellTrace uses its rules and says so beside the run.

Check your model before a demo:

```bash
CELLTRACE_LLM=ollama CELLTRACE_LLM_MODEL=llama3.1:8b .venv/bin/python -m app.check_llm
```

Tested on 29 December 2026 with Llama 3.1 8B (Q4) on 4 processor cores without a graphics card: 12 of 12 checks passed. A plan took 37 to 51 seconds, a report 31 to 33 and a question about 4. In these tests the model always chose the same seven steps as the rules.

## Live mode

Shows Android phones on the map a few seconds after each reading, but only phones whose owners agree on the phone itself. See [part 4 of the full guide](docs/guide.md#4-connect-an-android-phone-optional).

- **What is sent:** serving tower, signal strength and, if the owner separately agrees, location. The phone script does not read the phone number, IMEI, IMSI, calls or messages.
- **Consent:** each phone needs a one-time code, a typed YES and an open Termux window. The owner can stop and delete at any time. Sessions last 4 hours at most.
- **Separation:** live readings never enter evidence, a ranking or a report. The audit log records a phone's number, never its owner's name.
- **Deletion:** names and readings are deleted 24 hours after a session ends. This needs CellTrace to be running, so it happens at the next use if it was closed.
- **Network:** `app.receiver` is a separate program with four routes over HTTPS on the local network. Phones check its key before sending. The dashboard stays on this computer.
- **Tested so far:** with stand-ins for the Termux commands and a simulated phone, not yet with a real Android phone.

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

On 20 easy synthetic cases, where the offender always goes inactive, CellTrace and a simple rule (inactive first, then most incidents) both ranked the planted device first in all 20. This only shows that the code runs correctly. The same author wrote the cases and the score.

### Harder cases

```bash
.venv/bin/python stress_test.py 30
```

Each case adds innocent devices that stop being used, change SIM, visit two or three incident areas by chance, or respond to every incident. About 23 devices per case were near two or more incidents.

These are results for 30 cases (seeds 7000 to 7029), run once after the score was final, as *ranked first / in the top five / in the top ten*. The app shows ten leads by default. The simple rule uses the same joined records and towers.

| Offender | Previous score | Simple rule | CellTrace score | Chance |
|---|---|---|---|---|
| Goes inactive (easy case) | 27 / 30 / 30 | 30 / 30 / 30 | 30 / 30 / 30 | 1 / 7 / 13 |
| Stays active | 4 / 24 / 29 | 6 / 26 / 30 | 9 / 30 / 30 | 1 / 7 / 13 |
| Lives near one incident | 0 / 9 / 24 | 6 / 25 / 30 | 0 / 30 / 30 | 1 / 7 / 13 |
| Burner phone | 10 / 27 / 29 | 10 / 28 / 30 | 18 / 30 / 30 | 1 / 7 / 13 |
| New SIM for each incident | 0 / 0 / 0 | 3 / 21 / 30 | 10 / 30 / 30 | 1 / 7 / 13 |
| New phone for each incident, same SIM | 0 / 0 / 0 | 4 / 21 / 30 | 10 / 30 / 30 | 1 / 7 / 13 |
| Records only near incident times | 5 / 25 / 27 | 4 / 23 / 30 | 7 / 30 / 30 | 1 / 7 / 13 |
| Stays active, one incident not recorded | 0 / 1 / 8 | 0 / 0 / 7 | 0 / 0 / 15 | 1 / 7 / 13 |
| New phone and new SIM each time | not listed | not listed | not listed | |
| Phone left at home | not listed | not listed | not listed | |

What this shows:

- CellTrace can produce a shortlist. It cannot be trusted to put the right device first.
- If one of three incidents left no record, the result is about as good as chance.
- If the phone was left at home, or both phone and SIM were changed, the list holds only innocent devices.
- Much of the gain over the simple rule comes from one assumption: that responders appear only after an incident. The test cases were built that way. Without it, "stays active" drops from 9 / 30 / 30 to 6 / 29 / 30, and "lives near one incident" from 30 to 6 in the top five.
- The amounts of innocent behaviour are guesses. A real city would add far more chance matches.

An earlier run on seeds 5000 to 5029 was discarded because the routine check miscounted days. Seeds 1000 to 1029, 2000 to 2019, 5000 to 5029 and 7000 to 7029 have now been seen, so use new seeds (`--first-seed`) to judge any further change.

To let someone else design a case without seeing the score, create a population with no offender, ask them to add one, then score it:

```bash
.venv/bin/python stress_test.py --template blind-case
```

```bash
.venv/bin/python stress_test.py --case blind-case
```

## Not ready for real case data

- No HTTPS, so the server accepts local connections only. There is no two-factor sign-in and no link to police sign-in systems.
- Accounts are managed on the command line. Anyone who controls the server can create both an officer and a supervisor, so the two-person rule only holds if someone independent manages accounts.
- A case has one officer. It cannot be shared or handed over.
- Stored evidence files contain the original identifiers and are not encrypted.
- Someone with full access to the machine could rewrite the whole audit chain, or remove its latest entries. Keep the hash from exported reports somewhere separate.
- OpenCellID data is imported as CSV. There is no live API connection.
- Tower positions are estimates, and OpenCellID does not supply channel numbers.
