#!/usr/bin/env python3
"""geocode_addresses.py -- Geocode the unique street addresses for a
neighborhood's voters, using the Census Bureau batch geocoder with a
Nominatim (OpenStreetMap) fallback for anything the Census geocoder can't
resolve (ties, no-match, or genuinely absent from Census TIGER).

Reads:  data/{prefix}_voters_full.csv
Writes: data/{prefix}_unique_addresses.csv        (one row per building)
        data/{prefix}_census_geocoder_input.csv   (id,street,city,state,zip)
        data/{prefix}_census_geocoded_raw.csv     (raw Census batch response)
        data/{prefix}_address_coords.csv          (id,address,precinct,voters_here,nonvoters_here,lat,lon,match_type)
        data/{prefix}_geocode_unmatched.csv       (id,address -- still unresolved after Nominatim)

Usage:
    python3 geocode_addresses.py --prefix westside
    python3 geocode_addresses.py --prefix westside --skip-census-if-cached
"""
import argparse
import csv
import io
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections import OrderedDict

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

CENSUS_BATCH_URL = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "voterimpact-gotv-geocoder"
CENSUS_BATCH_LIMIT = 10000
NOMINATIM_DELAY_SEC = 1.0

ADDRESS_RE = re.compile(r"^(?P<geo_street>.+?),\s*(?P<city>.+?)\s+(?P<state>[A-Z]{2})\s*(?P<zip>\d{5})?$")


def split_address(address):
    m = ADDRESS_RE.match(address)
    if not m:
        raise ValueError(f"Could not split address: {address!r}")
    return m.group("geo_street"), m.group("city"), m.group("state"), m.group("zip") or ""


def build_unique_addresses(prefix):
    voters_path = os.path.join(DATA_DIR, f"{prefix}_voters_full.csv")
    with open(voters_path, newline="", encoding="utf-8") as f:
        voters = list(csv.DictReader(f))

    groups = OrderedDict()
    for v in voters:
        addr = v["address"]
        if addr not in groups:
            groups[addr] = {
                "address": addr,
                "street": v["street"],
                "zip": v["zip"],
                "precinct": v["precinct"],
                "rows": [],
            }
        groups[addr]["rows"].append(v)

    unique_rows = []
    for i, (addr, g) in enumerate(groups.items(), start=1):
        rows = g["rows"]
        voters_here = len(rows)
        nonvoters_here = 0
        for r in rows:
            if not r["last_voted"]:
                nonvoters_here += 1
            elif r["last_year"] and int(r["last_year"]) <= 2020:
                nonvoters_here += 1
        unique_rows.append(
            {
                "id": i,
                "address": addr,
                "street": g["street"],
                "zip": g["zip"],
                "precinct": g["precinct"],
                "voters_here": voters_here,
                "nonvoters_here": nonvoters_here,
            }
        )

    out_path = os.path.join(DATA_DIR, f"{prefix}_unique_addresses.csv")
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["id", "address", "street", "zip", "precinct", "voters_here", "nonvoters_here"])
        w.writeheader()
        w.writerows(unique_rows)
    print(f"Wrote {len(unique_rows)} unique addresses to {out_path}")
    return unique_rows


def build_census_input(prefix, unique_rows):
    input_rows = []
    for r in unique_rows:
        geo_street, city, state, zip_code = split_address(r["address"])
        input_rows.append([r["id"], geo_street, city, state, zip_code or r["zip"]])

    out_path = os.path.join(DATA_DIR, f"{prefix}_census_geocoder_input.csv")
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerows(input_rows)
    print(f"Wrote {len(input_rows)} rows to {out_path}")
    return input_rows


def chunk(seq, size):
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


def census_batch_geocode(input_rows, prefix):
    """POST the input rows to the Census batch geocoder via curl (multipart
    file upload), chunking at CENSUS_BATCH_LIMIT rows. Returns combined raw
    CSV text."""
    raw_chunks = []
    chunks = list(chunk(input_rows, CENSUS_BATCH_LIMIT))
    for ci, rows in enumerate(chunks, start=1):
        buf = io.StringIO()
        csv.writer(buf).writerows(rows)
        tmp_path = os.path.join(DATA_DIR, f".{prefix}_census_batch_{ci}.csv")
        with open(tmp_path, "w", newline="", encoding="utf-8") as f:
            f.write(buf.getvalue())
        print(f"  POSTing chunk {ci}/{len(chunks)} ({len(rows)} addresses) to Census batch geocoder...")
        try:
            result = subprocess.run(
                [
                    "curl", "-s", "-X", "POST",
                    "-F", "benchmark=Public_AR_Current",
                    "-F", f"addressFile=@{tmp_path};type=text/csv",
                    CENSUS_BATCH_URL,
                ],
                capture_output=True, text=True, timeout=600, check=True,
            )
        finally:
            os.remove(tmp_path)
        raw_chunks.append(result.stdout)
    return "\n".join(raw_chunks)


