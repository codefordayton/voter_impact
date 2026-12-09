#!/usr/bin/env python3
"""sos_geocode.py -- Geocode every unique residential address in
data/{prefix}_voters.csv with the Census Bureau batch geocoder, keeping an
address-keyed cache so re-imports only geocode addresses that are new.

Only street address / city / state / ZIP are sent -- no names, no IDs.

Reads:  data/{prefix}_voters.csv
Writes: data/{prefix}_geocode_cache.csv   address,city,zip,lat,lon,match
        (match = Exact | Non_Exact | nominatim | No_Match)

Usage:
    python3 scripts/sos_geocode.py --prefix dayton
    python3 scripts/sos_geocode.py --prefix dayton --nominatim 500   # also try OSM for up to 500 misses
    python3 scripts/sos_geocode.py --prefix dayton --retry-misses
"""
import argparse
import csv
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from geocode_addresses import DATA_DIR, census_batch_geocode, parse_census_raw, nominatim_lookup  # noqa: E402

CHUNK = 5000
FIELDS = ["address", "city", "zip", "lat", "lon", "match"]


def load_cache(path):
    cache = {}
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                cache[(r["address"], r["city"], r["zip"])] = r
    return cache


def save_cache(path, cache):
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for k in sorted(cache):
            w.writerow(cache[k])
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--retry-misses", action="store_true", help="re-send cached No_Match addresses to Census")
    ap.add_argument("--nominatim", type=int, default=0, metavar="N",
                    help="after Census, try OpenStreetMap Nominatim (1 req/sec) for up to N misses, busiest addresses first")
    args = ap.parse_args()

    voters = os.path.join(DATA_DIR, f"{args.prefix}_voters.csv")
    cache_path = os.path.join(DATA_DIR, f"{args.prefix}_geocode_cache.csv")
    cache = load_cache(cache_path)

    counts = {}
    with open(voters, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            k = (r["address"], r["city"], r["zip"])
            counts[k] = counts.get(k, 0) + 1
    todo = [k for k in counts if k not in cache or (args.retry_misses and cache[k]["match"] == "No_Match")]
    print(f"{len(counts):,} unique addresses; {len(counts) - len(todo):,} cached; {len(todo):,} to geocode")

    for start in range(0, len(todo), CHUNK):
        part = todo[start:start + CHUNK]
        rows = [[i, k[0], k[1], "OH", k[2]] for i, k in enumerate(part)]
        raw = ""
        for attempt in range(3):
            try:
                raw = census_batch_geocode(rows, f"{args.prefix}_{start}")
                if raw.count("\n") >= len(part) * 0.9:
                    break
                print(f"  short response ({raw.count(chr(10))} lines), retrying...")
            except Exception as e:  # timeouts, curl failures
                print(f"  attempt {attempt + 1} failed: {e}")
            time.sleep(5)
        matches = parse_census_raw(raw)
        answered = {row[0] for row in csv.reader(raw.splitlines()) if row}
        hit = 0
        for i, k in enumerate(part):
            if str(i) in matches:
                lat, lon, mt = matches[str(i)]
                cache[k] = dict(zip(FIELDS, [k[0], k[1], k[2], lat, lon, mt]))
                hit += 1
            elif str(i) in answered:  # only cache a miss if Census actually answered for it
                cache[k] = dict(zip(FIELDS, [k[0], k[1], k[2], "", "", "No_Match"]))
        save_cache(cache_path, cache)
        print(f"  chunk {start // CHUNK + 1}: {hit:,}/{len(part):,} matched")

    if args.nominatim:
        misses = sorted((k for k in counts if cache.get(k, {}).get("match") == "No_Match"),
                        key=lambda k: -counts[k])[:args.nominatim]
        print(f"Nominatim fallback for {len(misses)} addresses...")
        for n, k in enumerate(misses, 1):
            got = nominatim_lookup(f"{k[0]}, {k[1]}, OH {k[2]}")
            time.sleep(1.0)
            if got:
                cache[k].update(lat=got[0], lon=got[1], match="nominatim")
            if n % 50 == 0:
                save_cache(cache_path, cache)
        save_cache(cache_path, cache)

    ok = sum(1 for k in counts if cache.get(k, {}).get("lat"))
    v_ok = sum(c for k, c in counts.items() if cache.get(k, {}).get("lat"))
    total_v = sum(counts.values())
    print(f"\nGeocoded {ok:,}/{len(counts):,} addresses ({100 * ok / len(counts):.1f}%), "
          f"covering {v_ok:,}/{total_v:,} voters ({100 * v_ok / total_v:.1f}%)")


if __name__ == "__main__":
    main()
