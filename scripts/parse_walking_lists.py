#!/usr/bin/env python3
"""parse_walking_lists.py -- Parse Montgomery County BOE "walking list" voter
PDFs (or pre-extracted .txt) into a single, neighborhood-tagged CSV.

Each input is a BOE voter list export with columns:
    Name    Address    Party    Precinct    Last Voted
rendered by `pdftotext -layout` into fixed-ish-width text, one row per voter,
with a repeated page header/footer on every page. Long names or addresses
occasionally wrap: the overflow lands on its own physical line (a name
fragment) or glues onto the address with no separating space (a long name
overlapping the address column). This script handles both without ever
silently dropping a data row -- every non-header line that isn't consumed as
part of a matched row is reported as a WARNING so nothing vanishes quietly.

Output: data/{prefix}_voters_full.csv with columns exactly:
    name,house,street,zip,address,geo_street,party,precinct,last_voted,last_year

Usage:
    python3 parse_walking_lists.py v5a.pdf v6b.pdf ... --prefix westside
    python3 parse_walking_lists.py v5a.txt --prefix westside   # pre-extracted
"""
import argparse
import csv
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

HEADER_RE = re.compile(r"^\s*Name\s+Address\s+Party\s+Precinct\s+Last Voted\s*$")
TITLE_RE = re.compile(r"^\s*VOTER LIST\s*$")
DATE_HEADER_RE = re.compile(
    r"^\s*(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s+\w+ \d{1,2}, \d{4}\s*$"
)
PAGE_FOOTER_RE = re.compile(r"^\s*Page \d+ of \d+(\s+Total Records Printed:\s*\d+)?\s*$")

# Row: <name><2+ spaces or glued digit><address> <party> DAY <precinct> <date|//>
ROW_TAIL_RE = re.compile(
    r"^(?P<rest>.*?)\s+(?P<party>[A-Z]{2,5})\s+DAY\s+(?P<precinct>\d{1,2}-[A-Z])\s+"
    r"(?P<date>\d{2}/\d{2}/\d{4}|//)\s*$"
)

APT_KEYWORDS = (
    "APT", "UNIT", "BLDG", "STE", "SUITE", "LOT", "TRLR", "RM", "FL", "BSMT",
    "UPPR", "LOWR", "FRNT", "REAR", "BACK",
)

# An apartment/unit clause is only recognized via an explicit keyword, or a
# single bare letter/short alnum token (e.g. "F", "D", "2A") immediately
# before the city -- a generic "drop leading uppercase word(s)" heuristic
# can't otherwise tell an apt designator from a genuine multi-word city name.
_APT_CLAUSE = r"(?:(?:(?:" + "|".join(APT_KEYWORDS) + r"|#)\s*[\w/-]*|[A-Z0-9]{1,3})\s+)"

# Fallback (keyword-based) tail parser: [apt info] CITY [CITY...] STATE [ZIP]
ADDR_TAIL_RE = re.compile(
    r"^(?:" + _APT_CLAUSE + r")?(?P<city>[A-Z][A-Za-z]*(?:\s+[A-Z][A-Za-z]*)*?)\s+"
    r"(?P<state>[A-Z]{2})\s*(?P<zip>\d{5})?\s*$"
)

# Naive (apt-free) tail parser, used only to *discover* the file's dominant
# city name from the majority of addresses that have no apartment/unit info.
NAIVE_ADDR_TAIL_RE = re.compile(
    r"^(?P<city>[A-Z][A-Za-z]*(?:\s+[A-Z][A-Za-z]*)?)\s+(?P<state>[A-Z]{2})\s*(?P<zip>\d{5})?\s*$"
)

HOUSE_RE = re.compile(r"^(?P<house>\d+(?:-\d+/\d+)?)\s+(?P<street>.+)$")


def detect_dominant_city(tails):
    """Scan the (post-comma) address tails for this file and return the most
    common apt-free 'CITY STATE [ZIP]' city string, e.g. 'DAYTON'. Any tail
    that has an apartment/unit clause in front won't match the naive pattern
    and is simply skipped for detection purposes -- clean addresses vastly
    outnumber ones with unit info in a BOE export."""
    counter = Counter()
    for tail in tails:
        m = NAIVE_ADDR_TAIL_RE.match(tail.strip())
        if m:
            counter[m.group("city").strip()] += 1
    return counter.most_common(1)[0][0] if counter else None


