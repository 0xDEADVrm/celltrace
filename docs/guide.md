# CellTrace full guide

From a new laptop to a live phone on the map. Do the parts in order. Parts 3 to 5 are optional.

1. [Set up the laptop](#1-set-up-the-laptop)
2. [Run the demo case](#2-run-the-demo-case)
3. [Use a local language model](#3-use-a-local-language-model-optional)
4. [Connect an Android phone](#4-connect-an-android-phone-optional)
5. [Add real towers](#5-add-real-towers-optional)
6. [Fix common problems](#6-fix-common-problems)
7. [Before the event](#7-before-the-event)

**Data rule:** use synthetic or public data, and phones whose owners agree. Never load real call or network records.

The commands are for Linux and macOS. On Windows, use `.venv\Scripts\python` in place of `.venv/bin/python`. Windows has not been tested.

## 1. Set up the laptop

You need Git, Python 3.13 (the version it was tested with) and internet for this part.

```bash
git clone https://github.com/0xDEADVrm/celltrace.git
```

```bash
cd celltrace
```

```bash
python3 -m venv .venv
```

```bash
.venv/bin/python -m pip install -r requirements.txt
```

Create the demo accounts. **The passwords are shown only once.** Run it again to replace them.

```bash
.venv/bin/python -m app.users demo
```

Start the dashboard and keep this terminal open:

```bash
.venv/bin/python -m uvicorn app.main:app --port 8000
```

Open http://127.0.0.1:8000 and sign in as `officer`.

**To update later,** stop the dashboard with Ctrl+C, then run these two commands and start it again:

```bash
git pull
```

```bash
.venv/bin/python -m pip install -r requirements.txt
```

## 2. Run the demo case

1. Choose **Load demo case**. All its people, phones and towers are made up.
2. Choose **Propose investigation plan** and approve each step.
3. Open **Leads** to see reasons, points against and source rows.
4. Request an exclusion for one lead. Open a private window, sign in as `supervisor` and approve it. Reload the officer's page and run a new plan.
5. In **Evidence**, alter one record and choose **Check integrity**. The agent is now blocked. Choose the same button again to restore the record.

The [pitch and demo guide](pitch.md) has timings and answers for judges.

## 3. Use a local language model (optional)

CellTrace uses fixed rules unless you do this. The model runs on your laptop, so no case data leaves it.

1. Install [Ollama](https://ollama.com) and start it.
2. Download the model, about 5 GB:

```bash
ollama pull llama3.1:8b
```

3. Check it. All 12 checks should pass:

```bash
CELLTRACE_LLM=ollama .venv/bin/python -m app.check_llm
```

4. Start the dashboard with the model:

```bash
CELLTRACE_LLM=ollama .venv/bin/python -m uvicorn app.main:app --port 8000
```

The label beside an investigation run should say **Local model: llama3.1:8b**. Without a graphics card, a plan can take most of a minute.

## 4. Connect an Android phone (optional)

This has not been tested on a real phone yet, so try it well before the event. iPhones do not let apps read tower details.

### Check the phone first

1. Install **Termux** and **Termux:API**, both from [F-Droid](https://f-droid.org). Versions from different stores do not work together.
2. In Android Settings, open the **Termux:API** app's permissions and allow **Location**. Turn on Location and mobile data.
3. In Termux, run:

```bash
pkg install python termux-api
```

```bash
termux-telephony-cellinfo
```

One entry in the list should say `"registered": true` and have values for `mcc`, `mnc`, `tac` and `ci`, or `nci` on 5G. Do not post this list anywhere, because tower IDs show roughly where you are.

### Connect it

1. Turn on the phone's hotspot and connect the laptop to it. A shared Wi-Fi also works, but event networks often block devices from reaching each other.
2. With the dashboard running, open a second terminal in the `celltrace` folder and run:

```bash
.venv/bin/python -m app.receiver
```

3. Sign in as `officer` and create a **new case**. Do not use the demo case, because its towers are made up.
4. Choose **Live**, **Start live session**, then **Add a phone**.
5. Scan the QR code with the phone, copy the text and paste it into Termux. The code works once, for 10 minutes.
6. Read the notice and type `YES` to agree. Type `YES` again only if you want to share location.
7. Keep Termux open and the screen on.

Termux prints `sent` every 5 seconds, and the Live tab shows the tower and signal. A green dot appears after the phone gets a location fix, which is faster near a window. The tower itself appears only after part 5.

To stop, press Ctrl+C in Termux or choose **Stop session** in CellTrace. The phone's owner can delete their readings when they stop. Everything left is deleted 24 hours after the session ends, or the next time CellTrace is used after that.

### Try it without a phone

Use the demo case for this. Paste the command from **Add a phone** into a third terminal on the laptop and add `--simulate` at the end. If `python` is not found, change it to `python3`. The phone is labelled **Simulated**.

## 5. Add real towers (optional)

1. Create a free [OpenCellID](https://opencellid.org) account and download the files for India, codes 404 and 405.
2. Put them in the `celltrace` folder and cut them down to your area. Change the coordinates to yours:

```bash
.venv/bin/python -m app.opencellid 404.csv.gz 405.csv.gz --lat 13.0604 --lon 80.2496 --km 5 -o towers.csv
```

3. In your new case, open **Evidence**, choose **Add evidence** and upload `towers.csv` as Towers. Use the source "OpenCellID, CC BY-SA 4.0".

Do not commit these files to GitHub. OpenCellID positions are estimates and some towers are missing.

## 6. Fix common problems

| Problem | Try |
|---|---|
| `git pull` fails | Clone a fresh copy into a new folder |
| Forgotten password | Run `.venv/bin/python -m app.users demo` again |
| An older demo case fails the integrity check | Load a new demo case |
| The run says "Rule-based planner" | Start the dashboard with `CELLTRACE_LLM=ollama` |
| The run says "model answer not usable" | Run `app.check_llm` and look for FAIL |
| "No answer from Termux:API" | Open the Termux:API app once and check its Location permission |
| curl times out or cannot connect | Use a hotspot, and allow port 8443 through the laptop's firewall |
| The receiver shows the wrong address | Run `.venv/bin/python -m app.receiver --host YOUR_IP` |
| "no tower reading" | Turn on Location and mobile data. Some phones hide tower details |
| "This tower is not in the case's tower file" | Do part 5, or use a larger `--km` |

## 7. Before the event

- Confirm the date, venue, time limit and rules on earlier code and AI tools with the organisers.
- Run the whole demo offline once, on the laptop you will use.
- Test the phone and hotspot together.
- Record a backup video and keep the slides on a USB drive.
- Create new demo passwords.

**What to say about live mode:** it shows our own phones, with consent. It cannot track anyone else. Police would get tower records from the operators, with legal authorisation.
