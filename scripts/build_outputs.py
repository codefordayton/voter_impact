#!/usr/bin/env python3
"""build_outputs.py -- Join parsed voters with geocoded addresses into the
final map-ready outputs for a neighborhood.

Reads:  data/{prefix}_voters_full.csv
        data/{prefix}_address_coords.csv
Writes: data/{prefix}_voters_geocoded.csv  (voters_full + lat,lon,tier)
        data/{prefix}_voters.geojson       (one point Feature per geocoded address)
        data/{prefix}_voters_geojson.js    (window.VOTERS_GEOJSON = {...};)

Tier rule:  never  = no last_voted date
            lapsed = last_year <= 2020
            recent = last_year >= 2021

Per-address geojson properties (exactly): house, street, precinct, voters,
never, lapsed, recent, nonvoters, dominant, turnout.

'dominant' tie-break (matches the verified reference behavior exactly):
    - never wins any tie it's part of at the top
    - a lapsed/recent tie goes to lapsed if there's at least one never-voter
      in the household, else to recent
    - otherwise plain majority: whichever of lapsed/recent is strictly
      larger wins, UNLESS lapsed is strictly larger while there's at least
      one never-voter present, in which case never wins (a never-voter in
      the house outweighs a merely-lapsed majority, but never a recent one)
turnout = round(recent / voters, 3)

Usage:
    python3 build_outputs.py --prefix westside
"""
import argparse
import csv
import json
import os
from collections import OrderedDict, defaultdict

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

LAPSED_CUTOFF_YEAR = 2020


def tier_for(last_year):
    if not last_year:
        return "never"
    return "lapsed" if int(last_year) <= LAPSED_CUTOFF_YEAR else "recent"


def compute_dominant(never, lapsed, recent):
    if never >= lapsed and never >= recent:
        return "never"
    elif lapsed > recent:
        return "never" if never > 0 else "lapsed"
    elif lapsed == recent:
        return "lapsed" if never > 0 else "recent"
    else:
        return "recent"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prefix", required=True)
    args = ap.parse_args()
    prefix = args.prefix

    voters_path = os.path.join(DATA_DIR, f"{prefix}_voters_full.csv")
    coords_path = os.path.join(DATA_DIR, f"{prefix}_address_coords.csv")

    with open(voters_path, newline="", encoding="utf-8") as f:
        voters = list(csv.DictReader(f))
    with open(coords_path, newline="", encoding="utf-8") as f:
        coords_by_addr = {row["address"]: row for row in csv.DictReader(f)}

    # --- voters_geocoded.csv ---
    geocoded_rows = []
    excluded_missing_coords = 0
    for v in voters:
        c = coords_by_addr.get(v["address"])
        lat = c["lat"] if c else ""
        lon = c["lon"] if c else ""
        if not lat or not lon:
            excluded_missing_coords += 1
        tier = tier_for(v["last_year"])
        row = dict(v)
        row["lat"] = lat
        row["lon"] = lon
        row["tier"] = tier
        geocoded_rows.append(row)

    out_geocoded_path = os.path.join(DATA_DIR, f"{prefix}_voters_geocoded.csv")
    fieldnames = ["name", "house", "street", "zip", "address", "geo_street", "party",
                  "precinct", "last_voted", "last_year", "lat", "lon", "tier"]
    with open(out_geocoded_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(geocoded_rows)
    print(f"Wrote {len(geocoded_rows)} rows to {out_geocoded_path}")

    # --- group by address for the per-building geojson ---
    groups = OrderedDict()
    for v in voters:
        addr = v["address"]
        if addr not in groups:
            groups[addr] = {
                "house": v["house"], "street": v["street"], "precinct": v["precinct"],
                "never": 0, "lapsed": 0, "recent": 0,
            }
        g = groups[addr]
        g[tier_for(v["last_year"])] += 1

    features = []
    tier_totals_by_precinct = defaultdict(lambda: {"never": 0, "lapsed": 0, "recent": 0, "voters": 0})
    tier_totals_overall = {"never": 0, "lapsed": 0, "recent": 0, "voters": 0}

    # preserve address_coords id order so building output order is stable
    coord_rows = sorted(coords_by_addr.values(), key=lambda r: int(r["id"]))
    for c in coord_rows:
        addr = c["address"]
        g = groups.get(addr)
        if g is None:
            continue
        if not c["lat"] or not c["lon"]:
            continue  # excluded_missing_coords already counted above
        never, lapsed, recent = g["never"], g["lapsed"], g["recent"]
        voters_here = never + lapsed + recent
        nonvoters = never + lapsed
        dominant = compute_dominant(never, lapsed, recent)
        turnout = round(recent / voters_here, 3) if voters_here else 0
        precinct = g["precinct"]

        tier_totals_by_precinct[precinct]["never"] += never
        tier_totals_by_precinct[precinct]["lapsed"] += lapsed
        tier_totals_by_precinct[precinct]["recent"] += recent
        tier_totals_by_precinct[precinct]["voters"] += voters_here
        tier_totals_overall["never"] += never
        tier_totals_overall["lapsed"] += lapsed
        tier_totals_overall["recent"] += recent
        tier_totals_overall["voters"] += voters_here

        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(c["lon"]), float(c["lat"])]},
            "properties": {
                "house": g["house"],
                "street": g["street"],
                "precinct": precinct,
                "voters": voters_here,
                "never": never,
                "lapsed": lapsed,
                "recent": recent,
                "nonvoters": nonvoters,
                "dominant": dominant,
                "turnout": turnout,
            },
        })

    geojson = {"type": "FeatureCollection", "features": features}

    out_geojson_path = os.path.join(DATA_DIR, f"{prefix}_voters.geojson")
    with open(out_geojson_path, "w", encoding="utf-8") as f:
        json.dump(geojson, f)
    print(f"Wrote {len(features)} features to {out_geojson_path}")

    out_js_path = os.path.join(DATA_DIR, f"{prefix}_voters_geojson.js")
    with open(out_js_path, "w", encoding="utf-8") as f:
        f.write("window.VOTERS_GEOJSON = ")
        json.dump(geojson, f)
        f.write(";\n")
    print(f"Wrote {out_js_path}")

    # --- summary ---
    print(f"\nVoters excluded for missing coords: {excluded_missing_coords}")
    print("\n=== Tier totals per precinct ===")
    header = f"{'precinct':<10} {'voters':>8} {'never':>8} {'lapsed':>8} {'recent':>8}"
    print(header)
    print("-" * len(header))
    for precinct in sorted(tier_totals_by_precinct):
        t = tier_totals_by_precinct[precinct]
        print(f"{precinct:<10} {t['voters']:>8} {t['never']:>8} {t['lapsed']:>8} {t['recent']:>8}")
    print("-" * len(header))
    t = tier_totals_overall
    print(f"{'TOTAL':<10} {t['voters']:>8} {t['never']:>8} {t['lapsed']:>8} {t['recent']:>8}")


if __name__ == "__main__":
    main()
