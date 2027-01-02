"""
Checks for the Episodic Pivot page.

    python scripts/build_ep.py            # first: writes site/ep-data.js and site/ep-hist.js
    python tests/check_ep.py              # add --sample 400 for more stocks, --site / --data for other folders

1. Store parsers (nse_ep.py) on answers shaped like NSE's event calendar, integrated-filing list and price-band file.
2. Growth arithmetic against TradingView's own year-on-year fields (three companies read on 2 Jan 2027).
3. The EP database against an independent re-computation, one stock at a time with plain pandas, from the same NSE store:
   which days are EP days, gap, day change, close position, volume multiple, forward returns, best / worst point, the
   first close below the EP-day low and the 20-session exit. The build works on whole-market arrays; this does not.
4. Every stored score equals the sum of its five parts, and the parts are within their maxima.
5. If Node.js is installed: the page's own scoring functions (site/ep.html) give the same price and volume parts.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_data as bd  # noqa: E402
import build_ep as ep  # noqa: E402
import build_momentum as mo  # noqa: E402
import nse_data as nse  # noqa: E402
import nse_ep as eps  # noqa: E402

FAILS = []


def ok(cond, label, detail=""):
    print(("  ok   " if cond else "  FAIL ") + label + (f"  ({detail})" if detail else ""))
    if not cond:
        FAILS.append(label)


def read_js(path: Path, prefix: str):
    txt = path.read_text(encoding="utf-8")
    return json.loads(txt[len(prefix):].rstrip().rstrip(";"))


# --------------------------------------------------------------------------- 1. parsers
def check_parsers():
    print("1. Store parsers")
    cal = eps.parse_calendar([
        {"symbol": "ADROITIND", "company": "Adroit Industries (India) Limited", "purpose": "Financial Results",
         "bm_desc": "... to inter-alia consider and approve the Unaudited Financial results ...", "date": "12-Oct-2026"},
        {"symbol": "HCLTECH", "company": "HCL Technologies Limited", "purpose": "Financial Results/Dividend", "bm_desc": "", "date": "12-Jan-2027"},
        {"symbol": "YESBANK", "company": "Yes Bank Limited", "purpose": "Fund Raising", "bm_desc": "to consider raising of funds", "date": "30-Dec-2026"},
        {"symbol": "MANOMAY", "company": "Manomay Tex India Limited", "purpose": "Bonus/Other business matters", "bm_desc": "", "date": "18-Jan-2027"},
        {"symbol": "ZEEMEDIA", "company": "Zee Media", "purpose": "Other business matters",
         "bm_desc": "To consider and approve the Un-audited financial results for the period ended September 30, 2026", "date": "14-Nov-2026"},
        {"symbol": "HCLTECH", "company": "HCL Technologies Limited", "purpose": "Other business matters", "bm_desc": "", "date": "12-Jan-2027"},
        {"symbol": "", "purpose": "Financial Results", "date": "12-Jan-2027"}, {"symbol": "X", "purpose": "Financial Results", "date": "soon"},
    ])
    got = {(r.symbol, r.date): r.purpose for r in cal.itertuples()}
    ok(got == {("ADROITIND", "2026-10-12"): "R", ("HCLTECH", "2027-01-12"): "RDO", ("YESBANK", "2026-12-30"): "F", ("MANOMAY", "2027-01-18"): "NO",
               ("ZEEMEDIA", "2026-11-14"): "RO"}, "event calendar: dates, purpose codes, results found in the text, duplicates merged", str(got))
    res = eps.parse_results([
        {"symbol": "ORCHASP", "broadcast_Date": "11-Nov-2026 22:33:26", "creation_Date": "11-Nov-2026 22:33:38", "qe_Date": "30-SEP-2026", "type_Sub": "Original", "consolidated": "Consolidated"},
        {"symbol": "ORCHASP", "broadcast_Date": "11-Nov-2026 22:31:02", "qe_Date": "30-SEP-2026", "type_Sub": "Original", "consolidated": "Standalone"},
        {"symbol": "HEGAM", "broadcast_Date": None, "creation_Date": "01-Jan-2027 19:39:30", "qe_Date": "30-SEP-2026", "type_Sub": "Revision"},
        {"symbol": "SITINET", "broadcast_Date": "30-Jun-2025 20:00:09", "qe_Date": "31-MAR-2025", "type_Sub": "Original"},
        {"symbol": "BAD", "broadcast_Date": "", "creation_Date": "", "qe_Date": "30-SEP-2026", "type_Sub": "Original"},
    ])
    got = {(r.symbol, r.qe): r.ts for r in res.itertuples()}
    ok(got == {("ORCHASP", "2026-09-30"): "2026-11-11 22:31", ("SITINET", "2025-03-31"): "2025-06-30 20:00"},
       "results filings: earliest original broadcast per company and quarter, revisions ignored", str(got))
    bands = eps.parse_bands(b"Symbol,Series,Security Name,Band,Remarks\nAAA,EQ,Aaa Ltd,20,-\nBBB,BE,Bbb Ltd,5,-\nCCC,EQ,Ccc Ltd,No Band,-\nDDD,SM,Ddd Ltd,20,-\nBBB,EQ,Bbb Ltd,10,-\n")
    ok(dict(zip(bands["symbol"], bands["band"])) == {"AAA": "20", "BBB": "10", "CCC": "none"}, "price-band file: main-board series, 'No Band', EQ wins over BE")
    with tempfile.TemporaryDirectory() as tmp:
        st = eps.EpStore(Path(tmp))
        st.put_calendar(cal, "2026-01-01", "2027-12-31")
        moved = pd.DataFrame([{"symbol": "HCLTECH", "date": "2027-01-13", "purpose": "RD"}])
        st.put_calendar(moved, "2027-01-03", "2027-02-28")          # the refresh window replaces what it covers (a rescheduled meeting)
        c2 = st.load_calendar()
        ok(set(zip(c2["symbol"], c2["date"])) == {("ADROITIND", "2026-10-12"), ("YESBANK", "2026-12-30"), ("ZEEMEDIA", "2026-11-14"), ("HCLTECH", "2027-01-13")},
           "calendar refresh replaces its window and keeps older rows")
        st.add_results(res)
        st.add_results(pd.DataFrame([{"symbol": "ORCHASP", "ts": "2026-11-12 09:00", "qe": "2026-09-30"}]))
        r2 = st.load_results()
        ok(len(r2) == 2 and r2[r2["symbol"] == "ORCHASP"]["ts"].iloc[0] == "2026-11-11 22:31", "results store keeps the first broadcast")


# --------------------------------------------------------------------------- 2. growth arithmetic
TV_REAL = {   # total_revenue_fq_h, earnings_per_share_diluted_fq_h (newest first) and TradingView's own YoY % for the latest quarter
    "PERSISTENT": ([46639040000, 43032270000, 40559370000, 37782050000, 35807200000], [22.2222, 30.5079, 33.55, 27.94, 30.1451], 30.250452, -26.282547),
    "WAAREERTL": ([10578400000, 9242506000, 11023965000, 8510607000, 7747792000], [7.0776, 11.09, 14.9252, 11.5212, 11.13], 36.534383, -36.409704),
    "DCBBANK": ([22997500000, 21806400000, 21187800000, 20823000000, 20088400000], [7.29, 6.58, 6.35, 5.72, 5.81], 14.481492, 25.473322),
}


def check_growth():
    print("2. Growth arithmetic vs TradingView's own fields")
    for sym, (rev, eps_, sg, eg) in TV_REAL.items():
        q = {"rev": ep._arr(rev), "eps": ep._arr(eps_), "pat": ep._arr([]), "ebd": ep._arr([])}
        g = ep.growth_at(q, 0)
        ok(abs(g["sg"] - sg) < 1e-3 and abs(g["eg"] - eg) < 1e-3, f"{sym}: sales {g['sg']:+.2f}% , EPS {g['eg']:+.2f}%")
    q = {"rev": ep._arr([120, 100, 100, 100, 100, 100, 100, 100, 100]), "eps": ep._arr([1, 1, 1, 1, 1]), "pat": ep._arr([5, -3, -2, -8, -9]), "ebd": ep._arr([])}
    g = ep.growth_at(q, 0)
    ok(g["turn"] and g["acc"] and g["ath_s"] and not g["ath_e"], "turnaround, acceleration and record-quarter flags")
    ok(ep.quarter_back(dt.date(2026, 9, 30), 1) == dt.date(2026, 6, 30) and ep.quarter_back(dt.date(2026, 3, 31), 1) == dt.date(2025, 12, 31)
       and ep.quarter_back(dt.date(2026, 12, 31), -1) == dt.date(2027, 3, 31), "quarter arithmetic")


# --------------------------------------------------------------------------- 3. independent re-computation
def check_events(site: Path, data: Path, sample: int):
    print("3. EP database vs an independent per-stock computation")
    D, H = read_js(site / "ep-data.js", "window.EP_DATA="), read_js(site / "ep-hist.js", "window.EP_HISTORY=")
    dates, rules, ec = D["meta"]["dates"], D["meta"]["rules"], H["ec"]
    E = pd.DataFrame(H["ev"], columns=ec)
    E["sym"] = [H["syms"][j][0] for j in E["j"]]
    store = nse.EodStore(data)
    ref = bd.load_reference(None, store.meta, offline=True)
    df, _ev, _nd = mo.load_store(store, ref, dt.date.fromisoformat(dates[0]))
    df = df[df["series"].isin({"EQ", "BE", "BZ"})]
    idx = pd.DatetimeIndex(dates)
    random.seed(11)
    with_ev = sorted(set(E["sym"]))
    rest = sorted(set(df["symbol"]) - set(with_ev))
    syms = random.sample(with_ev, min(sample, len(with_ev))) + random.sample(rest, min(sample // 4, len(rest)))
    last = len(dates) - 1
    keep_moves = ep.KEEP_MOVES
    n_ev = n_bad = n_num = 0
    worst = {}
    for sym in syms:
        g = df[df["symbol"] == sym].drop_duplicates("date").set_index("date").reindex(idx)
        tr = g["close"].notna() & (g["volume"].fillna(0) > 0) & g["open"].notna()
        o, h, l, c, v, val = (g[k].where(tr) for k in ("open", "high", "low", "close", "volume", "value"))
        cf = c.ffill()
        pc = cf.shift(1)
        gap, chg = (o / pc - 1) * 100, (c / pc - 1) * 100
        clv = ((c - l) / (h - l)).where(h > l, 0.5)
        rv = v / v.shift(1).rolling(50, min_periods=20).mean()
        liq = val.shift(1).rolling(20, min_periods=10).mean() / 1e7
        sh = (g["mcr"] / cf).where((g["mcr"] > 0) & (cf > 0)).ffill().bfill()
        mc = sh * pc
        pos = pd.Series(np.where(tr, np.arange(len(idx)), np.nan), index=idx).ffill().shift(1)
        fresh = (np.arange(len(idx)) - pos.fillna(-99).to_numpy()) <= 3
        ser = g["series"].where(tr).ffill()
        uph = (h / pc - 1) * 100
        atlim = pd.Series(False, index=idx)
        for b in ep.BANDS:
            atlim |= (uph - b).abs() <= 0.12
        lock = atlim & ((h - l) / h < 0.004) & (o >= h * 0.996)
        uni = tr & fresh & ser.isin(["EQ", "BE"]) & (pc >= rules["min_price"]) & (liq >= rules["min_liq"]) & (mc >= rules["min_mcap"]) & (tr.cumsum() > ep.MIN_BARS)
        is_gap = uni & (gap >= rules["gap"]) & ((rv >= rules["gap_rvol"]) | lock)
        is_move = uni & ~is_gap & (gap < rules["gap"]) & (chg >= rules["move_chg"]) & (rv >= rules["move_rvol"]) & (clv >= rules["move_clv"])
        mine = {}
        for t in np.flatnonzero((is_gap | is_move).to_numpy()):
            mine[int(t)] = 0 if is_gap.iloc[t] else 1
        theirs = {int(r.t): r for r in E[E["sym"] == sym].itertuples()}
        # gaps must match exactly; no-gap moves are pruned by the build when old and without a results link
        for t, ty in mine.items():
            if ty == 0 or t >= last - keep_moves + 1:
                n_ev += 1
                if t not in theirs or theirs[t].ty != ty:
                    n_bad += 1
        for t, r in theirs.items():
            if t not in mine or mine[t] != r.ty:
                n_bad += 1
                continue
            C = float(c.iloc[t])
            exp = {"gap": gap.iloc[t], "chg": chg.iloc[t], "rv": rv.iloc[t], "g1": (o.shift(-1).iloc[t] / C - 1) * 100,
                   "mfe": (h.iloc[t + 1:t + 21].max() / C - 1) * 100 if t < last else np.nan, "mae": (l.iloc[t + 1:t + 21].min() / C - 1) * 100 if t < last else np.nan,
                   "rk": (C / float(l.iloc[t]) - 1) * 100}
            for k in (5, 10, 20, 40, 60):
                exp[f"f{k}"] = (cf.iloc[t + k] / C - 1) * 100 if t + k <= last else np.nan
            for k, x in exp.items():
                got = getattr(r, k)
                if got is None or (isinstance(got, float) and math.isnan(got)):
                    if np.isfinite(x) and k != "rv":
                        worst[k] = max(worst.get(k, 0), 99)
                    continue
                if not np.isfinite(x):
                    worst[k] = max(worst.get(k, 0), 99)
                    continue
                n_num += 1
                worst[k] = max(worst.get(k, 0), abs(got / 10 - x))
            worst["clv"] = max(worst.get("clv", 0), abs(r.clv / 100 - float(clv.iloc[t])))
            # first close below the EP-day low, and the plain 20-session hold with the stop at that low
            stop, kf, t20 = float(l.iloc[t]), 0, None
            last_c, last_k = C, 0
            for k in range(1, 121):
                u = t + k
                if u > last:
                    break
                cu = c.iloc[u]
                if not np.isfinite(cu):
                    continue
                last_c, last_k = float(cu), k
                if kf == 0 and cu < stop and k <= 60:
                    kf = k
                if t20 is None:
                    if l.iloc[u] < stop:
                        t20 = (min(float(o.iloc[u]), stop), k)
                    elif k >= 20:
                        t20 = (float(cu), k)
            if t20 is None:
                t20 = (last_c, last_k)
            if r.kf != kf:
                worst["kf"] = max(worst.get("kf", 0), 99)
            if t20[1]:
                worst["t20"] = max(worst.get("t20", 0), abs((r.t20 or 0) / 10 - (t20[0] / C - 1) * 100))
                if r.t20k != t20[1]:
                    worst["t20k"] = 99
    ok(n_bad == 0, f"{len(syms)} stocks: the same {n_ev:,} EP days on both sides", f"{n_bad} differences")
    tol = {"clv": 0.006, "kf": 0.5, "t20k": 0.5}
    bad = {k: round(x, 3) for k, x in worst.items() if x > tol.get(k, 0.051)}
    ok(not bad, f"{n_num:,} figures agree to the stored rounding (0.1 point)", f"largest gaps: {bad}" if bad else "largest difference " + str(round(max(worst.values()), 3)))
    return D, E


# --------------------------------------------------------------------------- 4. scores
def check_scores(D, E):
    print("4. Scores")
    parts = np.array([p for p in E["parts"]], dtype=float)
    ok(bool((np.abs(parts.sum(axis=1) - E["sc"].to_numpy()) <= 2.5).all()), "every score is the sum of its parts (each rounded)")
    ok(bool((parts.max(axis=0) <= np.array([30, 25, 10, 25, 10])).all() and (parts.min() >= 0)), "parts within their maxima",
       f"max {parts.max(axis=0).astype(int).tolist()}")
    rec = pd.DataFrame(D["events"], columns=D["meta"]["ec"])
    rows = {i: dict(zip(D["meta"]["sc"], r)) for i, r in enumerate(D["stocks"])}
    miss = [r.sym for r in rec.itertuples() if r.j >= 0 and rows[r.j]["s"] != r.sym]
    ok(not miss, "recent EP days point at the right stock rows")
    return rec


# --------------------------------------------------------------------------- 5. the page's scoring functions
def check_page(site: Path, rec: pd.DataFrame):
    print("5. The page's scoring functions (Node.js)")
    node = shutil.which("node")
    if not node:
        print("  skipped: Node.js not found")
        return
    html = (site / "ep.html").read_text(encoding="utf-8")
    fns = []
    for name in ("scorePrice", "scoreVolume"):
        m = re.search(r"function " + name + r"\(.*?\n}\n", html, re.S)
        if not m:
            ok(False, f"{name} found in ep.html")
            return
        fns.append(m.group(0))
    cases = []
    for r in rec.itertuples():
        lock, half = bool(r.fl & 1), bool(r.fl & 128)
        cases.append([r.gap / 10, r.chg / 10, r.clv / 100, (r.adr or 0) / 10, lock, half and r.ty == 0, r.ty, None if r.rv is None else r.rv / 10, r.parts[1], r.parts[2]])
    js = "const isNum=v=>typeof v==='number'&&isFinite(v);\n" + "\n".join(fns) + "\nconst C=" + json.dumps(cases) + """;
