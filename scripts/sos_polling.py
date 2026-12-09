#!/usr/bin/env python3
"""sos_polling.py -- Load the Board of Elections precinct list (polling
place name + address for every precinct, with registered-voter counts by
party) and geocode each polling place.

The county GIS precinct layer carries a polling-place code, but it is out of
date (49 codes for Dayton against 36 actual places), so when this file is
present sos_build.py uses it for the "polling place" grouping instead.

Reads:  the BOE CSV you pass. Expected columns:
          precinct, precname, pollplace, polladdress, DEM, REP, NON, ..., TOTAL
Writes: data/{prefix}_polling.csv   one row per precinct:
          precinct ("1-A"), place, address, lat, lon,
          boe_registered, boe_dem, boe_rep, boe_lib, boe_non
        lat/lon already in that file are kept, so a hand-corrected pin
        survives a re-run.

Usage:
    python3 scripts/sos_polling.py ~/Downloads/precinctcounts.csv --prefix dayton
"""
import argparse
import csv
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from geocode_addresses import DATA_DIR, census_batch_geocode, parse_census_raw, nominatim_lookup  # noqa: E402

PRECINCT_RE = re.compile(r"^(?P<jur>.+?)\s+(?P<ward>\d{1,2})-(?P<letter>[A-Z])$")
FIELDS = ["precinct", "place", "address", "lat", "lon",
          "boe_registered", "boe_dem", "boe_rep", "boe_lib", "boe_non"]
SMALL = {"Of", "The", "And", "For"}
CUT = {"CHUR": "Church", "CH": "Church", "C": "Church", "ACTIVIT": "Activities"}  # known 30-character cut-offs
WHOLE = {"SCHOOL", "CHRIST", "CHURCH", "CENTER", "LIBRARY", "HALL"}


def nice(name):
    """BOE names are upper case and cut off at 30 characters."""
    raw = name.strip().split()
    cut = len(name.strip()) >= 30
    words = [w.capitalize() if not re.match(r"^(VFW|UWUA|#?\d+.*)$", w) else w for w in raw]
    if cut and raw[-1] in CUT:
        words[-1], cut = CUT[raw[-1]], False
    out = " ".join(w.lower() if i and w in SMALL else w for i, w in enumerate(words))
    return out + ("…" if cut and raw[-1] not in WHOLE else "")


def split_address(addr):
    """'1630 MIAMI CHAPEL DR DAYTON, OHIO 45417' -> (street, city, zip)"""
    a = " ".join(addr.replace(",", " ").split())
    m = re.search(r"\s(\d{5})$", a)
    zip5 = m.group(1) if m else ""
    a = re.sub(r"\s\d{5}$", "", a)
    a = re.sub(r"\s(OH|OHIO)$", "", a)
    street, _, city = a.rpartition(" ")
    return street.replace(".", ""), city, zip5


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("boe_file")
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--jurisdiction", default="DAYTON", help="precinct name prefix to keep")
    args = ap.parse_args()
    out_path = os.path.join(DATA_DIR, f"{args.prefix}_polling.csv")

    known = {}
    if os.path.exists(out_path):
        for r in csv.DictReader(open(out_path, newline="", encoding="utf-8")):
            if r["lat"]:
                known[r["address"]] = (r["lat"], r["lon"])

    rows = []
    for r in csv.DictReader(open(args.boe_file, newline="", encoding="latin-1")):
        m = PRECINCT_RE.match(r["precname"].strip())
        if not m or m.group("jur") != args.jurisdiction:
            continue
        num = lambda k: int(r.get(k) or 0)  # noqa: E731
        rows.append({"precinct": f"{int(m.group('ward'))}-{m.group('letter')}", "place": nice(r["pollplace"]),
                     "address": " ".join(r["polladdress"].split()), "lat": "", "lon": "",
                     "boe_registered": num("TOTAL"), "boe_dem": num("DEM"), "boe_rep": num("REP"),
                     "boe_lib": num("LIB"), "boe_non": num("NON")})
    if not rows:
        sys.exit(f"No precincts named '{args.jurisdiction} <ward>-<letter>' in {args.boe_file}")

    todo = sorted({r["address"] for r in rows} - set(known))
    if todo:
        batch = [[i, *split_address(a)[:2], "OH", split_address(a)[2]] for i, a in enumerate(todo)]
        matches = parse_census_raw(census_batch_geocode(batch, f"{args.prefix}_polling"))
        for i, a in enumerate(todo):
            if str(i) in matches:
                known[a] = matches[str(i)][:2]
            else:
                street, city, zip5 = split_address(a)
                got = nominatim_lookup(f"{street}, {city}, OH {zip5}")
                time.sleep(1.0)
                if got:
                    known[a] = got[:2]
                else:
                    print(f"  NOT FOUND -- add lat/lon by hand in {out_path}: {a}")
    for r in rows:
        if r["address"] in known:
            r["lat"], r["lon"] = known[r["address"]]

    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    places = {r["address"] for r in rows}
    print(f"{len(rows)} precincts at {len(places)} polling places "
          f"({sum(1 for a in places if a in known)} located); "
          f"BOE registered total {sum(r['boe_registered'] for r in rows):,}")
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main()