def parse_census_raw(raw_text):
    """Return dict id -> (lat, lon, match_type) for Exact/Non_Exact matches."""
    matches = {}
    reader = csv.reader(io.StringIO(raw_text))
    for row in reader:
        if not row:
            continue
        rid = row[0]
        status = row[2] if len(row) > 2 else ""
        if status == "Match":
            match_type = row[3]
            coords = row[5] if len(row) > 5 else ""
            if coords and "," in coords:
                lon_s, lat_s = coords.split(",", 1)
                matches[rid] = (lat_s, lon_s, match_type)
    return matches


def nominatim_lookup(address):
    params = urllib.parse.urlencode({"q": address, "format": "json", "limit": "1"})
    url = f"{NOMINATIM_URL}?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            import json
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"  Nominatim error for {address!r}: {e}", file=sys.stderr)
        return None
    if not data:
        return None
    return data[0]["lat"], data[0]["lon"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--skip-census-if-cached", action="store_true",
                     help="Reuse an existing {prefix}_census_geocoded_raw.csv instead of re-POSTing, "
                          "and skip Nominatim for addresses already present in {prefix}_address_coords.csv")
    args = ap.parse_args()
    prefix = args.prefix

    unique_rows = build_unique_addresses(prefix)
    input_rows = build_census_input(prefix, unique_rows)

    raw_path = os.path.join(DATA_DIR, f"{prefix}_census_geocoded_raw.csv")
    if args.skip_census_if_cached and os.path.exists(raw_path):
        print(f"--skip-census-if-cached: reusing existing {raw_path}")
        with open(raw_path, encoding="utf-8") as f:
            raw_text = f.read()
    else:
        raw_text = census_batch_geocode(input_rows, prefix)
        with open(raw_path, "w", encoding="utf-8") as f:
            f.write(raw_text)
        print(f"Wrote raw Census response to {raw_path}")

    census_matches = parse_census_raw(raw_text)

    # cached address_coords (for --skip-census-if-cached / offline nominatim skip)
    coords_path = os.path.join(DATA_DIR, f"{prefix}_address_coords.csv")
    cached_coords = {}
    if args.skip_census_if_cached and os.path.exists(coords_path):
        with open(coords_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                cached_coords[row["id"]] = row
        print(f"--skip-census-if-cached: loaded {len(cached_coords)} cached rows from {coords_path}")

    results = []
    unmatched_after_census = []
    for r in unique_rows:
        rid = str(r["id"])
        if rid in census_matches:
            lat, lon, match_type = census_matches[rid]
            results.append({**r, "lat": lat, "lon": lon, "match_type": match_type})
        else:
            unmatched_after_census.append(r)

    n_census_matched = len(results)
    n_nominatim_matched = 0
    n_still_unmatched = 0
    final_unmatched = []

    for r in unmatched_after_census:
        rid = str(r["id"])
        if rid in cached_coords and cached_coords[rid].get("lat"):
            c = cached_coords[rid]
            results.append({**r, "lat": c["lat"], "lon": c["lon"], "match_type": c["match_type"]})
            n_nominatim_matched += 1
            continue
        if rid in cached_coords and cached_coords[rid].get("match_type") == "Unmatched":
            results.append({**r, "lat": "", "lon": "", "match_type": "Unmatched"})
            n_still_unmatched += 1
            final_unmatched.append(r)
            continue

        looked_up = nominatim_lookup(r["address"])
        time.sleep(NOMINATIM_DELAY_SEC)
        if looked_up:
            lat, lon = looked_up
            results.append({**r, "lat": lat, "lon": lon, "match_type": "nominatim-exact"})
            n_nominatim_matched += 1
        else:
            results.append({**r, "lat": "", "lon": "", "match_type": "Unmatched"})
            n_still_unmatched += 1
            final_unmatched.append(r)

    results.sort(key=lambda r: r["id"])

    out_path = os.path.join(DATA_DIR, f"{prefix}_address_coords.csv")
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f, fieldnames=["id", "address", "precinct", "voters_here", "nonvoters_here", "lat", "lon", "match_type"]
        )
        w.writeheader()
        for r in results:
            w.writerow({
                "id": r["id"], "address": r["address"], "precinct": r["precinct"],
                "voters_here": r["voters_here"], "nonvoters_here": r["nonvoters_here"],
                "lat": r["lat"], "lon": r["lon"], "match_type": r["match_type"],
            })
    print(f"Wrote {len(results)} rows to {out_path}")

    unmatched_path = os.path.join(DATA_DIR, f"{prefix}_geocode_unmatched.csv")
    with open(unmatched_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        for r in final_unmatched:
            w.writerow([r["id"], r["address"]])
    print(f"Wrote {len(final_unmatched)} unresolved addresses to {unmatched_path}")

    total = len(unique_rows)
    print("\n=== geocode_addresses match-rate summary ===")
    print(f"total unique addresses : {total}")
    print(f"census matched         : {n_census_matched} ({100.0*n_census_matched/total:.1f}%)")
    print(f"nominatim matched      : {n_nominatim_matched} ({100.0*n_nominatim_matched/total:.1f}%)")
    print(f"still unmatched        : {n_still_unmatched} ({100.0*n_still_unmatched/total:.1f}%)")


if __name__ == "__main__":
    main()
