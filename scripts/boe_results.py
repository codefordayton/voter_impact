#!/usr/bin/env python3
"""boe_results.py -- Turn one Board of Elections "precinct by precinct"
official canvass into a tidy CSV for one city, and check it as it goes.

Three kinds of input:

  a PDF   the BOE "Statement of Votes Cast" / "Precinct-by-Precinct" report
          (Electionware layout). Needs pdfplumber:  pip install pdfplumber
          (The "Election Summary Report" PDF has no precinct rows and will
          not work.)
  a CSV   the same report as the BOE's own CSV or .xlsx export (2021, and
  / XLSX  the Aug 2022 primary)
  a dir   a folder of already-parsed CSVs in the layout used by the
          lots/new_monty_lots project: summary.csv plus one CSV per contest
          with a column per candidate.

Writes: data/results/{prefix}_{YYYY-MM-DD}.csv   long format, one row per
        precinct x contest x choice:
            precinct, contest, choice, party, votes
        The contest "_statistics" holds registered / ballots / blank and,
        in a primary, ballots_dem / ballots_rep / ballots_lib / ballots_non
        (which party's ballot voters asked for).
        Split precincts ("DAY 2-C 1", "DAY 2-C 2" or "DAY 1-C1") are added
        back together into "2-C".

Checks printed for every run (a failed check is listed, not hidden):
  * every precinct's choices add up to its "Total Votes Cast"
  * (PDF, CSV file) every contest's precinct rows add up to the report's
    own "Totals" row, and the same for registered and ballots
  * no precinct is given two different numbers for the same choice (wide
    contests are printed twice with the right-hand columns cut off; the
    copies are read once, not added)
  * the number of precincts found for the city

Candidate names in the PDF are printed sideways and come out with their
words out of order ("David Acton Pepper and Amy"); the party tag (DEM, REP,
LIB) is reliable and is what the map uses.

Usage:
    python3 scripts/boe_results.py data/11032026pp-Official-Final.pdf --date 2026-11-03 --prefix dayton
    python3 scripts/boe_results.py ../lots/new_monty_lots/data/raw/elections24 --date 2024-11-05 --prefix dayton
"""
import argparse
import csv
import glob
import os
import re
import sys
from collections import defaultdict

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
PARTY_RE = re.compile(r"\(?\b(DEM|REP|LIB|GRN|GRE|NPC|OPC|IND|CON|SOC)\b\)?")
TOTALS = ("Total Votes Cast", "Overvotes", "Undervotes", "Contest Total")
STATS = "_statistics"


def cell(v):
    return re.sub(r"\s+", " ", str(v)).strip() if v is not None else ""


def num(v):
    s = cell(v).replace(",", "")
    if not s:
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def squash(s):
    return re.sub(r"[^a-z]", "", s.lower())


def choice_of(header):
    """header cell -> (choice label, party) or None for write-in detail columns."""
    h = cell(header)
    k = squash(h)
    for t in TOTALS:  # words arrive scrambled: "Total Votes Cast" may read "Votes Total Cast"
        if sorted(k) == sorted(squash(t)):
            return t, ""
    if "writein" in k:
        return ("Write-in", "") if "totals" in k else None
    m = PARTY_RE.search(h)
    party = m.group(1) if m else ""
    name = cell(PARTY_RE.sub(" ", h))
    return name, party