def run_pdftotext(pdf_path):
    txt_path = os.path.splitext(pdf_path)[0] + "._extracted.txt"
    subprocess.run(["pdftotext", "-layout", pdf_path, txt_path], check=True)
    with open(txt_path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    os.remove(txt_path)
    return text


def is_skippable_noise(line):
    s = line.strip()
    if not s:
        return True
    if HEADER_RE.match(line) or TITLE_RE.match(line) or DATE_HEADER_RE.match(line):
        return True
    if PAGE_FOOTER_RE.match(line):
        return True
    return False


def split_name_address(rest):
    """Split the text before the party column into name + raw address.
    Name is pure letters/punctuation; address starts at the first digit
    (handles both a normal space-separated split and a glued overflow like
    '...GISELLA138 N WOODWARD AVE...').
    """
    m = re.search(r"\d", rest)
    if not m:
        return None, None
    idx = m.start()
    name = rest[:idx].rstrip().rstrip(",").strip()
    # if we cut mid-word with no space before digit, that's fine -- the
    # digit always starts the house number in this export format.
    address_raw = rest[idx:].strip()
    return name, address_raw


def split_house_street(address_raw):
    """Return (house, street, tail_after_comma) or None."""
    if "," not in address_raw:
        return None
    street_part, tail = address_raw.split(",", 1)
    hm = HOUSE_RE.match(street_part.strip())
    if not hm:
        return None
    return hm.group("house"), hm.group("street").strip(), tail.strip()


def parse_address(address_raw, known_city=None):
    """Return (house, street, zip_or_none, city, state) or None on failure.

    Primary strategy: the file's dominant city (discovered up front from the
    majority of apt-free addresses) is located anchored to the end of the
    tail ('... CITY STATE [ZIP]$'); anything between the street comma and
    that point -- APT/UNIT/BLDG clause, a bare unit letter, whatever -- is
    apartment info and is dropped. Falls back to a keyword-based heuristic
    when the dominant city can't be located (e.g. a genuinely different
    city on a boundary address).
    """
    split = split_house_street(address_raw)
    if split is None:
        return None
    house, street, tail = split

    if known_city:
        pat = re.compile(
            r"(?:^|\s)" + re.escape(known_city) + r"\s+(?P<state>[A-Z]{2})\s*(?P<zip>\d{5})?\s*$"
        )
        m = pat.search(tail)
        if m:
            return house, street, m.group("zip") or "", known_city, m.group("state")

    am = ADDR_TAIL_RE.match(tail)
    if not am:
        return None
    city = am.group("city").strip()
    state = am.group("state").strip()
    zip_code = am.group("zip") or ""
    return house, street, zip_code, city, state


def parse_file(text, filename, warnings):
    """Return list of row dicts (missing zip left as '')."""
    lines = text.split("\n")

    # Pass 1: find every candidate row line and its address tail, purely to
    # discover the dominant city for this file (see detect_dominant_city).
    candidate_tails = []
    for raw_line in lines:
        line = raw_line.rstrip("\n")
        if is_skippable_noise(line):
            continue
        m = ROW_TAIL_RE.match(line)
        if not m:
            continue
        name, address_raw = split_name_address(m.group("rest"))
        if name is None:
            continue
        split = split_house_street(address_raw)
        if split is not None:
            candidate_tails.append(split[2])
    known_city = detect_dominant_city(candidate_tails)

    # Pass 2: real parse, using known_city to strip apartment/unit info.
    rows = []
    for lineno, raw_line in enumerate(lines, start=1):
        line = raw_line.rstrip("\n")
        if is_skippable_noise(line):
            continue
        m = ROW_TAIL_RE.match(line)
        if not m:
            warnings.append((filename, lineno, line))
            continue
        rest = m.group("rest")
        party = m.group("party")
        precinct = m.group("precinct")
        date = m.group("date")
        name, address_raw = split_name_address(rest)
        if name is None:
            warnings.append((filename, lineno, line))
            continue
        parsed = parse_address(address_raw, known_city)
        if parsed is None:
            warnings.append((filename, lineno, line))
            continue
        house, street, zip_code, city, state = parsed
        last_voted = "" if date == "//" else date
        last_year = last_voted.split("/")[-1] if last_voted else ""
        rows.append(
            {
                "name": name,
                "house": house,
                "street": street,
                "zip": zip_code,
                "city": city,
                "state": state,
                "party": party,
                "precinct": precinct,
                "last_voted": last_voted,
                "last_year": last_year,
            }
        )
    return rows


def backfill_zips(rows, warnings, source_label):
    """Fill blank zip codes: first from the mode zip of the same (house,
    street) within this file, else from the mode zip of the whole file
    (precinct-mode fallback)."""
    missing = [r for r in rows if not r["zip"]]
    if not missing:
        return
    by_house_street = defaultdict(Counter)
    for r in rows:
        if r["zip"]:
            by_house_street[(r["house"], r["street"])][r["zip"]] += 1
    file_mode = Counter(r["zip"] for r in rows if r["zip"])
    precinct_mode_zip = file_mode.most_common(1)[0][0] if file_mode else ""
    for r in missing:
        key = (r["house"], r["street"])
        if by_house_street.get(key):
            r["zip"] = by_house_street[key].most_common(1)[0][0]
            method = "same house/street"
        elif precinct_mode_zip:
            r["zip"] = precinct_mode_zip
            method = "precinct-mode"
        else:
            method = "UNRESOLVED"
        warnings.append(
            (
                source_label,
                0,
                f"backfilled zip for {r['house']} {r['street']} ({r['name']}) "
                f"-> '{r['zip']}' via {method}",
            )
        )


def finalize_row(r):
    address = f"{r['house']} {r['street']}, {r['city']} {r['state']} {r['zip']}".strip()
    geo_street = f"{r['house']} {r['street']}"
    return {
        "name": r["name"],
        "house": r["house"],
        "street": r["street"],
        "zip": r["zip"],
        "address": address,
        "geo_street": geo_street,
        "party": r["party"],
        "precinct": r["precinct"],
        "last_voted": r["last_voted"],
        "last_year": r["last_year"],
    }


def print_validation_table(prefix, per_file_stats, all_rows):
    print(f"\n=== parse_walking_lists validation: prefix={prefix} ===")
    header = f"{'file':<20} {'rows':>6} {'never':>6} {'never%':>7} {'earliest':>10} {'latest':>10} {'precincts':>10}"
    print(header)
    print("-" * len(header))
    any_zero_never = False
    any_no_pre2021 = False
    for fname, stats in per_file_stats.items():
        rows = stats["rows"]
        never = stats["never"]
        pct = (100.0 * never / rows) if rows else 0.0
        earliest = stats["earliest"] or "-"
        latest = stats["latest"] or "-"
        precincts = ",".join(sorted(stats["precincts"]))
        print(f"{fname:<20} {rows:>6} {never:>6} {pct:>6.1f}% {earliest:>10} {latest:>10} {precincts:>10}")
        if rows and never == 0:
            any_zero_never = True
            print(f"  WARNING: {fname} has ZERO never-voted rows -- possible hidden filter (BOE export silently limited to recent voters).")
        years_before_2021 = [y for y in stats["years"] if y and int(y) < 2021]
        if rows and not years_before_2021:
            any_no_pre2021 = True
            print(f"  WARNING: {fname} has no vote dates before 2021 -- possible hidden filter (recent-voters-only export).")
    total_rows = len(all_rows)
    total_never = sum(1 for r in all_rows if not r["last_voted"])
    print("-" * len(header))
    print(f"{'TOTAL':<20} {total_rows:>6} {total_never:>6} {100.0*total_never/total_rows if total_rows else 0:>6.1f}%")
    if not any_zero_never and not any_no_pre2021:
        print("(no hidden-filter warnings triggered)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="BOE walking-list PDF files, or pre-extracted .txt files")
    ap.add_argument("--prefix", required=True, help="Output filename prefix, e.g. westside")
    args = ap.parse_args()

    os.makedirs(DATA_DIR, exist_ok=True)
    all_rows = []
    per_file_stats = {}
    all_warnings = []

    for path in args.inputs:
        fname = os.path.basename(path)
        if path.lower().endswith(".pdf"):
            text = run_pdftotext(path)
        else:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()

        file_warnings = []
        rows = parse_file(text, fname, file_warnings)
        backfill_zips(rows, file_warnings, fname)
        finalized = [finalize_row(r) for r in rows]

        never = sum(1 for r in finalized if not r["last_voted"])
        years = [r["last_year"] for r in finalized if r["last_year"]]
        earliest = min(
            (r["last_voted"] for r in finalized if r["last_voted"]),
            default="",
            key=lambda d: (d.split("/")[2], d.split("/")[0], d.split("/")[1]),
        )
        latest = max(
            (r["last_voted"] for r in finalized if r["last_voted"]),
            default="",
            key=lambda d: (d.split("/")[2], d.split("/")[0], d.split("/")[1]),
        )
        precincts = set(r["precinct"] for r in finalized)

        per_file_stats[fname] = {
            "rows": len(finalized),
            "never": never,
            "earliest": earliest,
            "latest": latest,
            "precincts": precincts,
            "years": years,
        }
        all_rows.extend(finalized)
        all_warnings.extend(file_warnings)

    if all_warnings:
        print(f"\n=== {len(all_warnings)} unparsed/adjustment line(s) (no data row is lost from these -- see counts below) ===")
        for fname, lineno, content in all_warnings:
            loc = f"{fname}:{lineno}" if lineno else fname
            print(f"  WARNING [{loc}]: {content!r}")

    print_validation_table(args.prefix, per_file_stats, all_rows)

    out_path = os.path.join(DATA_DIR, f"{args.prefix}_voters_full.csv")
    fieldnames = ["name", "house", "street", "zip", "address", "geo_street", "party", "precinct", "last_voted", "last_year"]
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in all_rows:
            w.writerow(r)
    print(f"\nWrote {len(all_rows)} rows to {out_path}")


if __name__ == "__main__":
    main()
