#!/usr/bin/env python3
"""sos_bundle.py -- Inline the data files into the citywide map page to make
a single self-contained HTML file you can send or deploy.

    python3 scripts/sos_bundle.py --prefix dayton            # -> dayton_share.html (aggregates only)
    python3 scripts/sos_bundle.py --prefix dayton --doors    # -> dayton_doors_share.html (adds address-level dots)

The default bundle has NO addresses: precinct / ward / neighborhood / block
totals only, with small areas suppressed. The --doors bundle shows which
addresses voted in which election; keep it behind the password.
"""
import argparse
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--doors", action="store_true")
    args = ap.parse_args()
    p = args.prefix
    html = open(os.path.join(ROOT, f"{p}_map.html"), encoding="utf-8").read()
    data_tag = f'<script src="data/{p}_data.js"></script>'
    doors_tag = f'<script src="data/{p}_doors.js" onerror="void 0"></script>'
    assert data_tag in html and doors_tag in html, "script tags not found in map page"
    read = lambda name: open(os.path.join(ROOT, "data", name), encoding="utf-8").read().replace("</", "<\\/")  # noqa: E731
    html = html.replace(data_tag, "<script>" + read(f"{p}_data.js") + "</script>")
    html = html.replace(doors_tag, "<script>" + read(f"{p}_doors.js") + "</script>" if args.doors else "")
    out = os.path.join(ROOT, f"{p}_doors_share.html" if args.doors else f"{p}_share.html")
    open(out, "w", encoding="utf-8").write(html)
    print(f"Wrote {out} ({os.path.getsize(out) / 1e6:.1f} MB)" + ("  ** contains address-level data **" if args.doors else ""))


if __name__ == "__main__":
    main()
