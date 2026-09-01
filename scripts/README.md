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
