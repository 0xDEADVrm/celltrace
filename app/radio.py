"""Resolve band and frequencies from a channel number (3GPP TS 45.005, 36.101, 38.104).

OpenCellID does not publish channel numbers, so many towers legitimately have
none. In that case we return "unknown" instead of guessing.
"""

# band: (DL low MHz, N offset, N max, UL low MHz or None for TDD)
LTE = {
    1: (2110, 0, 599, 1920), 3: (1805, 1200, 1949, 1710), 5: (869, 2400, 2649, 824),
    8: (925, 3450, 3799, 880), 28: (758, 9210, 9659, 703),
    40: (2300, 38650, 39649, None), 41: (2496, 39650, 41589, None),
}
# band: (N low, N high, DL-UL spacing MHz or None for TDD)
NR = {
    "n28": (151600, 160600, 55), "n5": (173800, 178800, 45), "n8": (185000, 192000, 45),
    "n3": (361000, 376000, 95), "n1": (422000, 434000, 190), "n40": (460000, 480000, None),
    "n41": (499200, 537999, None), "n78": (620000, 653333, None), "n77": (620000, 680000, None),
}


def _result(band, dl, ul, duplex, note=""):
    return {"known": True, "band": band, "downlink_mhz": round(dl, 3),
            "uplink_mhz": round(ul, 3), "duplex": duplex, "note": note}


def unknown(note):
    return {"known": False, "band": None, "downlink_mhz": None, "uplink_mhz": None,
            "duplex": None, "note": note}


def resolve(radio, channel):
    if channel is None:
        return unknown("No channel number in the source record")
    radio, n = radio.upper(), int(channel)
    if radio == "LTE":
        for band, (low, off, top, ul) in LTE.items():
            if off <= n <= top:
                dl = low + 0.1 * (n - off)
                if ul is None:
                    return _result(f"B{band}", dl, dl, "TDD")
                return _result(f"B{band}", dl, ul + 0.1 * (n - off), "FDD")
    elif radio == "NR":
        hits = [b for b, (lo, hi, _) in NR.items() if lo <= n <= hi]
        if hits:
            dl = 0.005 * n if n < 600000 else 3000 + 0.015 * (n - 600000)
            gap = NR[hits[0]][2]
            note = "Channel is valid in more than one band" if len(hits) > 1 else ""
            return _result(" / ".join(hits), dl, dl - (gap or 0), "FDD" if gap else "TDD", note)
    elif radio == "GSM":
        if 0 <= n <= 124 or 975 <= n <= 1023:
            ul = 890 + 0.2 * (n if n <= 124 else n - 1024)
            return _result("GSM 900", ul + 45, ul, "FDD")
        if 512 <= n <= 885:
            ul = 1710.2 + 0.2 * (n - 512)
            return _result("DCS 1800", ul + 95, ul, "FDD", "Assumes DCS 1800, not PCS 1900")
    return unknown(f"{radio} channel {n} is outside the supported band table")