class Results:
    def __init__(self, code):
        self.pre = re.compile(r"^" + re.escape(code) + r" (\d{1,2})-([A-Z])\s*\d*$")
        self.raw = defaultdict(dict)        # (contest, choice) -> {report precinct row: votes}
        self.seg = defaultdict(dict)        # same, but only rows since the last Totals row
        self.party = {}                     # (contest, choice) -> party
        self.order = []                     # contests in report order
        self.keys = {}                      # squashed contest name -> contest label
        self.recent = []                    # squashed names, most recent last
        self.n_totals = 0
        self.bad_totals = []
        self.conflicts = []
        self.votes = {}                     # (precinct, contest, choice) -> votes, city only (after finish)
        self.rows = 0

    def contest(self, name, fragment=False):
        """One label per contest. A cut-off copy of a contest carries a cut-off
        or re-wrapped title ("REP Governor - L.t."), so a fragment is matched to
        a nearby contest whose title starts the same way."""
        k = re.sub(r"[^a-z0-9]", "", name.lower())
        if k not in self.keys:
            near = [r for r in reversed(self.recent[-8:])
                    if min(len(r), len(k)) >= 10 and (r.startswith(k) or k.startswith(r))] if fragment else []
            self.keys[k] = self.keys[near[0]] if near else name
        if k in self.recent:
            self.recent.remove(k)
        self.recent.append(k)
        return self.keys[k]

    def add(self, raw_precinct, contest, choice, party, v):
        if contest not in self.order:
            self.order.append(contest)
        key = (contest, choice)
        self.party.setdefault(key, party)
        if raw_precinct == "Totals":
            self.n_totals += 1
            s = sum(self.seg[key].values())
            if s != v:
                self.bad_totals.append(f"{contest} / {choice}: rows add to {s:,}, report says {v:,}")
            self.seg[key] = {}
            return
        if self.raw[key].get(raw_precinct, v) != v:
            self.conflicts.append(f"{contest} / {choice} / {raw_precinct}: given as both {self.raw[key][raw_precinct]} and {v}")
        self.raw[key][raw_precinct] = v
        self.seg[key][raw_precinct] = v

    def finish(self):
        votes = defaultdict(int)
        for (contest, choice), rows in self.raw.items():
            for raw_precinct, v in rows.items():
                m = self.pre.match(raw_precinct)
                if m:
                    votes[(f"{int(m.group(1))}-{m.group(2)}", contest, choice)] += v
                    self.rows += 1
        self.votes = dict(votes)


# ---------------------------------------------------------------- PDF input
def read_pdf(path, res):
    try:
        import pdfplumber
    except ImportError:
        sys.exit("This needs pdfplumber:  pip install pdfplumber")
    with pdfplumber.open(path) as pdf:
        n = len(pdf.pages)
        for pn, page in enumerate(pdf.pages, 1):
            sys.stderr.write(f"\r  page {pn}/{n}")
            for table in page.extract_tables():
                # one extracted table can hold the end of one report section and the
                # start of the next: split wherever header rows follow precinct rows
                part = []
                for row in table:
                    if not cell(row[0]) and part and cell(part[-1][0]):
                        read_table(part, res)
                        part = []
                    part.append(row)
                read_table(part, res)
            page.flush_cache()
    sys.stderr.write("\n")


def read_table(table, res):
    if not table or len(table) < 3:
        return
    start = next((i for i, r in enumerate(table) if cell(r[0])), None)
    if not start:
        return
    head, names = table[start - 1], table[0]
    if "STATISTICS" in " ".join(cell(c) for c in names):
        cols = {}
        for j, c in enumerate(head):
            k = squash(cell(c))
            if not k or "turnout" in k:
                continue
            party = next((s for p, s in (("democrat", "dem"), ("republic", "rep"), ("libertar", "lib"),
                                         ("nonpartisa", "non")) if p in k), None)
            if party:
                if "ballots" in k:
                    cols[j] = "ballots_" + party
            elif "registered" in k:
                cols[j] = "registered"
            elif "blank" in k:
                cols[j] = "blank"
            elif "ballots" in k and "total" in k:
                cols[j] = "ballots"
        for r in table[start:]:
            for j, what in cols.items():
                v = num(r[j]) if j < len(r) else None
                if v is not None:
                    res.add(cell(r[0]), STATS, what, "", v)
        return
    starts = [j for j, c in enumerate(names) if j and cell(c)]
    for a, b in zip(starts, starts[1:] + [len(head)]):
        cols = {j: choice_of(head[j]) for j in range(a, b) if cell(head[j])}
        got = {ch[0] for ch in cols.values() if ch}
        whole = "Total Votes Cast" in got and got - set(TOTALS)
        contest = res.contest(cell(names[a]), fragment=not whole)
        for r in table[start:]:
            for j, ch in cols.items():
                v = num(r[j]) if j < len(r) else None
                if ch and v is not None:   # blank cell = precinct not in this contest
                    res.add(cell(r[0]), contest, ch[0], ch[1], v)


