"""Cut an OpenCellID download down to one area, ready to import as tower evidence.

    python -m app.opencellid 404.csv.gz --lat 13.0604 --lon 80.2496 --km 5 -o chennai.csv

Country files are too large to import whole. India uses the codes 404 and 405, so
give both files. Data: OpenCellID, CC BY-SA 4.0. Keep that credit when you share it.
"""
import argparse
import csv
import gzip
import io
import sys

from .synth import dist_m

COLUMNS = ["radio", "mcc", "net", "area", "cell", "unit", "lon", "lat", "range", "samples", "changeable", "created",
           "updated", "averageSignal"]


def rows(path):
    """Yield each tower as a dict. Accepts files with or without a header line, gzipped or not."""
    with open(path, "rb") as raw:
        packed = raw.read(2) == b"\x1f\x8b"
        raw.seek(0)
        f = io.TextIOWrapper(gzip.open(raw) if packed else raw, encoding="utf-8", newline="")
        names = COLUMNS
        for n, r in enumerate(csv.reader(f)):
            if n == 0 and r and r[0].strip().lower() == "radio":
                names = [x.strip() for x in r]
                continue
            yield dict(zip(names, r))


def crop(paths, lat, lon, km):
    for path in paths:
        for r in rows(path):
            try:
                if dist_m((lat, lon), (float(r["lat"]), float(r["lon"]))) <= km * 1000:
                    yield r
            except (KeyError, ValueError):
                continue


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m app.opencellid", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="+")
    p.add_argument("--lat", type=float, required=True)
    p.add_argument("--lon", type=float, required=True)
    p.add_argument("--km", type=float, default=5)
    p.add_argument("-o", "--out", required=True)
    a = p.parse_args(argv)
    count = 0
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in crop(a.files, a.lat, a.lon, a.km):
            w.writerow(r)
            count += 1
    if not count:
        sys.exit("No towers found in that area. Check the coordinates and the files")
    print(f"Saved {count} towers to {a.out}")


if __name__ == "__main__":
    main()
