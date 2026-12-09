#!/usr/bin/env python3
"""sos_build.py -- Turn the slim voter table + geocodes into the map's data
files: per-election turnout aggregated to precincts, neighborhoods and a
hex grid of "blocks", plus an optional door-level file.

Reads:  data/{prefix}_voters.csv            (sos_import.py)
        data/{prefix}_elections.json        (sos_import.py)
        data/{prefix}_import_meta.json      (sos_import.py)
        data/{prefix}_geocode_cache.csv     (sos_geocode.py)
        data/{prefix}_precincts.geojson     (sos_boundaries.py)
        data/{prefix}_neighborhoods.geojson (sos_boundaries.py)
        interventions/{prefix}_interventions.csv   (hand-maintained)
Writes: data/{prefix}_data.js    window.VI_DATA  -- aggregates only, no addresses
        data/{prefix}_doors.js   window.VI_DOORS -- one record per address (sensitive)
        data/{prefix}_precinct_turnout.csv        -- flat table for spreadsheets

How the numbers are defined (also shown on the map's "About" panel):
  eligible(e) = registered on/before election e (or has a vote recorded in e)
  voted(e)    = any mark in that election's column
  first(e)    = voted in e and it is the earliest vote in their whole history
  newreg(e)   = registered in the 365 days up to e
Everything is computed from people registered in the city TODAY, at their
CURRENT address. See README for what that does and doesn't mean.

Usage:
    python3 scripts/sos_build.py --prefix dayton
    python3 scripts/sos_build.py --prefix dayton --since 2020-11-01 --hex 120
"""
import argparse
import csv
import datetime as dt
import glob
import json
import math
import os
import re
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")

AGE_GROUPS = [("all", "All voters"), ("u30", "Under 30"), ("30-49", "30-49"), ("50-64", "50-64"), ("65+", "65+")]
NM = 4  # metrics per (group, election): eligible, voted, first-time, new registration
MONTHS = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def age_group(age):
    if age < 30:
        return 1
    if age < 50:
        return 2
    if age < 65:
        return 3
    return 4


def election_label(eid, typ):
    y, m = int(eid[:4]), int(eid[5:7])
    kind = typ.capitalize()
    if typ == "GENERAL":
        flavor = "presidential" if y % 4 == 0 else "midterm" if y % 2 == 0 else "municipal"
    elif typ == "PRIMARY":
        flavor = "presidential" if y % 4 == 0 else "midterm" if y % 2 == 0 else "municipal"
    else:
        flavor = "special"
    return f"{MONTHS[m]} {y} {kind}", flavor


CONTEST_KEYS = [("president", r"president", "President"), ("governor", r"governor", "Governor"),
                ("ussenate", r"u\.?s\.? senat|^senate$", "U.S. Senate"),
                ("congress", r"congress|^rep district", "U.S. House (10th District)"),
                ("ag", r"attorney general", "Attorney General"), ("auditor", r"auditor of state", "Auditor of State"),
                ("sos", r"secretary of state", "Secretary of State"), ("treasurer", r"treasurer of state", "Treasurer of State")]
PARTIES = ("DEM", "REP", "LIB")


def load_official(path, pids, wards):
    """One data/results/{prefix}_{date}.csv (from boe_results.py) -> registered, ballots and
    party votes per precinct, in the order of pids. Only partisan contests every precinct voted in.
    In a primary the contest is which party's ballot voters asked for.
    If the election was run on different precinct lines (Dayton before 2022) the numbers are
    added up by ward instead, in the order of wards, and marked "by": "ward"."""
    stats = defaultdict(dict)
    contests, order = {}, []
    for r in csv.DictReader(open(path, newline="", encoding="utf-8")):
        c, p, v = r["contest"], r["precinct"], int(r["votes"])
        if c == "_statistics":
            stats[r["choice"]][p] = v
            continue
        if c not in contests:
            contests[c] = {"tot": {}, "v": {k: defaultdict(int) for k in PARTIES}, "seen": set()}
            order.append(c)
        if r["choice"] == "Total Votes Cast":
            contests[c]["tot"][p] = v
        elif r["party"] in PARTIES:
            contests[c]["v"][r["party"]][p] += v
            contests[c]["seen"].add(r["party"])
    reg, bal = stats["registered"], stats["ballots"]
    by_ward = set(reg) != set(pids)
    if by_ward:
        print(f"  official results {os.path.basename(path)}: precinct lines differ from the map "
              f"(not in it: {sorted(set(reg) - set(pids))}; missing: {sorted(set(pids) - set(reg))}) -> kept by ward")

    def arr(d):
        if not by_ward:
            return [d.get(p, 0) for p in pids]
        w = defaultdict(int)
        for p, v in d.items():
            w[p.split("-")[0]] += v
        return [w[x] for x in wards]

    out = []
    pb = {k: stats.get("ballots_" + k.lower(), {}) for k in PARTIES}
    pb = {k: d for k, d in pb.items() if sum(d.values())}
    if len(pb) >= 2:
        out.append({"name": "Primary ballot chosen", "key": "ballot", "parties": list(pb),
                    "v": {k: arr(d) for k, d in pb.items()}, "tot": arr(bal)})
    for c in order:
        d = contests[c]
        if len(d["seen"]) < 2 or set(d["tot"]) != set(reg):
            continue
        key, name = re.sub(r"[^a-z0-9]", "", c.lower()), c
        for k, rx, nice in CONTEST_KEYS:
            if re.search(rx, c, re.I):
                key, name = k, nice
                break
        out.append({"name": name, "key": key, "parties": [k for k in PARTIES if k in d["seen"]],
                    "v": {k: arr(d["v"][k]) for k in PARTIES if k in d["seen"]},
                    "tot": arr(d["tot"])})
    rank = {k: i for i, (k, _, _) in enumerate(CONTEST_KEYS)}
    out.sort(key=lambda c: rank.get(c["key"], 99))
    res = {"reg": arr(reg), "bal": arr(bal), "contests": out}
    if by_ward:
        res["by"] = "ward"
    return res


