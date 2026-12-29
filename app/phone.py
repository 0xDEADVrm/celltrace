"""Shares this phone's cell tower readings with CellTrace. Runs in Termux on Android.

It asks first, runs only while this window is open, and stops when you press
Ctrl+C. It uses only Python's standard library, so you can read all of it here.
"""
import argparse
import http.client
import json
import random
import shutil
import ssl
import subprocess
import sys
import threading
import time

SERVER, CERT = "", ""
EVERY = 5  # seconds between readings
NOTE_ID = "celltrace"
NOTICE = """
CellTrace live session

If you agree, this phone sends a reading every {every} seconds:
  - the ID, type and signal strength of the tower it is using
  - its location, only if you say yes to that separately

It does NOT read or send your phone number, IMEI, SIM number, calls, messages,
contacts or files.

Who sees it: the officer running this session and their supervisor in CellTrace.
How long: until you stop, or the session ends. It never runs longer than 4 hours.
Deleted: 24 hours after the session ends. You can delete your readings when you stop.
Stop at any time: press Ctrl+C or close Termux.

Only agree for your own phone.
"""


def call(path, body, token=""):
    """Returns (status, answer). The connection fails unless the computer has the expected key."""
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.check_hostname = False  # the certificate itself is checked, and it is the only one trusted
    tls.load_verify_locations(cadata=CERT)
    c = http.client.HTTPSConnection(SERVER[0], SERVER[1], timeout=10, context=tls)
    try:
        c.request("POST", path, json.dumps(body),
                  {"Content-Type": "application/json", "Authorization": "Bearer " + token})
        r = c.getresponse()
        return r.status, json.loads(r.read() or b"{}")
    finally:
        c.close()


def termux(*command, timeout=10):
    try:
        out = subprocess.run(command, capture_output=True, text=True, timeout=timeout).stdout
        return json.loads(out)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def known(value, low, high):
    return value if isinstance(value, (int, float)) and low <= value <= high else None


def serving_cell(cells):
    """The tower this phone is connected to, from termux-telephony-cellinfo. Neighbouring towers are ignored."""
    names = {"gsm": ("GSM", "lac", "cid"), "wcdma": ("UMTS", "lac", "cid"), "lte": ("LTE", "tac", "ci"),
             "nr": ("NR", "tac", "nci")}
    for c in cells if isinstance(cells, list) else []:
        if not c.get("registered") or c.get("type") not in names:
            continue
        radio, area, cell = names[c["type"]]
        try:
            cell_id = "-".join(str(int(c[k])) for k in ("mcc", "mnc", area, cell))
        except (KeyError, TypeError, ValueError):
            continue
        return {"cell_id": cell_id, "radio": radio, "dbm": known(c.get("dbm"), -160, 0),
                "rsrp": known(c.get("rsrp", c.get("ss_rsrp")), -160, 0),
                "rsrq": known(c.get("rsrq", c.get("ss_rsrq")), -50, 30), "sinr": known(c.get("ss_sinr"), -30, 50)}
    return {}


class Position(threading.Thread):
    """Looks up the location in the background, because a satellite fix can take a while."""

    def __init__(self):
        super().__init__(daemon=True)
        self.fix, self.at = {}, 0

    def run(self):
        while True:
            for provider in ("gps", "network"):
                x = termux("termux-location", "-p", provider, "-r", "once", timeout=20)
                if x and "latitude" in x:
                    self.fix = {"lat": x["latitude"], "lon": x["longitude"], "accuracy": known(x.get("accuracy"), 0, 100000)}
                    self.at = time.time()
                    break
            time.sleep(EVERY)

    def latest(self):
        return self.fix if time.time() - self.at < 60 else {}  # an old position is worse than none


class Pretend:
    """A made-up phone that moves between the case's towers. Always labelled as simulated."""

    def __init__(self, towers):
        self.towers, self.step = towers, 0

    def reading(self):
        if not self.towers:
            return {}
        leg, part = divmod(self.step, 6)
        self.step += 1
        a, b = self.towers[leg % len(self.towers)], self.towers[(leg + 1) % len(self.towers)]
        f = part / 6
        near = a if f < .5 else b
        rsrp = round(-80 - 25 * min(f, 1 - f) * 2 + random.uniform(-3, 3))
        return {"cell_id": near["cell_id"], "radio": near["radio"], "dbm": rsrp, "rsrp": rsrp, "rsrq": -10,
                "lat": a["lat"] + (b["lat"] - a["lat"]) * f, "lon": a["lon"] + (b["lon"] - a["lon"]) * f, "accuracy": 15}


