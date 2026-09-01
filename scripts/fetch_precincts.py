#!/usr/bin/env python3
"""fetch_precincts.py -- Fetch precinct boundary polygons from the
Montgomery County (OH) GIS ArcGIS REST service and merge them into a
ready-to-map GeoJSON.

Two modes:

1. Boundary fetch (default): give one or more precinct names, either the
   short form used in BOE walking lists ("7-B") or the full VNAME used by
   the county GIS ("DAYTON 07-B" -- note ward numbers under 10 are
   zero-padded in VNAME). Writes:
     data/{prefix}_precincts_arcgis_raw.json  (raw ArcGIS query response)
     data/{prefix}_precincts.geojson          (merged, one MultiPolygon per precinct)
     data/{prefix}_precincts_geojson.js       (window.PRECINCTS_GEOJSON = {...};)

2. --locate mode: give one or more street addresses instead. Each is
   geocoded via the Census onelineaddress endpoint, then point-queried
   against the same GIS layer to report which precinct contains it. Add
   --neighbors to also report every precinct whose polygon intersects that
   precinct's polygon -- this is how you discover the precinct list for a
   brand-new neighborhood.

Usage:
    python3 fetch_precincts.py 5-A 6-B 7-A --prefix westside
    python3 fetch_precincts.py --locate "33 Barnett St, Dayton, OH 45402" --neighbors
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.parse

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

GIS_QUERY_URL = "https://gis.mcohio.org/server/rest/services/VantagePoints/AUDGIS_VOTER/MapServer/0/query"
CENSUS_ONELINE_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"

DEFAULT_JURISDICTION = "DAYTON"

PRECINCT_SHORT_RE = re.compile(r"^(\d{1,2})-([A-Z])$", re.IGNORECASE)
PRECINCT_FULL_RE = re.compile(r"^(?P<jur>[A-Z ]+?)\s+(?P<ward>\d{1,2})-(?P<letter>[A-Z])$", re.IGNORECASE)


def normalize_precinct(name):
    """Return (vname, vlabel, name_short) for a precinct given in either
    short form ('7-B') or full VNAME form ('DAYTON 07-B')."""
    name = name.strip().upper()
    m = PRECINCT_SHORT_RE.match(name)
    if m:
        ward, letter = m.group(1), m.group(2)
        jurisdiction = DEFAULT_JURISDICTION
    else:
        m = PRECINCT_FULL_RE.match(name)
        if not m:
            raise ValueError(f"Could not parse precinct name: {name!r}")
        jurisdiction, ward, letter = m.group("jur").strip(), m.group("ward"), m.group("letter")
    ward_padded = ward.zfill(2)
    vname = f"{jurisdiction} {ward_padded}-{letter}"
    abbrev = jurisdiction[:3]
    vlabel = f"{abbrev} {ward_padded}-{letter}"
    name_short = f"{int(ward)}-{letter}"
    return vname, vlabel, name_short


def http_post_form(url, fields, timeout=60):
    data = urllib.parse.urlencode(fields).encode("utf-8")
    result = subprocess.run(
        ["curl", "-s", "-X", "POST", "-d", data.decode("utf-8"), url],
        capture_output=True, text=True, timeout=timeout, check=True,
    )
    return json.loads(result.stdout)


def http_get_json(url, params, timeout=30):
    full_url = f"{url}?{urllib.parse.urlencode(params)}"
    result = subprocess.run(["curl", "-s", full_url], capture_output=True, text=True, timeout=timeout, check=True)
    return json.loads(result.stdout)


def query_precincts_by_vname(vnames):
    where = "VNAME IN (" + ",".join("'" + v.replace("'", "''") + "'" for v in vnames) + ")"
    fields = {
        "where": where,
        "outFields": "VNAME",
        "returnGeometry": "true",
        "outSR": "4326",
        "f": "json",
    }
    return http_post_form(GIS_QUERY_URL, fields)


def query_precinct_containing_point(lon, lat):
    geometry = json.dumps({"x": lon, "y": lat, "spatialReference": {"wkid": 4326}})
    fields = {
        "geometry": geometry,
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "VNAME",
        "returnGeometry": "false",
        "f": "json",
    }
    return http_post_form(GIS_QUERY_URL, fields)


def query_precincts_intersecting_geometry(rings):
    geometry = json.dumps({"rings": rings, "spatialReference": {"wkid": 4326}})
    fields = {
        "geometry": geometry,
        "geometryType": "esriGeometryPolygon",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "VNAME",
        "returnGeometry": "false",
        "f": "json",
    }
    return http_post_form(GIS_QUERY_URL, fields)


def query_precinct_geometry(vname):
    fields = {
        "where": f"VNAME = '{vname}'",
        "outFields": "VNAME",
        "returnGeometry": "true",
        "outSR": "4326",
        "f": "json",
    }
    return http_post_form(GIS_QUERY_URL, fields)


def merge_to_geojson(raw):
    """Merge same-VNAME esri polygon features into one MultiPolygon each."""
    if "features" not in raw:
        raise RuntimeError(f"Unexpected GIS response: {raw}")
    by_vname = {}
    for feat in raw["features"]:
        vname = feat["attributes"]["VNAME"]
        rings = feat["geometry"]["rings"]
        by_vname.setdefault(vname, []).append(rings)

    features = []
    for vname, polygons in sorted(by_vname.items()):
        vlabel, name_short = vname_to_labels(vname)
        features.append({
            "type": "Feature",
            "properties": {"VNAME": vname, "VLABEL": vlabel, "NAME_SHORT": name_short},
            "geometry": {"type": "MultiPolygon", "coordinates": polygons},
        })
    return {"type": "FeatureCollection", "features": features}


def vname_to_labels(vname):
    m = PRECINCT_FULL_RE.match(vname)
    if not m:
        return vname, vname
    jurisdiction, ward, letter = m.group("jur").strip(), m.group("ward"), m.group("letter")
    return f"{jurisdiction[:3]} {ward}-{letter}", f"{int(ward)}-{letter}"


def cmd_fetch(args):
    os.makedirs(DATA_DIR, exist_ok=True)
    requested = [normalize_precinct(p) for p in args.precincts]
    vnames = [r[0] for r in requested]

    print(f"Querying {len(vnames)} precinct(s): {', '.join(vnames)}")
    raw = query_precincts_by_vname(vnames)

    raw_path = os.path.join(DATA_DIR, f"{args.prefix}_precincts_arcgis_raw.json")
    with open(raw_path, "w", encoding="utf-8") as f:
        json.dump(raw, f)
    print(f"Wrote raw response to {raw_path}")

    returned_vnames = {feat["attributes"]["VNAME"] for feat in raw.get("features", [])}
    missing = [v for v in vnames if v not in returned_vnames]
    if missing:
        print(f"ERROR: the following precinct(s) were not returned by the GIS service: {missing}", file=sys.stderr)
        print(f"       (got back: {sorted(returned_vnames)})", file=sys.stderr)
        sys.exit(1)
    print(f"All {len(vnames)} requested precincts confirmed present in the response.")

    geojson = merge_to_geojson(raw)

    geojson_path = os.path.join(DATA_DIR, f"{args.prefix}_precincts.geojson")
    with open(geojson_path, "w", encoding="utf-8") as f:
        json.dump(geojson, f)
    print(f"Wrote {len(geojson['features'])} merged precinct(s) to {geojson_path}")

    js_path = os.path.join(DATA_DIR, f"{args.prefix}_precincts_geojson.js")
    with open(js_path, "w", encoding="utf-8") as f:
        f.write("window.PRECINCTS_GEOJSON = ")
        json.dump(geojson, f)
        f.write(";\n")
    print(f"Wrote {js_path}")


def geocode_oneline(address):
    params = {"address": address, "benchmark": "Public_AR_Current", "format": "json"}
    data = http_get_json(CENSUS_ONELINE_URL, params)
    matches = data.get("result", {}).get("addressMatches", [])
    if not matches:
        return None
    m = matches[0]
    coords = m["coordinates"]
    return coords["x"], coords["y"], m["matchedAddress"]


def cmd_locate(args):
    for address in args.precincts:  # reused positional arg for addresses in --locate mode
        print(f"\n=== {address} ===")
        geocoded = geocode_oneline(address)
        if geocoded is None:
            print(f"  ERROR: Census geocoder found no match for {address!r}")
            continue
        lon, lat, matched = geocoded
        print(f"  Geocoded to: {matched}  ({lat}, {lon})")

        result = query_precinct_containing_point(lon, lat)
        feats = result.get("features", [])
        if not feats:
            print("  No precinct polygon contains this point.")
            continue
        vname = feats[0]["attributes"]["VNAME"]
        vlabel, name_short = vname_to_labels(vname)
        print(f"  Precinct: {vname}  (VLABEL={vlabel}, short={name_short})")

        if args.neighbors:
            geom_result = query_precinct_geometry(vname)
            geom_feats = geom_result.get("features", [])
            if not geom_feats:
                print("  (could not fetch geometry to find neighbors)")
                continue
            rings = geom_feats[0]["geometry"]["rings"]
            neighbor_result = query_precincts_intersecting_geometry(rings)
            neighbor_vnames = sorted(
                {f["attributes"]["VNAME"] for f in neighbor_result.get("features", [])} - {vname}
            )
            print(f"  Neighboring precincts ({len(neighbor_vnames)}):")
            for nv in neighbor_vnames:
                _, nshort = vname_to_labels(nv)
                print(f"    - {nv}  (short={nshort})")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("precincts", nargs="+", help="Precinct names ('7-B' or 'DAYTON 07-B'), or addresses with --locate")
    ap.add_argument("--prefix", help="Output filename prefix, e.g. westside (required unless --locate)")
    ap.add_argument("--locate", action="store_true", help="Treat positional args as street addresses to locate")
    ap.add_argument("--neighbors", action="store_true", help="With --locate, also list intersecting neighbor precincts")
    args = ap.parse_args()

    if args.locate:
        cmd_locate(args)
    else:
        if not args.prefix:
            ap.error("--prefix is required unless --locate is given")
        cmd_fetch(args)


if __name__ == "__main__":
    main()