# ----------------------------------------------------------- BOE CSV input
def xlsx_rows(path):
    """Rows of the first sheet of an .xlsx, as lists of strings (no extra packages)."""
    import zipfile
    import xml.etree.ElementTree as ET
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    z = zipfile.ZipFile(path)
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(ns + "si"):
            shared.append("".join(t.text or "" for t in si.iter(ns + "t")))
    sheet = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))[0]
    for row in ET.fromstring(z.read(sheet)).iter(ns + "row"):
        out = []
        for c in row.iter(ns + "c"):
            col = 0
            for ch in re.match(r"[A-Z]+", c.get("r")).group():
                col = col * 26 + ord(ch) - 64
            v, t = c.find(ns + "v"), c.get("t")
            if t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(ns + "t"))
            elif v is None:
                val = ""
            else:
                val = shared[int(v.text)] if t == "s" else v.text
            out += [""] * (col - 1 - len(out))
            out.append(val)
        yield out


def csv_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        yield from csv.reader(f)


def read_boesheet(rows, res):
    """The BOE's CSV / Excel export is the printed report cell for cell: page headings,
    then for each section its heading rows and its precinct rows. Rebuild each
    section as a table (precinct label in the first column) and read it like
    a PDF table."""
    def first(row):
        return next((i for i, c in enumerate(row) if cell(c)), None)

    def lone(row):
        return sum(1 for c in row if cell(c)) == 1

    def flush(hdr, data, p):
        if not data:
            return
        hdr = list(hdr)
        while hdr and lone(hdr[-1]) and first(hdr[-1]) == p:   # precincts with nothing on this page
            hdr.pop()
        keep = []
        for h in reversed(hdr):            # heading rows sit right of the precinct column
            if first(h) <= p:
                break
            keep.insert(0, h)
        if keep:
            read_table([r[p:] for r in keep + data], res)

    hdr, data, p = [], [], None
    def take(row, is_data):
        nonlocal hdr, data, p
        if is_data:
            if not data:
                p = first(row)
            data.append(row)
        else:
            if data:
                flush(hdr, data, p)
                hdr, data = [], []
            hdr.append(row)

    wait = []      # one-cell rows under precinct rows: empty precinct rows if more precinct rows follow, else headings
    for row in rows:
        i = first(row)
        if i is None:
            continue
        if data and i == p and lone(row) and cell(row[i]) != "Totals":
            wait.append(row)
            continue
        is_data = i <= 3 and num(row[i]) is None and (
            cell(row[i]) == "Totals" or any(num(c) is not None for c in row[i + 1:]))
        for w in wait:
            take(w, is_data and i == p)
        wait = []
        take(row, is_data)
    for w in wait:
        take(w, False)
    flush(hdr, data, p)