def point_in_ring(x, y, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def polygons_of(geom):
    return [geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"]


class Locator:
    """Point-in-polygon lookup with bounding-box prefilter."""

    def __init__(self, features, key):
        self.items = []
        for f in features:
            for poly in polygons_of(f["geometry"]):
                xs = [p[0] for p in poly[0]]
                ys = [p[1] for p in poly[0]]
                self.items.append((min(xs), min(ys), max(xs), max(ys), poly, f["properties"][key]))

    def find(self, lon, lat):
        for x0, y0, x1, y1, poly, name in self.items:
            if x0 <= lon <= x1 and y0 <= lat <= y1 and point_in_ring(lon, lat, poly[0]) \
                    and not any(point_in_ring(lon, lat, h) for h in poly[1:]):
                return name
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--since", default="2020-11-01", help="first election to include")
    ap.add_argument("--hex", type=float, default=120.0, help="hex 'block' size: center-to-corner, metres")
    ap.add_argument("--min-share", type=float, default=0.01,
                    help="drop elections where fewer than this share of voters have a vote (not held citywide)")
    args = ap.parse_args()
    P = lambda name: os.path.join(DATA_DIR, f"{args.prefix}_{name}")  # noqa: E731

    meta = json.load(open(P("import_meta.json")))
    all_elections = json.load(open(P("elections.json")))
    n_city = meta["city_rows"]
    elections = []
    for e in all_elections:
        if e["id"] < args.since:
            continue
        held = e["votes"] >= args.min_share * n_city
        pending = e["pending"] and e["type"] in ("GENERAL", "PRIMARY")
        if held or pending:
            label, flavor = election_label(e["id"], e["type"])
            elections.append({"id": e["id"], "type": e["type"], "col": e["col"], "label": label,
                              "flavor": flavor, "pending": bool(pending and not held)})
    NE = len(elections)
    edates = [dt.date.fromisoformat(e["id"]) for e in elections]
    eyear_before = [(d - dt.timedelta(days=365)).isoformat() for d in edates]
    posted = [e["id"] for e in elections if not e["pending"]]
    latest = dt.date.fromisoformat(posted[-1])
    lapsed_cutoff = latest.replace(year=latest.year - 4).isoformat()
    print(f"{NE} elections:", ", ".join(e["label"] + ("*" if e["pending"] else "") for e in elections))

    # --- geography lookups
    geo = {}
    cache_path = P("geocode_cache.csv")
    if os.path.exists(cache_path):
        for r in csv.DictReader(open(cache_path, newline="", encoding="utf-8")):
            if r["lat"]:
                geo[(r["address"], r["city"], r["zip"])] = (float(r["lat"]), float(r["lon"]))
    precincts = json.load(open(P("precincts.geojson")))
    hoods = json.load(open(P("neighborhoods.geojson")))
    hood_loc = Locator(hoods["features"], "name")

    lat0, lon0 = 39.76, -84.19
    kx, ky = 111320.0 * math.cos(math.radians(lat0)), 110540.0
    S = args.hex

    def hex_of(lat, lon):
        x, y = (lon - lon0) * kx, (lat - lat0) * ky
        q = (math.sqrt(3) / 3 * x - y / 3) / S
        r = (2 / 3 * y) / S
        s = -q - r
        rq, rr, rs = round(q), round(r), round(s)
        dq, dr, ds = abs(rq - q), abs(rr - r), abs(rs - s)
        if dq > dr and dq > ds:
            rq = -rr - rs
        elif dr > ds:
            rr = -rq - rs
        return rq, rr

    width = len(AGE_GROUPS) * NE * NM
    new = lambda: [0] * width  # noqa: E731
    agg = {"precinct": defaultdict(new), "hood": defaultdict(new), "hex": defaultdict(new)}
    static = {"precinct": defaultdict(lambda: [0, 0, 0, 0]), "hood": defaultdict(lambda: [0, 0, 0, 0]),
              "hex": defaultdict(lambda: [0, 0, 0, 0])}  # registered, never, lapsed, active
    doors = {}
    addr_info = {}
    n_voters = n_geo = 0

    with open(P("voters.csv"), newline="", encoding="utf-8") as f:
        for v in csv.DictReader(f):
            n_voters += 1
            key = (v["address"], v["city"], v["zip"])
            if key not in addr_info:
                ll = geo.get(key)
                addr_info[key] = (ll, hood_loc.find(ll[1], ll[0]) if ll else None, hex_of(*ll) if ll else None)
            ll, hood, hx = addr_info[key]
            units = [("precinct", v["precinct"])]
            if ll:
                n_geo += 1
                units.append(("hood", hood or "(outside mapped neighborhoods)"))
                units.append(("hex", hx))
                d = doors.get(key)
                if d is None:
                    d = doors[key] = {"ll": ll, "n": 0, "E": [0] * NE, "V": [0] * NE, "pc": v["precinct"]}
                d["n"] += 1
            tier = 1 if not v["last_voted"] else 2 if v["last_voted"] < lapsed_cutoff else 3
            for lvl, uid in units:
                st = static[lvl][uid]
                st[0] += 1
                st[tier] += 1
            by = int(v["birth_year"]) if v["birth_year"].isdigit() else 0
            reg = v["reg_date"]
            for i, e in enumerate(elections):
                voted = bool(v[e["col"]])
                if not (voted or (reg and reg <= e["id"])):
                    continue
                first = voted and v["first_voted"] == e["id"]
                newreg = bool(reg) and eyear_before[i] < reg <= e["id"]
                groups = (0, age_group(edates[i].year - by)) if by else (0,)
                for lvl, uid in units:
                    row = agg[lvl][uid]
                    for g in groups:
                        o = (g * NE + i) * NM
                        row[o] += 1
                        row[o + 1] += voted
                        row[o + 2] += first
                        row[o + 3] += newreg
                if ll:
                    d["E"][i] += 1
                    d["V"][i] += voted

    # --- interventions (hand-maintained CSV; optional)
    interventions = []
    ipath = os.path.join(ROOT, "interventions", f"{args.prefix}_interventions.csv")
    if os.path.exists(ipath):
        for r in csv.DictReader(open(ipath, newline="", encoding="utf-8")):
            if not r.get("lat") or not r.get("lon"):
                print(f"  intervention skipped (no lat/lon): {r.get('name')}")
                continue
            interventions.append({
                "name": r["name"], "partner": r.get("partner", ""), "type": r.get("type", ""),
                "address": r.get("address", ""), "ll": [float(r["lat"]), float(r["lon"])],
                "start": r.get("start", ""), "end": r.get("end", ""), "notes": r.get("notes", ""),
                "example": r.get("example", "").strip() in ("1", "true", "yes"),
            })

    # --- assemble
    pmeta = {f["properties"]["precinct"]: f["properties"] for f in precincts["features"]}

    # --- polling places from the Board of Elections list (sos_polling.py); replaces the
    #     out-of-date polling codes that come with the county GIS precinct layer
    polls = []
    if os.path.exists(P("polling.csv")):
        by_place = {}
        for r in csv.DictReader(open(P("polling.csv"), newline="", encoding="utf-8")):
            if r["precinct"] not in pmeta:
                print(f"  polling list precinct not on the map: {r['precinct']}")
                continue
            pmeta[r["precinct"]]["poll"] = r["place"]
            pl = by_place.setdefault(r["place"], {"name": r["place"], "address": re.sub(r"\b(Oh|Ohio)\b", "OH", r["address"].title()),
                                                  "ll": [round(float(r["lat"]), 5), round(float(r["lon"]), 5)] if r["lat"] else None,
                                                  "precincts": []})
            pl["precincts"].append(r["precinct"])
        polls = list(by_place.values())
        missing = [p for p in pmeta if not any(p in pl["precincts"] for pl in polls)]
        if missing:
            print(f"  precincts with no polling place in the BOE list: {missing}")
    pids = [f["properties"]["precinct"] for f in precincts["features"]]
    hids = sorted(agg["hood"])
    xids = sorted(agg["hex"])

    # --- official Board of Elections results (boe_results.py), if any have been imported
    official = []
    owards = sorted({pmeta[p]["ward"] for p in pids}, key=int)
    for path in sorted(glob.glob(os.path.join(DATA_DIR, "results", f"{args.prefix}_*.csv"))):
        eid = os.path.basename(path)[len(args.prefix) + 1:-4]
        typ = "GENERAL" if eid[5:7] == "11" else "SPECIAL" if eid == "2023-08-08" else "PRIMARY"
        label, flavor = election_label(eid, typ)
        o = load_official(path, pids, owards)
        official.append({"id": eid, "label": label, "flavor": f"{typ.lower()}-{flavor}", **o})
        print(f"  official {label}: {sum(o['bal']):,} ballots / {sum(o['reg']):,} registered; "
              f"contests: {', '.join(c['name'] for c in o['contests'][:4])}{'...' if len(o['contests']) > 4 else ''}")

    def level(ids, lvl, extra=None):
        out = {"ids": [list(i) if isinstance(i, tuple) else i for i in ids],
               "d": [agg[lvl][i] for i in ids], "s": [static[lvl][i] for i in ids]}
        if extra:
            out.update(extra)
        return out

    data = {
        "meta": {
            **meta, "built": dt.date.today().isoformat(), "voters": n_voters, "geocoded_voters": n_geo,
            "addresses": len(addr_info), "geocoded_addresses": len(doors),
            "poll_names": bool(polls),
            "lapsed_cutoff": lapsed_cutoff, "latest_posted": posted[-1],
            "hex": {"lat0": lat0, "lon0": lon0, "kx": kx, "ky": ky, "size": S},
        },
        "elections": [{k: e[k] for k in ("id", "type", "label", "flavor", "pending")} for e in elections],
        "groups": [{"id": g, "label": l} for g, l in AGE_GROUPS],
        "metrics": ["eligible", "voted", "first", "newreg"],
        "precinct": level(pids, "precinct", {"ward": [pmeta[p]["ward"] for p in pids],
                                             "poll": [pmeta[p]["poll"] for p in pids]}),
        "hood": level(hids, "hood"),
        "hex": level(xids, "hex"),
        "interventions": interventions,
        "polls": polls,
        "official": official,
        "official_wards": owards,
        "precincts_geo": precincts,
        "hoods_geo": hoods,
    }
    with open(P("data.js"), "w") as f:
        f.write("window.VI_DATA = ")
        json.dump(data, f, separators=(",", ":"))
        f.write(";\n")

    door_rows = [[round(d["ll"][0], 5), round(d["ll"][1], 5), d["n"], k[0].title(), d["pc"], d["E"], d["V"]]
                 for k, d in doors.items()]
    with open(P("doors.js"), "w") as f:
        f.write("window.VI_DOORS = ")
        json.dump(door_rows, f, separators=(",", ":"))
        f.write(";\n")

    with open(P("precinct_turnout.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["precinct", "ward", "polling_place", "registered_now", "election", "type",
                    "eligible", "voted", "turnout_pct", "first_time_voters", "new_registrations"])
        for p in pids:
            row = agg["precinct"][p]
            for i, e in enumerate(elections):
                if e["pending"]:
                    continue
                E, V, F, R = row[i * NM:i * NM + 4]
                w.writerow([p, pmeta[p]["ward"], pmeta[p]["poll"], static["precinct"][p][0], e["id"], e["type"],
                            E, V, round(100 * V / E, 1) if E else "", F, R])

    mb = lambda p: f"{os.path.getsize(p) / 1e6:.1f} MB"  # noqa: E731
    print(f"voters {n_voters:,}; geocoded {n_geo:,} ({100 * n_geo / n_voters:.1f}%)")
    print(f"units: {len(pids)} precincts, {len(hids)} neighborhoods, {len(xids)} hex blocks, {len(doors):,} doors")
    print(f"wrote {P('data.js')} ({mb(P('data.js'))}), {P('doors.js')} ({mb(P('doors.js'))}), {P('precinct_turnout.csv')}")
    print("\nCitywide turnout of current registrants:")
    tot = [sum(agg["precinct"][p][i * NM + k] for p in pids) for i in range(NE) for k in (0, 1)]
    for i, e in enumerate(elections):
        E, V = tot[2 * i], tot[2 * i + 1]
        print(f"  {e['label']:22s} {V:>7,} / {E:>7,}  {100 * V / E:5.1f}%" + ("   (pending)" if e["pending"] else ""))


if __name__ == "__main__":
    main()