let bad=0; for(const c of C){ const p=scorePrice(c[0],c[1],c[2],c[3],c[4],c[5],c[6]), v=scoreVolume(c[7],c[4]); if(Math.round(p)!==c[8]||Math.round(v)!==c[9]) bad++; }
console.log(JSON.stringify({n:C.length,bad}));"""
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=60)
    try:
        res = json.loads(out.stdout.strip().splitlines()[-1])
    except Exception:
        ok(False, "page scoring ran", out.stderr[:200])
        return
    # the build scores the figures as stored (one decimal), so the page must reproduce them exactly
    ok(res["bad"] == 0, f"price and volume parts of {res['n']:,} recent EP days are reproduced exactly by the page's functions", f"{res['bad']} differ")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default=str(ROOT / "site"))
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--sample", type=int, default=150, help="stocks re-computed independently (default 150)")
    args = ap.parse_args()
    site, data = Path(args.site), Path(args.data)
    check_parsers()
    check_growth()
    if not (site / "ep-hist.js").exists():
        print("3-5 skipped: run scripts/build_ep.py first (site/ep-hist.js not found)")
    else:
        D, E = check_events(site, data, args.sample)
        rec = check_scores(D, E)
        check_page(site, rec)
    print("\n" + ("ALL CHECKS PASSED" if not FAILS else f"{len(FAILS)} CHECK(S) FAILED: " + "; ".join(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