def ask(question):
    return input(question + " ").strip()


def main():
    p = argparse.ArgumentParser(description="Share this phone's tower readings with CellTrace")
    p.add_argument("code")
    p.add_argument("--simulate", action="store_true", help="send made-up readings, labelled as simulated")
    a = p.parse_args()
    if not SERVER:
        sys.exit("Get this file with the command that CellTrace shows")
    if not a.simulate and not shutil.which("termux-telephony-cellinfo"):
        sys.exit("Install the Termux:API app, then run: pkg install termux-api")
    print(NOTICE.format(every=EVERY))
    if ask("Type YES to agree:") != "YES":
        sys.exit("Nothing was sent.")
    gps = ask("Also share this phone's location? Type YES or press Enter for no:") == "YES"
    name = ask("Short name to show on the map (not your full name):")[:20] or "Phone"
    if not a.simulate and termux("termux-telephony-cellinfo") is None:
        sys.exit("No answer from Termux:API. Open that app once, allow Location for it, turn Location on, and try again.")
    try:
        status, r = call("/join", {"code": a.code, "name": name, "agreed": True, "gps": gps, "simulated": a.simulate})
    except (OSError, http.client.HTTPException) as e:
        sys.exit(f"Cannot reach the computer securely: {e}\nUse the same Wi-Fi or hotspot, and check the computer's firewall.")
    if status != 200:
        sys.exit(r["detail"] if isinstance(r.get("detail"), str) else "Use only letters, numbers, spaces, dots and dashes in the name.")
    token, pretend = r["token"], Pretend(r.get("towers")) if a.simulate else None
    position = Position() if gps and not pretend else None
    if position:
        position.start()
    if not pretend and shutil.which("termux-notification"):
        subprocess.Popen(["termux-notification", "--id", NOTE_ID, "--ongoing", "--title", "CellTrace is receiving readings",
                          "--content", "Press Ctrl+C in Termux to stop"])
    print(f"Sharing as phone {r['phone']}. Keep this window open. Press Ctrl+C to stop.\n")
    try:
        while True:
            body = pretend.reading() if pretend else serving_cell(termux("termux-telephony-cellinfo"))
            if position:
                body |= position.latest()
            if not gps:
                body = {k: v for k, v in body.items() if k not in ("lat", "lon", "accuracy")}
            try:
                status, r = call("/reading", body, token)
                if status == 410:
                    print("\nThe session has ended. Nothing more is sent.")
                    break
                sent = "sent" if status == 200 else f"not accepted ({status})"
                print(f"{time.strftime('%H:%M:%S')} {sent}: {body.get('cell_id', 'no tower reading')} "
                      f"{body.get('dbm') or ''}{' with location' if body.get('lat') is not None else ''}", flush=True)
            except (OSError, http.client.HTTPException):
                print(f"{time.strftime('%H:%M:%S')} no connection, trying again", flush=True)
            time.sleep(EVERY)
    except KeyboardInterrupt:
        remove = False
        try:
            remove = ask("\nStopped. Delete the readings you sent? Type YES or press Enter to keep them:") == "YES"
        except (EOFError, KeyboardInterrupt):
            pass
        try:
            status, _ = call("/leave", {"delete": remove}, token)
            print("Your readings were deleted." if remove and status == 200 else "Stopped sharing." if status == 200
                  else "Sharing has stopped, but the computer did not confirm. Ask the officer to delete your readings.")
        except (OSError, http.client.HTTPException):
            print("Sharing has stopped, but the computer could not be reached. Ask the officer to delete your readings.")
    finally:
        if not pretend and shutil.which("termux-notification-remove"):
            subprocess.run(["termux-notification-remove", NOTE_ID], timeout=10)


if __name__ == "__main__":
    main()
