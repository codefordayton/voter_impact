# Adding a new neighborhood

All commands run from the repo root. Replace `NAME` with a short prefix
(e.g. `westside`, `greenwich`). Outputs land in `data/NAME_*`.

## 1. Discover the precinct list

Geocode a known anchor address in the neighborhood and ask what precinct
it's in, then expand outward one hop at a time with `--neighbors` until
you've covered the target area:

```
python3 scripts/fetch_precincts.py --locate "33 Barnett St, Dayton, OH 45402" --neighbors
```

Repeat `--locate --neighbors` on a few more addresses near the edges of the
neighborhood, unioning the precinct lists, until you have the full set
(e.g. `5-A 6-B 7-A 7-B 13-A 13-B 14-B 19-A 19-B 19-C`). Write the final list
down -- it's the input to steps 2 and 3.

## 2. Pull full BOE walking lists for those precincts

Request one PDF per precinct from the Montgomery County BOE ("walking
list" / voter list export), covering ALL registered voters in the
precinct -- not a pre-filtered subset. Save them as `v<ward><letter>.pdf`
(e.g. `v5a.pdf`, `v7b.pdf`) wherever you like (`~/Downloads` is fine).

`parse_walking_lists.py` (step 3) prints a per-file validation table and
will WARN loudly if a file has zero never-voted rows or no vote dates
before 2021 -- that's the signature of a "hidden filter": a BOE export
that was silently limited to recent/active voters looks complete (it
parses fine, numbers look plausible) but is missing exactly the
never-voted and lapsed voters GOTV canvassing cares about most. If you see
that warning, go back to the BOE and re-request the unfiltered full list
for that precinct.

## 3. Run the pipeline with a new --prefix

```
python3 scripts/parse_walking_lists.py v5a.pdf v6b.pdf v7a.pdf v7b.pdf v13a.pdf v13b.pdf v14b.pdf v19a.pdf v19b.pdf v19c.pdf --prefix NAME
python3 scripts/geocode_addresses.py --prefix NAME
python3 scripts/build_outputs.py --prefix NAME
python3 scripts/fetch_precincts.py 5-A 6-B 7-A 7-B 13-A 13-B 14-B 19-A 19-B 19-C --prefix NAME
```

Run them in this order -- each reads the previous step's `data/NAME_*`
output. `geocode_addresses.py` hits the Census batch geocoder and, for
anything it can't match, Nominatim (rate-limited to 1 req/sec, so a
neighborhood with a few dozen unmatched addresses takes under a minute).
Use `--skip-census-if-cached` to re-run without re-hitting either service
once `data/NAME_census_geocoded_raw.csv` and `data/NAME_address_coords.csv`
already exist (handy while iterating on later steps).

Check the printed summaries: geocode match rate should be high 90s%+
Census-matched; `build_outputs.py`'s "voters excluded for missing coords"
should be small (single digits to low tens, not hundreds).

## 4. Build the map page

Copy the West Side map as a template and re-point it at the new data:

```
cp westside_map.html NAME_map.html
```

In `NAME_map.html`, update:
- `<title>` and any header text mentioning "West Side" / voter counts
- the two `<script src="data/westside_*_geojson.js">` tags -> `data/NAME_*_geojson.js`
- the precinct chips (`<button data-pc="...">`) and their `--pc-*` colors in
  the `pc` map in the inline `<script>` -- one chip + color per precinct
  from step 1's list
- `map.setView([lat, lon], zoom)` -- center on the new neighborhood
- the `LANDMARKS` array -- swap in the new neighborhood's community
  anchor points (name, address, `[lat, lon]`)

Then build the deployable share bundle (data inlined, no external file
fetches) and stage it for Railway:

```
python3 - <<'EOF'
import re
html = open("NAME_map.html").read()
for kind in ("precincts", "voters"):
    js = open(f"data/NAME_{kind}_geojson.js").read()
    html = html.replace(
        f'<script src="data/NAME_{kind}_geojson.js"></script>',
        f'<script>{js}</script>',
    )
open("NAME_share.html", "w").write(html)
EOF

cp NAME_share.html deploy/site/NAME.html
cd deploy && railway up
```

---

# Citywide map from the Secretary of State voter file

`dayton_map.html` covers all of Dayton, election by election, from the SOS
county voter file rather than BOE walking-list PDFs. Five steps, all
stdlib-only, all writing to `data/dayton_*` (gitignored):

```
python3 scripts/sos_import.py ~/Downloads/MONTGOMERY.txt --prefix dayton
python3 scripts/sos_geocode.py --prefix dayton
python3 scripts/sos_boundaries.py --prefix dayton --neighborhoods ../neighborhood_map/static/js/neighborhoods.json
python3 scripts/sos_polling.py ~/Downloads/precinctcounts.csv --prefix dayton   # optional: BOE polling places
python3 scripts/sos_build.py --prefix dayton
python3 scripts/sos_bundle.py --prefix dayton          # dayton_share.html, no addresses
python3 scripts/sos_bundle.py --prefix dayton --doors  # dayton_doors_share.html, address-level
```

Preview locally with `python3 -m http.server` and open `dayton_map.html`.

## When SOS posts a new file (e.g. November 2026 history)

Download the county file again from ohiosos.gov (Voter Files Download ->
Montgomery) and re-run `sos_import.py`, `sos_geocode.py`, `sos_build.py`,
`sos_bundle.py`. Nothing in the page is hard-coded to an election:

- `sos_import.py` prints every election column and flags ones that are still
  empty as PENDING. When "GENERAL 2026-11-03" shows a vote count instead of
  PENDING, the data has landed.
- `sos_geocode.py` keeps an address-keyed cache
  (`data/dayton_geocode_cache.csv`), so only new addresses hit the Census
  geocoder. Add `--nominatim 500` to try OpenStreetMap for the misses.
- The map defaults to the newest posted election and picks its like-for-like
  comparison (Nov 2026 midterm -> Nov 2022 midterm) automatically.

## Polling places

`sos_polling.py` reads the Board of Elections precinct list (precinct,
polling place name and address, registered voters by party), geocodes the
places and writes `data/dayton_polling.csv`. When that file exists,
`sos_build.py` groups precincts by it and the map shows a square for each
polling place. Without it the build falls back to the polling codes on the
county GIS precinct layer, which are out of date (49 codes for 36 real
places). Hand-corrected lat/lon in `dayton_polling.csv` survive a re-run.
Re-run it if the BOE moves polling places.

## Official results (Board of Elections)

`boe_results.py` turns one BOE "precinct by precinct" canvass into
`data/results/dayton_{date}.csv` (precinct, contest, choice, party, votes).
`sos_build.py` picks up every file in `data/results/` and the map gains an
"Official results" view: certified turnout and party vote share by precinct,
polling place or ward, for 16 elections from Mar 2020 to Nov 2026.

```
pip install pdfplumber        # only needed for the PDF reports
python3 scripts/boe_results.py data/11032026pp-Official-Final.pdf --date 2026-11-03 --prefix dayton
python3 scripts/boe_results.py ../lots/new_monty_lots/data/raw/elections24 --date 2024-11-05 --prefix dayton
python3 scripts/sos_build.py --prefix dayton
```

The source is one of:

- the BOE PDF titled "Precinct by Precinct" / "Statement of Votes Cast"
  (Electionware layout). Not the "Election Summary Report": that one has
  county totals only.
- the BOE's own CSV or .xlsx export of the same report (2021, Aug 2022).
- a folder of CSVs already parsed for the lots/new_monty_lots project.

Every run prints its checks. Read that output; zero problems is the bar.

- each precinct's choices add up to its "Total Votes Cast"
- every column adds up to the report's own "Totals" row (PDF and BOE CSV)
- no precinct gets two different numbers for the same choice. Wide contests
  are printed twice, the second copy cut off at the page edge and finished
  on a later page; copies are read once, not added.

Loaded (all with every Dayton check passing):

| Election | Source | Notes |
|---|---|---|
| Mar 2020, Nov 2020 | PDF | 95 precincts, `--expect 95` |
| May 2021 | BOE CSV | 95 precincts; matches the PDF number for number |
| Nov 2021 | BOE CSV | 95 precincts |
| May 2022, Nov 2022 | PDF | |
| Aug 2022 | BOE .xlsx | second 2022 primary (state legislature) |
| May 2023, Aug 2023 | PDF | |
| Nov 2023, Nov 2024, Nov 2025 | lots CSV folders | |
| Mar 2024, May 2025, May 2026, Nov 2026 | PDF | |

Known oddities, all in the source reports:

- In three reports the BOE's own "Totals" row is wrong for one contest and
  the importer says so: Nov 2020 Miami Valley CTC levy, May 2022 REP
  Governor, Aug 2022 REP State Senator and State Central Committee (5th
  District), May 2023 Vandalia-Butler income tax. The precinct rows are
  fine (Dayton's row checks pass). The Nov 2023 lots folder has a duplicate
  row for a Preble County contest outside Dayton.
- Candidate names in the PDFs are printed sideways and come out with words
  out of order; the party tag is reliable and is what the map uses.

How the map uses them:

- Dayton redrew its precinct lines in early 2022 (95 precincts became 92,
  and many others moved). Ward totals did not change, so Mar 2020, Nov 2020,
  May 2021 and Nov 2021 are shown **by ward only**. Do not compare a precinct or
  polling place across that line.
- Primaries: the party-share buttons show which party's ballot voters
  asked for (`ballots_dem` / `ballots_rep` / `ballots_lib` in
  `_statistics`), not a contest.
- Odd-year and special elections have no partisan citywide contest, so they
  show turnout only.

## Partner activity

`interventions/dayton_interventions.csv` drives the pins:
`name,partner,type,address,lat,lon,start,end,notes,example`. Rows need
lat/lon (`fetch_precincts.py --locate "address"` prints them). Set
`example` to 1 for placeholders; the map labels them as such. Re-run
`sos_build.py` after editing.

## What the numbers mean

Everything is computed from people registered in Dayton on the file date,
at their current address:

- eligible(e): registered on/before election e. voted(e): any mark in that
  election's column. Turnout = voted / eligible.
- The file only contains people still on the rolls. Voters who lapsed, moved
  away or were cancelled are gone, so older elections skew toward steady
  voters and their turnout reads HIGHER than the official results (Nov 2020
  shows ~75% here). Compare areas with each other, or with the city, rather
  than reading old turnout as an absolute. The map's "Change" view subtracts
  the citywide change by default for this reason.
- The file records who voted, never how. Candidate vote shares (e.g. the
  Libertarian pattern at specific polling places) need BOE precinct results.
- Areas with fewer than 10 voters are suppressed on the map.
