#!/usr/bin/env python3
"""sos_boundaries.py -- Fetch every precinct polygon for one city from the
Montgomery County GIS service (same layer fetch_precincts.py uses), keeping
the ward and polling-place code for each, and stage a neighborhood layer.

Writes: data/{prefix}_precincts.geojson      properties: precinct ("1-A"), ward, poll (BOE polling-place code)
        data/{prefix}_neighborhoods.geojson  properties: name   (copied from --neighborhoods)

Usage:
    python3 scripts/sos_boundaries.py --prefix dayton \
        --neighborhoods ../neighborhood_map/static/js/neighborhoods.json
"""
import argparse
import json
import os
import re
import subprocess

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
GIS_QUERY_URL = "https://gis.mcohio.org/server/rest/services/VantagePoints/AUDGIS_VOTER/MapServer/0/query"


def rnd(coords, nd=5):
    if isinstance(coords[0], (int, float)):
        return [round(coords[0], nd), round(coords[1], nd)]
    return [rnd(c, nd) for c in coords]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--jurisdiction", default="DAYTON", help="VNAME prefix in the county GIS layer")
    ap.add_argument("--neighborhoods", help="GeoJSON of neighborhood polygons with a 'name' property")
    args = ap.parse_args()

    out = subprocess.run(
        ["curl", "-s", "-X", "POST",
         "--data-urlencode", f"where=VNAME LIKE '{args.jurisdiction} %'",
         "-d", "outFields=VNAME,V_WARD,V_LOCATION", "-d", "returnGeometry=true",
         "-d", "outSR=4326", "-d", "geometryPrecision=5", "-d", "f=json", GIS_QUERY_URL],
        capture_output=True, text=True, timeout=120, check=True).stdout
    raw = json.loads(out)
    by = {}
    for feat in raw["features"]:
        a = feat["attributes"]
        m = re.match(r"^.+?\s+(\d{1,2})-([A-Z])$", a["VNAME"])
        if not m:
            continue
        short = f"{int(m.group(1))}-{m.group(2)}"
        e = by.setdefault(short, {"ward": str(int(m.group(1))), "poll": a.get("V_LOCATION") or "", "polys": []})
        # each esri feature = one polygon (outer ring + holes)
        e["polys"].append(rnd(feat["geometry"]["rings"]))
    feats = [{"type": "Feature",
              "properties": {"precinct": k, "ward": v["ward"], "poll": v["poll"]},
              "geometry": {"type": "MultiPolygon", "coordinates": v["polys"]}}
             for k, v in sorted(by.items(), key=lambda kv: (int(kv[1]["ward"]), kv[0]))]
    path = os.path.join(DATA_DIR, f"{args.prefix}_precincts.geojson")
    with open(path, "w") as f:
        json.dump({"type": "FeatureCollection", "features": feats}, f, separators=(",", ":"))
    polls = {v["poll"] for v in by.values()}
    print(f"Wrote {len(feats)} precincts ({len(polls)} polling places) to {path}")

    if args.neighborhoods:
        src = json.load(open(args.neighborhoods))
        nf = [{"type": "Feature", "properties": {"name": f["properties"]["name"]},
               "geometry": {"type": f["geometry"]["type"], "coordinates": rnd(f["geometry"]["coordinates"])}}
              for f in src["features"]]
        npath = os.path.join(DATA_DIR, f"{args.prefix}_neighborhoods.geojson")
        with open(npath, "w") as f:
            json.dump({"type": "FeatureCollection", "features": nf}, f, separators=(",", ":"))
        print(f"Wrote {len(nf)} neighborhoods to {npath}")


if __name__ == "__main__":
    main()
