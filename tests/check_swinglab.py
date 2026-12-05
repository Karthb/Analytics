"""
Sanity checks for the Swing Lab build (run after scripts/build_swinglab.py).

    python tests/check_swinglab.py

* The Market Lab port reproduces the two HAL trades shown in Market Lab's README screenshot
  (VCP tightening break, 3R / 40 days): 12 Nov 25 4885 -> 4425 (-1.24R, -9.76%) and 07 Aug 26 4925 -> 4680
  (-0.57R, -5.32%). Skipped if the store does not cover those dates.
* Every featured system has a model portfolio, every rule has a best exit, and the data file is valid JSON.
"""
import json
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    d = json.loads((ROOT / "site" / "swinglab-data.js").read_text()[len("window.SL_DATA="):-2])
    dates = d["meta"]["dates"]
    bad = 0
    for s in d["systems"]:
        if not d["sims"].get(s["key"]):
            print("no model portfolio for", s["id"]); bad += 1
    missing = [x["id"] for x in d["strategies"] if x["id"] not in d["best"]]
    if missing:
        print("no best exit for", missing); bad += 1
    k = zlib.crc32(b"HAL") % d["meta"]["shards"]
    s = (ROOT / "site" / "sl-hist" / f"h{k:02d}.js").read_text()
    hal = json.loads(s[s.index(",") + 1:s.rindex(")")])["s"].get("HAL", {})
    trades = (hal.get("tr") or {}).get("vcp|rr3_40|open", [])
    got = {(dates[t[0]], t[2], t[3], t[6], t[7]) for t in trades}
    for want in [("2025-11-12", 4885.0, 4425.0, -9.76, -1.24), ("2026-08-07", 4925.0, 4680.0, -5.32, -0.57)]:
        if want[0] < d["meta"]["test_start"]:
            continue
        if want not in got:
            print("HAL trade missing (Market Lab README):", want, "got", sorted(got)); bad += 1
        else:
            print("HAL trade matches Market Lab:", want)
    print(f"{len(d['stats'])} rule x exit x entry results, {len(d['sims'])} portfolios, radar {len(d['radar']['ready'])} ready / {len(d['radar']['fired'])} fired")
    print("OK" if not bad else f"{bad} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
