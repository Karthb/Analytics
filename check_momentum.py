"""
Checks for the Momentum page build against Market Strength's own numbers (from its video of 10 Dec 2026).

    python tests/check_momentum.py

Rebuilds the page data as of 16 Oct 2026 into a temporary folder (scripts/build_momentum.py --until 2026-10-16
--no-charts) and compares:
  * 1M / 3M / 6M returns and distance from the 52-week high on 16 Oct 2026, and the short-term (0/20/40/40) score,
    with the video's Momentum-ranking table (CUPID, STLTECH, SKYGOLD, E2E, BIRLACABLE, HFCL, KMEW)
  * the near-breakout pivot price, age and 10-week range with the video's Near-breakout list (6 stocks)
  * the "End of Aug 2026" month-end snapshot: month-end 1M / 3M / 6M returns and the next month's result
Skipped when the NSE store does not cover those dates (it keeps about 5 years).
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TODAY = {  # symbol: (1M, 3M, 6M, from 52w high %, score 0/20/40/40)
    "CUPID": (26.3, 64.7, 270.1, -4.1, 90.4), "STLTECH": (5.9, 66.4, 237.8, -17.6, 76.5), "SKYGOLD": (33.8, 70.7, 146.8, -1.3, 71.2),
    "E2E": (15.9, 71.6, 156.3, -9.2, 66.2), "BIRLACABLE": (-9.5, 89.6, 144.4, -17.3, 60.9), "HFCL": (20.2, 20.1, 179.8, -7.2, 52.1),
    "KMEW": (22.9, 38.4, 81.5, -1.8, None),
}
PIVOTS = {  # symbol: (pivot, age in sessions, 10-week range %)
    "NYKAA": (346.45, 7, 9.6), "KARURVYSYA": (358.65, 35, 14.9), "MBAPL": (173.5, 11, 13.0),
    "AUROPHARMA": (1740.0, 15, 8.1), "SHRIPISTON": (4843.0, 13, 14.3), "KTKBANK": (345.9, 28, 13.7),
}
AUG = {  # symbol: (6M, 3M, 1M, next month)
    "SETL": (196.2, 177.0, 34.3, 7.7), "MOREPENLAB": (145.4, 147.8, 87.9, 29.0), "CUPID": (244.9, 117.3, 21.6, 13.6),
    "SHILPAMED": (182.0, 90.3, 55.3, 19.6), "WELCORP": (189.7, 73.7, 44.9, 2.0), "CYIENTDLM": (169.7, 100.4, 25.8, 4.3),
    "RPEL": (150.7, 83.5, 45.6, 5.3), "YASHO": (169.5, 103.0, 9.1, -5.5), "ATHERENERG": (141.6, 78.2, 36.3, -18.5),
}


def close(a, b, tol):
    return a is not None and b is not None and abs(a - b) <= tol


def main() -> int:
    store = ROOT / "data" / "eod"
    if not (store / "2026" / "20261016.csv.gz").exists() or not (store / "2025" / "20250102.csv.gz").exists():
        print("SKIP: the NSE store does not cover 2025-01 .. 2026-10-16")
        return 0
    bad = 0
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_momentum.py"), "--until", "2026-10-16", "--no-charts",
                            "--now", "2026-10-16T18:00", "--site", tmp], capture_output=True, text=True)
        if r.returncode:
            print(r.stdout[-2000:], r.stderr[-2000:])
            return 1
        d = json.loads((Path(tmp) / "momentum-data.js").read_text()[len("window.MO_DATA="):-2])
        h = json.loads((Path(tmp) / "momentum-hist.js").read_text()[len("window.MO_HISTORY="):-2])
    col = {c: i for i, c in enumerate(d["cols"])}
    by = {row[0]: row for row in d["rows"]}
    v = lambda row, k: row[col[k]]  # noqa: E731
    for sym, (m1, m3, m6, fh, sc) in TODAY.items():
        row = by.get(sym)
        if not row:
            print("missing", sym); bad += 1; continue
        c = v(row, "c")
        r1, r3, r6 = ((c / v(row, k) - 1) * 100 for k in ("a1", "a3", "a6"))
        f = (c / v(row, "h52") - 1) * 100
        s = 0.2 * r6 + 0.4 * r3 + 0.4 * r1
        ok = close(r1, m1, 0.11) and close(r3, m3, 0.11) and close(r6, m6, 0.11) and close(f, fh, 0.11) and (sc is None or close(s, sc, 0.11))
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'} {sym:11s} 1M {r1:6.1f} 3M {r3:6.1f} 6M {r6:6.1f} from high {f:5.1f} score {s:6.1f}   video {m1} {m3} {m6} {fh} {sc}")
    for sym, (pv, age, rg) in PIVOTS.items():
        row = by.get(sym)
        got = (v(row, "pv"), v(row, "pva"), v(row, "rg")) if row else None
        ok = bool(got) and close(got[0], pv, 0.01) and got[1] == age and close(got[2], rg, 0.051)
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'} pivot {sym:11s} {got}   video {(pv, age, rg)}")
    snap = next((s for s in h["snaps"] if s["d"] == "2026-08-31"), None)
    if not snap:
        print("BAD no End of Aug 2026 snapshot"); bad += 1
    else:
        idx = {h["syms"][j][0]: i for i, j in enumerate(snap["j"])}
        for sym, (m6, m3, m1, nx) in AUG.items():
            i = idx.get(sym)
            got = tuple(snap[k][i] / 100 if i is not None and snap[k][i] is not None else None for k in ("r6", "r3", "r1", "nx"))
            ok = all(close(a, b, 0.051) for a, b in zip(got, (m6, m3, m1, nx)))
            bad += not ok
            print(f"{'ok ' if ok else 'BAD'} Aug-26 {sym:11s} {got}   video {(m6, m3, m1, nx)}")
    print("all checks passed" if not bad else f"{bad} check(s) failed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
