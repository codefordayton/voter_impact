#!/usr/bin/env python3
"""sos_import.py -- Slim an Ohio Secretary of State county voter file down
to one city's voters, with full per-election history and NO names.

The SOS statewide voter file (ohiosos.gov -> Voter Files Download, one file
per county) has one row per currently registered voter and one column per
election ("GENERAL-11/08/2022" etc.) holding "X" (voted), or the party
ballot pulled in a primary ("D"/"R"/"L"), or blank (did not vote).

Reads:  the county file you pass (e.g. ~/Downloads/MONTGOMERY.txt)
Writes: data/{prefix}_voters.csv      one row per voter: id, birth year,
                                      registration date, status, party,
                                      address, precinct, ward, first/last
                                      vote date, and every election column
                                      from --since onward
        data/{prefix}_elections.json  every election column in the file with
                                      vote counts; zero-vote elections after
                                      the last populated one (not yet
                                      posted by SOS) are flagged "pending"
        data/{prefix}_import_meta.json  source file name/mtime, row counts

Re-run this whenever SOS posts a new file (e.g. once November 2026 history
lands); everything downstream keys off these outputs.

Usage:
    python3 scripts/sos_import.py ~/Downloads/MONTGOMERY.txt --prefix dayton
    python3 scripts/sos_import.py FILE --prefix dayton --city "DAYTON CITY" --since 2020-01-01
"""
import argparse
import csv
import datetime as dt
import json
import os
import re

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
ELECTION_RE = re.compile(r"^(PRIMARY|GENERAL|SPECIAL)-(\d\d)/(\d\d)/(\d{4})$")
PRECINCT_RE = re.compile(r"^(?P<jur>.+?)\s+(?P<ward>\d{1,2})-(?P<letter>[A-Z])$")


def short_precinct(name):
    m = PRECINCT_RE.match(name.strip())
    return f"{int(m.group('ward'))}-{m.group('letter')}" if m else name.strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sos_file")
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--city", default="DAYTON CITY", help="value of the SOS CITY column to keep")
    ap.add_argument("--since", default="2020-01-01",
                    help="keep per-election columns on/after this date (first/last vote still use all history)")
    args = ap.parse_args()
    since = dt.date.fromisoformat(args.since)
    os.makedirs(DATA_DIR, exist_ok=True)

    n_all = n_kept = 0
    with open(args.sos_file, newline="", encoding="latin-1") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        ix = {c: i for i, c in enumerate(header)}
        elections = []  # (col index, id 'YYYY-MM-DD', type)
        for i, c in enumerate(header):
            m = ELECTION_RE.match(c)
            if m:
                elections.append((i, f"{m.group(4)}-{m.group(2)}-{m.group(3)}", m.group(1)))
        elections.sort(key=lambda e: e[1])
        kept = [e for e in elections if dt.date.fromisoformat(e[1]) >= since]
        votes = {e[1] + e[2]: 0 for e in elections}

        out_path = os.path.join(DATA_DIR, f"{args.prefix}_voters.csv")
        with open(out_path, "w", newline="", encoding="utf-8") as out:
            w = csv.writer(out)
            w.writerow(["voter_id", "birth_year", "reg_date", "status", "party", "address", "unit",
                        "city", "zip", "precinct", "ward", "first_voted", "last_voted", "n_votes"]
                       + [f"{e[2][0]}{e[1]}" for e in kept])
            for row in reader:
                n_all += 1
                if row[ix["CITY"]] != args.city:
                    continue
                n_kept += 1
                first = last = ""
                n_votes = 0
                for i, eid, typ in elections:
                    if row[i]:
                        n_votes += 1
                        votes[eid + typ] += 1
                        if not first:
                            first = eid
                        last = eid
                ward = re.sub(r"\D", "", row[ix["WARD"]])
                w.writerow([
                    row[ix["SOS_VOTERID"]], row[ix["DATE_OF_BIRTH"]][:4], row[ix["REGISTRATION_DATE"]],
                    row[ix["VOTER_STATUS"]], row[ix["PARTY_AFFILIATION"]],
                    " ".join(row[ix["RESIDENTIAL_ADDRESS1"]].split()), row[ix["RESIDENTIAL_SECONDARY_ADDR"]].strip(),
                    row[ix["RESIDENTIAL_CITY"]].strip(), row[ix["RESIDENTIAL_ZIP"]].strip(),
                    short_precinct(row[ix["PRECINCT_NAME"]]), ward, first, last, n_votes,
                ] + [row[i] for i, _, _ in kept])

    # "pending" = no votes AND later than the last election that has any:
    # SOS hasn't posted it yet. Zero-vote elections before that simply
    # weren't held in this city (specials elsewhere in the county).
    last_posted = max((eid for _, eid, typ in elections if votes[eid + typ]), default="")
    elec_meta = [{"id": eid, "type": typ, "col": f"{typ[0]}{eid}", "votes": votes[eid + typ],
                  "pending": votes[eid + typ] == 0 and eid > last_posted} for _, eid, typ in elections]
    with open(os.path.join(DATA_DIR, f"{args.prefix}_elections.json"), "w") as f:
        json.dump(elec_meta, f, indent=1)
    st = os.stat(args.sos_file)
    meta = {"source_file": os.path.basename(args.sos_file),
            "source_mtime": dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d"),
            "imported": dt.date.today().isoformat(), "city": args.city,
            "county_rows": n_all, "city_rows": n_kept}
    with open(os.path.join(DATA_DIR, f"{args.prefix}_import_meta.json"), "w") as f:
        json.dump(meta, f, indent=1)

    print(f"{n_all:,} county rows -> {n_kept:,} voters in {args.city}; wrote {out_path}")
    print("Elections kept as columns (votes cast by this city's current registrants):")
    for e in elec_meta:
        if dt.date.fromisoformat(e["id"]) >= since:
            flag = "  <-- PENDING: no history posted yet" if e["pending"] else ("  (not held here)" if not e["votes"] else "")
            print(f"  {e['type']:8s} {e['id']}  {e['votes']:>7,}{flag}")


if __name__ == "__main__":
    main()