# ------------------------------------------------------------ CSV-dir input
def read_csvdir(path, res):
    summ = os.path.join(path, "summary.csv")
    for r in csv.DictReader(open(summ, newline="", encoding="utf-8-sig")):
        for col, what in (("Registered Voters - Total", "registered"), ("Ballots Cast - Total", "ballots"),
                          ("Ballots Cast - Blank", "blank")):
            v = num(r.get(col))
            if v is not None:
                res.add(cell(r["Precinct"]), STATS, what, "", v)
    for f in sorted(glob.glob(os.path.join(path, "*.csv"))):
        if os.path.basename(f) == "summary.csv":
            continue
        contest = os.path.splitext(os.path.basename(f))[0]
        with open(f, newline="", encoding="utf-8-sig") as fh:
            rd = csv.reader(fh)
            head = next(rd, None)
            if not head:
                continue
            cols, seen = {}, set()
            for j, h in enumerate(head):   # some of these files repeat or blank a column name
                ch = choice_of(h) if j and cell(h) else None
                if ch and ch[0] not in seen:
                    cols[j] = ch
                    seen.add(ch[0])
            for r in rd:
                for j, ch in cols.items():
                    v = num(r[j]) if j < len(r) else None
                    if ch and v is not None:
                        res.add(cell(r[0]), contest, ch[0], ch[1], v)


# -------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", help="BOE precinct-by-precinct PDF, or a folder of parsed CSVs")
    ap.add_argument("--date", required=True, help="election date, YYYY-MM-DD")
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--code", default="DAY", help="precinct code prefix the BOE uses for the city")
    ap.add_argument("--expect", type=int, default=92,
                    help="precincts the city should have (Dayton: 92 from 2022, 95 before)")
    args = ap.parse_args()

    res = Results(args.code)
    if os.path.isdir(args.source):
        read_csvdir(args.source, res)
    elif args.source.lower().endswith(".csv"):
        read_boesheet(csv_rows(args.source), res)
    elif args.source.lower().endswith(".xlsx"):
        read_boesheet(xlsx_rows(args.source), res)
    else:
        read_pdf(args.source, res)
    res.finish()

    precincts = sorted({k[0] for k in res.votes}, key=lambda p: (int(p.split("-")[0]), p))
    problems = list(res.conflicts)
    if len(precincts) != args.expect:
        problems.append(f"found {len(precincts)} precincts, expected {args.expect}")

    # contests where the city's precincts took part
    kept = [c for c in res.order if any(k[1] == c for k in res.votes)]
    n_rowcheck, n_totcheck = 0, res.n_totals
    for c in kept:
        choices = [ch for (cc, ch) in res.party if cc == c]
        if c == STATS:
            continue
        real = [ch for ch in choices if ch not in TOTALS]
        for p in precincts:
            if (p, c, "Total Votes Cast") not in res.votes:
                continue
            n_rowcheck += 1
            s = sum(res.votes.get((p, c, ch), 0) for ch in real)
            if s != res.votes[(p, c, "Total Votes Cast")]:
                problems.append(f"{c} / {p}: choices add to {s}, Total Votes Cast is {res.votes[(p, c, 'Total Votes Cast')]}")
    problems += res.bad_totals

    out_dir = os.path.join(DATA_DIR, "results")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{args.prefix}_{args.date}.csv")
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["precinct", "contest", "choice", "party", "votes"])
        for c in kept:
            for (cc, ch), party in res.party.items():
                if cc != c:
                    continue
                for p in precincts:
                    if (p, c, ch) in res.votes:
                        w.writerow([p, c, ch, party, res.votes[(p, c, ch)]])

    reg = sum(res.votes.get((p, STATS, "registered"), 0) for p in precincts)
    bal = sum(res.votes.get((p, STATS, "ballots"), 0) for p in precincts)
    print(f"{args.date}: {len(precincts)} precincts from {res.rows:,} rows; {len(kept) - 1} contests; "
          f"registered {reg:,}, ballots {bal:,} ({100 * bal / reg:.1f}%)" if reg else f"{args.date}: no statistics found")
    print(f"  checks: {n_rowcheck:,} precinct totals, {n_totcheck:,} report totals; {len(problems)} problem(s)")
    for p in problems[:25]:
        print("   ! " + p)
    if len(problems) > 25:
        print(f"   ! ...and {len(problems) - 25} more")
    print(f"  wrote {out}")


if __name__ == "__main__":
    main()
