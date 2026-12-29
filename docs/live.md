# Live mode guide

Use it only with phones whose owners agree. It has not been tested on a real Android phone yet, so try it well before the event.

## Prepare the phone (once)

1. Install **Termux** and **Termux:API**, both from F-Droid. Versions from different stores do not work together.
2. In Termux, run `pkg install python termux-api`.
3. Open Android Settings, find Termux:API and allow **Location**. Android needs this permission to give out tower readings. Turn Location on.
4. In Termux, run `termux-telephony-cellinfo`. It should print a list with `"registered": true` in one entry.

## Add real towers (once)

1. Create a free OpenCellID account and download the files for India (404 and 405).
2. Cut them down to your area:

```bash
.venv/bin/python -m app.opencellid 404.csv.gz 405.csv.gz --lat 13.0604 --lon 80.2496 --km 5 -o towers.csv
```

3. In CellTrace, create a **new case** for the team test. Do not use the demo case, because its towers are made up.
4. In **Evidence**, add `towers.csv` as Towers, with the source "OpenCellID, CC BY-SA 4.0".

A phone still connects without this, but its tower cannot be placed on the map.

## Run

1. Put the phone and the computer on the same Wi-Fi. Many venue networks block devices from reaching each other, so a phone hotspot is safer.
2. Start the dashboard as usual. In a second terminal, run `.venv/bin/python -m app.receiver`.
3. Sign in as the officer, open the case, then **Live**, **Start live session** and **Add a phone**.
4. On the phone, scan the QR code, copy the text and paste it into Termux. Read the notice and type `YES`.
5. Keep Termux open and the screen on. To stop, press Ctrl+C in Termux or **Stop session** in CellTrace.

## Try it without a phone

In any terminal on the computer, paste the command from **Add a phone** and add `--simulate` at the end. On Linux, change `python` to `python3` if needed. The phone is labelled **Simulated** everywhere.

## If it does not work

| Problem | Try |
|---|---|
| "Cannot reach the computer" or curl times out | Use a hotspot, and allow port 8443 through the computer's firewall |
| The receiver shows the wrong address | `python -m app.receiver --host YOUR_IP` |
| "No answer from Termux:API" | Open the Termux:API app once and check its Location permission |
| "no tower reading" | Turn Location and mobile data on. Some phones hide tower details |
| "This tower is not in the case's tower file" | Import a larger area. OpenCellID does not list every tower |

## What to say about it

Live mode shows real tower readings from phones that agreed. It does not track anyone else, and it is not a way to locate a suspect. Police would get tower records from the operators, with legal authorisation.
