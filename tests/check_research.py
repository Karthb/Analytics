"""
Checks for the Research Desk page.

    python tests/check_research.py                       # after scripts/build_research.py has written site/research-data.js
    python tests/check_research.py --page-json dump.json # also compare with the page's own numbers

What it does
 1. Re-implements the page's valuation engine (value per share by method and scenario, valuation score, weighted
    total, type and decision) in Python, straight from the rules on the Methodology tab, and runs it on every row of
    site/research-data.js. With --page-json it compares each result with what research.html computed.
    To make the dump, open research.html, press F12 and run in the console:
        copy(JSON.stringify(ROWS.map(r => [r.sym, r.vs, r.tot, r.cls, r.dec, r.V.val, r.V.imp, r.V.entry])))
    then paste into dump.json.
 2. Recomputes each section score in the report files (site/rd-hist) as the weighted mean of its components.
 3. Runs the NSE filings parsers on small answers in the exact shape NSE returns (taken from its site, 27 Dec 2026).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

OMEGA = 0.6


def isnum(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def clamp(x, a, b):
    return max(a, min(b, x))


def lin(v, lo, hi):
    return clamp((v - lo) / (hi - lo) * 10, 0, 10) if isnum(v) else None


def mean(a):
    x = [v for v in a if isnum(v)]
    return sum(x) / len(x) if x else None


def js_round1(x):
    """Math.round(x * 10) / 10 (half away from zero for positives, like JavaScript)."""
    return math.floor(x * 10 + 0.5) / 10


def v_earn(eps0, c, exit_pe, rr, pay):
    v = eps0 * (1 + c) ** 5 * exit_pe / (1 + rr) ** 5
    for t in range(1, 6):
        v += eps0 * (1 + c) ** t * pay / (1 + rr) ** t
    return v


def v_dcf(fcf0, c, rr, tg, nd, sh):
    if rr <= tg + 0.01:
        return None
    ev, f = 0.0, fcf0
    for t in range(1, 6):
        f *= 1 + c
        ev += f / (1 + rr) ** t
    ev += f * (1 + tg) / (rr - tg) / (1 + rr) ** 5
    return (ev - (nd or 0)) * 1e7 / sh


def v_resid(bv, roe, rr, pay):
    b, v, ri = bv, bv, 0.0
    for t in range(1, 6):
        ri = (roe - rr) * b
        v += ri / (1 + rr) ** t
        b *= 1 + roe * (1 - pay)
    v += ri * OMEGA / (1 + rr - OMEGA) / (1 + rr) ** 5
    return v


def mos_default(r):
    q = r["qual"]
    return 40 if not isnum(q) else 20 if q >= 7.5 else 30 if q >= 6 else 40


def eps_cagr(r, g, m):
    if r["loss"] or not isnum(r["m0"]) or r["m0"] <= 0 or not isnum(m) or not isnum(g):
        return None
    return ((1 + g / 100) ** 5 * clamp(m / r["m0"], 0.3, 2.5)) ** 0.2 - 1


def implied(r, exit_pe, rr, pay, px):
    if not (isnum(r["eps"]) and r["eps"] > 0) or not isnum(exit_pe) or not px > 0:
        return None
    lo, hi = -0.5, 1.0
    f = lambda c: v_earn(r["eps"], c, exit_pe, rr, pay) - px  # noqa: E731
    if f(lo) > 0:
        return lo
    if f(hi) < 0:
        return hi
    for _ in range(50):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def pctile(pq, pe):
    if not pq or not isnum(pe) or pe <= 0:
        return None
    xs, ps = pq[:7], [0, 10, 25, 50, 75, 90, 100]
    if pe <= xs[0]:
        return 0
    if pe >= xs[6]:
        return 100
    for i in range(1, 7):
        if pe <= xs[i]:
            return ps[i] if xs[i] == xs[i - 1] else ps[i - 1] + (ps[i] - ps[i - 1]) * (pe - xs[i - 1]) / (xs[i] - xs[i - 1])
    return 100


def value(r, meta):
    px = r["px"]
    g, m, ex = [r["g0"], r["g1"], r["g2"]], [r["m1"], r["m2"], r["m3"]], r["evx"] or [None] * 3
    roe = [r["roe0"], r["roe1"], r["roe2"]]
    rr, tg, pay = r["r"] / 100, meta["terminal_g"] / 100, r["pay"] if isnum(r["pay"]) else 0
    M = {k: [None] * 3 for k in "EDHB"}
    cg = [eps_cagr(r, g[k], m[k]) for k in range(3)]
    eps_ok = isnum(r["eps"]) and r["eps"] > 0
    for k in range(3):
        c = cg[k]
        if c is not None and eps_ok and isnum(ex[k]):
            M["E"][k] = v_earn(r["eps"], c, ex[k], rr, pay)
        if not r["fin"] and isnum(r["fcf0"]) and r["fcf0"] > 0 and isnum(r["sh"]) and r["sh"] > 0:
            M["D"][k] = v_dcf(r["fcf0"], c if c is not None else (g[k] / 100 if isnum(g[k]) else 0), rr, tg, r["nd"], r["sh"])
        if c is not None and eps_ok and r["pq"] and r["hq"]:
            M["H"][k] = r["eps"] * (1 + c) * r["pq"][2 + k]
        if r["fin"] and isnum(r["bv"]) and r["bv"] > 0 and isnum(roe[k]):
            M["B"][k] = v_resid(r["bv"], roe[k] / 100, rr, pay)
    for x in "DB":      # a method counts only if its base case is positive; a negative bear case is then floored at zero
        M[x] = [None if v is None else max(0.0, v) for v in M[x]] if (M[x][1] is not None and M[x][1] > 0) else [None] * 3
    val = [mean([M[x][k] for x in "EDHB"]) for k in range(3)]
    fair = val[1]
    up = [(v / px - 1) * 100 if isnum(v) and px > 0 else None for v in val]
    pe = px / r["eps"] if eps_ok and px > 0 else None
    mcap = r["mcap"]
    imp, pc, gsec = implied(r, ex[1], rr, pay, px), pctile(r["pq"], pe), meta["gsec"]
    fy = r["fcfy"] / mcap * 100 if (not r["fin"] and isnum(r["fcfy"]) and isnum(mcap) and mcap > 0) else None
    ey = 100 / pe if pe else None
    P = [(lin(up[1], -40, 40), 3), (lin(up[0], -60, -10), 1.5), (lin(pc, 90, 20), 1.5),
         (lin(pe / r["pei"] if (pe and isnum(r["pei"]) and r["pei"] > 0) else None, 1.8, 0.6), 1),
         (lin(ey, 0.5 * gsec, 1.6 * gsec), 1) if r["fin"] else (lin(fy, 0, 1.2 * gsec), 1),
         (lin((imp - cg[1]) * 100 if (imp is not None and cg[1] is not None) else None, 10, -5), 2)]
    have = [(s, w) for s, w in P if s is not None]
    wsum = sum(w for _, w in have)
    vs = sum(s * w for s, w in have) / wsum if wsum >= 4 else None
    if not isnum(fair):
        vs = 2
    vs = js_round1(vs) if isnum(vs) else None
    mos = mos_default(r)
    return {"val": val, "fair": fair, "entry": fair * (1 - mos / 100) if isnum(fair) else None, "vs": vs, "imp": imp, "mos": mos, "px": px}


def total(r, vs, W):
    S = {"biz": r["biz"], "fin": r["fq"], "gov": r["gov"], "gro": r["gro"], "val": vs, "comp": r["cmp"]}
    w = sum(W[k] for k in W if isnum(S[k]))
    t = sum(W[k] * S[k] for k in W if isnum(S[k]))
    return math.floor(t / w * 10 + 0.5) if w else None


def classify(r, vs, tot):
    n = lambda x: x if isnum(x) else 0  # noqa: E731
    if r["veto"] == 2:
        return "Avoid"
    if not isnum(tot) or tot < 40:
        return "Avoid"
    if r["loss"] or (isnum(r["fq"]) and r["fq"] < 3.5) or (r["mcap"] < 1000 and isnum(r["qual"]) and r["qual"] < 5):
        return "Speculative investment"
    if all(isnum(r[k]) for k in ("biz", "fq", "gov")) and r["biz"] >= 7.5 and r["fq"] >= 7 and r["gov"] >= 6.5 and r["comp5"] >= 4:
        return "High-quality compounder"
    if r["cyc"] == "c":
        return "Cyclical opportunity"
    if isnum(r["gro"]) and r["gro"] >= 6.5 and r["gro"] >= n(vs):
        return "Growth opportunity"
    if isnum(vs) and vs >= 6:
        return "Value opportunity"
    if n(r["gro"]) < 5 and n(vs) < 5 and not (isnum(r["qual"]) and r["qual"] >= 6):
        return "Avoid"
    return "Growth opportunity" if n(r["gro"]) >= n(vs) else "Value opportunity"


def decide(r, V, tot, cls):
    if r["veto"] == 2 or not isnum(tot):
        return "Avoid"
    if tot < 45 or (isnum(r["qual"]) and r["qual"] < 4.5):
        return "Avoid"
    if cls == "Avoid":
        return "Avoid"
    px = V["px"]
    if tot >= 68 and r["veto"] == 0 and isnum(r["gov"]) and r["gov"] >= 6 and isnum(V["vs"]) and V["vs"] >= 6 and isnum(V["entry"]) and px <= V["entry"] * 1.08:
        return "Buy"
    if tot >= 60 and isnum(V["fair"]) and px <= V["fair"] * 1.15:
        return "Hold"
    if (isnum(r["qual"]) and r["qual"] >= 6) or tot >= 55:
        return "Watchlist"
    return "Avoid"


def close(a, b, tol=1e-6):
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


def load_js(path: Path, prefix: str):
    s = path.read_text(encoding="utf-8")
    return json.loads(s[s.index(prefix) + len(prefix):s.rindex(";")])


def check_parsers() -> int:
    import nse_research as nr
    bad = 0

    def expect(name, got, want):
        nonlocal bad
        if got != want:
            bad += 1
            print(f"  FAIL {name}: got {got!r}, expected {want!r}")

    shp = nr.parse_shp([{"symbol": "TCS", "date": "30-SEP-2026", "pr_and_prgrp": "71.77", "public_val": "28.23", "employeeTrusts": "0", "broadcastDate": "19-OCT-2026 18:37:52"},
                        {"symbol": "RELIANCE", "date": "08-DEC-2021", "pr_and_prgrp": "50.62", "public_val": "49.38", "employeeTrusts": "0", "broadcastDate": "07-JAN-2022 03:25:01"}])
    expect("shareholding rows (mid-quarter filing dropped)", shp.values.tolist(), [["TCS", "2026-09-30", 71.77, 28.23, 0.0, "2026-10-19"]])
    ann = nr.parse_ann([{"symbol": "UNIONBANK", "sort_date": "2026-12-24 18:02:11", "desc": "Change in Auditors", "attchmntText": "Union Bank of India has informed the Exchange regarding Change in Auditors of the company.", "attchmntFile": "https://nsearchives.nseindia.com/corporate/x.pdf"},
                        {"symbol": "MAXESTATES", "sort_date": "2026-12-23 10:00:00", "desc": "Pendency of Litigation(s)/dispute(s) or the outcome impacting the Company", "attchmntText": "dropping of demand of &#8377;2.59 Crore", "attchmntFile": None},
                        {"symbol": "TCS", "sort_date": "2026-12-23 16:49:52", "desc": "Trading Window", "attchmntText": "x", "attchmntFile": None}])
    expect("announcement codes (trading window dropped)", ann[["symbol", "cat"]].values.tolist(), [["UNIONBANK", "AUD"], ["MAXESTATES", "LIT"]])
    expect("announcement text cleaned", ann["text"].iloc[1], "dropping of demand of Rs 2.59 Crore")
    cr = nr.parse_cr([{"Symbol": "NOTLISTED", "ISIN": "INE506Z01015", "CompanyName": "Dhruv Consultancy Services Limited", "NameOfCRAgency": "CARE Ratings Limited", "CreditRating": "CARE BB+; Stable / CARE A4+",
                       "RatingAction": "Downgrade", "Outlook": "Stable", "DateofCR": "24-02-2026", "CreditRatingEarlier": "CARE BBB-; Stable / CARE A3", "OutlookEarlier": "Stable", "SpecifyOthRatingActn": None, "BroadcastDateTime": "25-FEB-2026 11:13:05"}])
    expect("rating row", cr[["symbol", "isin", "date", "rating", "prev_rating"]].values.tolist(), [["", "INE506Z01015", "2026-02-24", "CARE BB+; Stable / CARE A4+", "CARE BBB-; Stable / CARE A3"]])
    sv = nr.parse_surveillance({"longterm": {"data": [{"symbol": "AAATECH", "survCode": "LTASM - I (13)", "survDesc": "Long Term ASM Stage I", "asmTime": "25-Dec-2026"}]}, "shortterm": {"data": []}},
                               [{"symbol": "AGSTRA", "survCode": "IBC - Receipt & GSM 0 (62)", "survDesc": "IBC", "gsmTime": "24-Dec-2026 08:12:03"}])
    expect("surveillance", {k: [(x["list"], x["code"], x["since"]) for x in v] for k, v in sv.items()},
           {"AAATECH": [("LTASM", "LTASM - I (13)", "2026-12-25")], "AGSTRA": [("GSM", "IBC - Receipt & GSM 0 (62)", "2026-12-24")]})
    import build_research as br
    for s, want in (("CARE BB+; Stable / CARE A4+", ("BB+", 11)), ("Crisil A", ("A", 6)), ("[ICRA]AA (Stable)", ("AA", 3)), ("IND AAA/Stable", ("AAA", 1)), ("CARE A1+", None), ("IVR BBB+t", None), ("CARE D", ("D", 20))):
        expect(f"long-term grade in {s!r}", br.lt_grade(s), want)
    rv = br.rating_view(cr.to_dict("records"))
    expect("downgrade recomputed from the grades", [(m["from"], m["to"], m["dir"]) for m in rv["moves"]], [("BBB-", "BB+", -1)])
    print(f"parsers: {'OK' if not bad else str(bad) + ' failure(s)'}")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default=str(ROOT / "site"))
    ap.add_argument("--page-json", help="dump from the page's console (see the top of this file)")
    args = ap.parse_args()
    site = Path(args.site)
    bad = check_parsers()
    if not (site / "research-data.js").exists():
        print("site/research-data.js not found: run scripts/build_research.py first (parser checks only).")
        return 1 if bad else 0
    D = load_js(site / "research-data.js", "window.RD_DATA=")
    meta, C = D["meta"], D["cols"]
    rows = [dict(zip(C, a)) for a in D["rows"]]
    out, tally = {}, {}
    for r in rows:
        V = value(r, meta)
        tot = total(r, V["vs"], meta["weights"])
        cls = classify(r, V["vs"], tot)
        dec = decide(r, V, tot, cls)
        out[r["sym"]] = (V, tot, cls, dec)
        tally[dec] = tally.get(dec, 0) + 1
    print(f"valuation engine re-run on {len(rows)} stocks (NSE {meta['nse_date']}): " + ", ".join(f"{k} {v}" for k, v in sorted(tally.items())))
    order_bad = sum(1 for V, *_ in out.values() if all(isnum(x) for x in V["val"]) and not (V["val"][0] <= V["val"][1] + 1e-9 <= V["val"][2] + 2e-9))
    print(f"bear <= base <= bull holds for all but {order_bad} stocks")
    if args.page_json:
        page = json.loads(Path(args.page_json).read_text(encoding="utf-8"))
        n_bad = 0
        for sym, vs, tot, cls, dec, val, imp, entry in page:
            V, t2, c2, d2 = out[sym]
            ok = close(vs, V["vs"]) and tot == t2 and cls == c2 and dec == d2 and all(close(a, b) for a, b in zip(val, V["val"])) and close(imp, V["imp"], 1e-5) and close(entry, V["entry"])
            if not ok:
                n_bad += 1
                if n_bad <= 8:
                    print(f"  MISMATCH {sym}: page {vs, tot, cls, dec, val} vs check {V['vs'], t2, c2, d2, V['val']}")
        print(f"page vs independent re-implementation: {len(page) - n_bad} of {len(page)} identical" + ("" if not n_bad else f", {n_bad} DIFFERENT"))
        bad += n_bad
    # ---- section scores recomputed from their components
    hdir, n_sec, n_off = site / "rd-hist", 0, 0
    for p in sorted(hdir.glob("h*.js")):
        s = p.read_text(encoding="utf-8")
        obj = json.loads(s[s.index(",") + 1:s.rindex(")")])["s"]
        for sym, d in obj.items():
            for key, mincov in (("biz", 0.45), ("fin", 0.45), ("gro", 0.45), ("comp", 0.45), ("gov", 0.4)):
                parts = d["sc"][key]["c"]
                tot_w = sum(x["w"] for x in parts)
                have = [x for x in parts if x["s"] is not None]
                cov = sum(x["w"] for x in have)
                want = round(sum(x["s"] * x["w"] for x in have) / cov, 1) if tot_w and cov / tot_w >= mincov else None
                got = d["sc"][key]["s"]
                n_sec += 1
                if key == "gov" and want is not None:                # governance may be capped by a serious finding
                    cap = 2.0 if d["hard"] else 3.0 if len(d["major"]) >= 2 else 5.0 if d["major"] else None
                    want = min(want, cap) if cap is not None else want
                if not close(got, want, 1e-9):
                    n_off += 1
                    if n_off <= 5:
                        print(f"  SECTION {sym} {key}: stored {got}, recomputed {want}")
    print(f"section scores recomputed from components: {n_sec - n_off} of {n_sec} identical")
    bad += n_off
    print("ALL CHECKS PASSED" if not bad else f"{bad} PROBLEM(S)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
