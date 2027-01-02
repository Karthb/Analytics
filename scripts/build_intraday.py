"""
Build site/intraday-data.js for the Intraday Pulse page (site/intraday.html).

    python scripts/build_intraday.py

The page itself reads TradingView's screener feed once a minute in market hours (about 15 minutes delayed) and
records each stock's move since the open in the browser. This file gives it what a live feed does not have:

  * the universe: F&O stocks, Nifty 500 and the members of NSE's sectoral / thematic indices
  * per stock, from the NSE store (split-adjusted like the other pages): the last 10 sessions' high / low / close,
    the last session's open and volume, 20-day average volume (with and without the last session), ATR 14,
    52-week high / low before the last session, the previous and current calendar year's H / L / C (yearly
    Camarilla), 50 / 200-day SMA and a free-float market-cap weight (for sector estimates)
  * the same for the NSE indices TradingView carries (Nifty 50, Bank, IT, ...) from the index store
  * Swing Lab setups that are ready (trigger prices), when site/swinglab-data.js exists

The page computes daily Camarilla levels, previous-day and previous-week high / low itself, for whichever session
it is showing (a live day, or the last completed session on weekends and after the evening build).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_data as bd  # noqa: E402
import build_swinglab as sl  # noqa: E402
import fundamentals as fnd  # noqa: E402
import nse_data as nse  # noqa: E402
import nse_indices as ni  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
IST = ZoneInfo("Asia/Kolkata")
HIST = 10            # sessions of H/L/C sent per stock

# sector / theme lists shown on the page (NSE index constituent files cached by the rotation build)
SECTORS = [
    ("NIFTYBANK", "Bank"), ("NIFTYPSUBANK", "PSU Bank"), ("NIFTYPRIVATEBANK", "Pvt Bank"), ("NIFTYFINANCIALSERVICES", "Fin Services"),
    ("NIFTYFINANCIALSERVICESEXBANK", "Fin ex-Bank"), ("NIFTYIT", "IT"), ("NIFTYAUTO", "Auto"), ("NIFTYPHARMA", "Pharma"),
    ("NIFTYHEALTHCARE", "Healthcare"), ("NIFTYFMCG", "FMCG"), ("NIFTYMETAL", "Metal"), ("NIFTYREALTY", "Realty"),
    ("NIFTYENERGY", "Energy"), ("NIFTYOILGAS", "Oil & Gas"), ("NIFTYMEDIA", "Media"), ("NIFTYCONSUMERDURABLES", "Cons Durables"),
    ("NIFTYINDIADEFENCE", "Defence"), ("NIFTYINFRASTRUCTURE", "Infra"), ("NIFTYPSE", "PSE"), ("NIFTYCPSE", "CPSE"),
    ("NIFTYCOMMODITIES", "Commodities"), ("NIFTYINDIATOURISM", "Tourism"), ("NIFTYINDIACONSUMPTION", "Consumption"),
    ("NIFTYINDIADIGITAL", "Digital"), ("NIFTYTRANSPORTATIONLOGISTICS", "Transport"), ("NIFTYCOREHOUSING", "Housing"),
    ("NIFTYINDIAMANUFACTURING", "Manufacturing"), ("NIFTYMNC", "MNC"), ("NIFTYMOBILITY", "Mobility"),
    ("NIFTY50", "Nifty 50"), ("NIFTYNEXT50", "Next 50"), ("NIFTYMIDCAP100", "Midcap 100"), ("NIFTYSMALLCAP100", "Smallcap 100"),
    ("NIFTY200", "Nifty 200"), ("NIFTYMIDCAP150", "Midcap 150"), ("NIFTYSMALLCAP250", "Smallcap 250"),
]
SIZE_LISTS = {"NIFTY50", "NIFTYNEXT50", "NIFTYMIDCAP100", "NIFTYSMALLCAP100", "NIFTY200", "NIFTYMIDCAP150", "NIFTYSMALLCAP250"}
INDEX_LABEL = {"NIFTY50": "Nifty 50", "NIFTYBANK": "Nifty Bank", "NIFTYIT": "Nifty IT", "NIFTY500": "Nifty 500", "NIFTYENERGY": "Nifty Energy",
               "NIFTYFINANCIALSERVICES": "Fin Services", "NIFTYNEXT50": "Next 50", "NIFTYSMALLCAP100": "Smallcap 100",
               "NIFTYMIDCAP100": "Midcap 100", "NIFTYMIDCAPSELECT": "Midcap Select", "INDIAVIX": "India VIX"}


def log(msg: str) -> None:
    print(f"[intraday] {msg}", flush=True)


def r2(x, nd=2):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return round(f, nd) if math.isfinite(f) else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--site", default=str(ROOT / "site"))
    ap.add_argument("--now", help="pretend current IST time (testing)")
    args = ap.parse_args()
    t0 = time.time()
    now = dt.datetime.fromisoformat(args.now).replace(tzinfo=IST) if args.now else dt.datetime.now(IST)
    data_dir, site = Path(args.data), Path(args.site)
    store, istore = nse.EodStore(data_dir), ni.IndexStore(data_dir)
    meta = store.meta
    ref = bd.load_reference(None, meta, offline=True)
    # Three calendar years back: the year in progress, the year before it (this year's Camarilla levels) and the one
    # before that (last year's levels, "yq"). Counting from today and not from the newest session keeps all three
    # complete on 1 Jan too, before the first session of the new year is in the store.
    start = dt.date(now.year - 3, 1, 1)
    loaded = sl.load_history(store, ref, start)
    if loaded is None:
        log("ERROR: no NSE data in the store")
        return 1
    df, _events, nse_date = loaded
    nse_date = pd.Timestamp(nse_date)
    log(f"history loaded: {df['symbol'].nunique()} symbols to {nse_date.date()} ({time.time() - t0:.0f}s)")

    # ---- universe
    fo = set((meta / "fo_symbols.txt").read_text().split()) if (meta / "fo_symbols.txt").exists() else set()
    sm = json.loads((meta / "sector_members.json").read_text()) if (meta / "sector_members.json").exists() else {"members": {}}
    lists = {k: set(v) for k, v in sm.get("members", {}).items()}
    idx = json.loads((meta / "index_members.json").read_text()) if (meta / "index_members.json").exists() else {"members": {}}
    n500 = set(idx.get("members", {}).get("N500", [])) | lists.get("NIFTY500", set())
    uni = fo | n500
    for code, _ in SECTORS:
        uni |= lists.get(code, set())
    cls_p = meta / "tv_classification.csv"
    cls = pd.read_csv(cls_p, keep_default_na=False, na_values={"float_pct": [""]}) if cls_p.exists() else None
    cls_by = {r.tv: r for r in cls.itertuples(index=False)} if cls is not None else {}
    eq = ref.get("equity")
    names = dict(zip(eq["symbol"], eq["company"])) if eq is not None else {}

    # ---- per stock
    sess = sorted(df["date"].unique())[-HIST:]                 # the last 10 NSE sessions (shared by all stocks)
    sess_i = {pd.Timestamp(x): i for i, x in enumerate(sess)}
    df = df[df["symbol"].isin(uni)]
    last_issue = df.dropna(subset=["issue_size"]).groupby("symbol")["issue_size"].last() if "issue_size" in df.columns else pd.Series(dtype=float)
    stocks, sym_index = [], {}
    for sym, g in df.groupby("symbol", sort=True):
        g = g.sort_values("date")
        g = g[g["volume"].fillna(0) > 0]
        if len(g) < 25 or g["date"].iloc[-1] != nse_date:
            continue                                        # not traded in the last session
        o, h, l, c, v = (g[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume"))
        d = g["date"]
        tr = np.maximum(h - l, np.maximum(abs(h - np.r_[c[0], c[:-1]]), abs(l - np.r_[c[0], c[:-1]])))
        atr = float(pd.Series(tr).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1])
        h52x = float(h[-253:-1].max()) if len(h) > 1 else None
        l52x = float(l[-253:-1].min()) if len(l) > 1 else None
        yr = d.dt.year.to_numpy()
        y0 = nse_date.year

        def yhlc(y):
            m = yr == y
            return [r2(h[m].max()), r2(l[m].min()), r2(c[m][-1])] if m.any() else None

        tk = fnd.tv_key(sym)
        cr = cls_by.get(tk)
        ff = float(cr.float_pct) / 100 if cr is not None and cr.float_pct == cr.float_pct and cr.float_pct else 0.5
        iss = float(last_issue.get(sym, np.nan)) if len(last_issue) else np.nan
        w = iss * c[-1] * ff / 1e7 if np.isfinite(iss) else None   # free-float market cap, Rs crore
        k = len(g)
        hist = [None] * len(sess)
        for i in range(max(0, k - HIST), k):
            j = sess_i.get(pd.Timestamp(d.iloc[i]))
            if j is not None:
                hist[j] = [r2(h[i]), r2(l[i]), r2(c[i])]
        stocks.append({
            "s": sym, "n": (names.get(sym) or (cr.tv_desc if cr is not None else sym))[:38],
            "sec": cr.sector if cr is not None else "", "ind": cr.industry if cr is not None else "",
            "fo": int(sym in fo), "n50": int(sym in lists.get("NIFTY50", set())), "n500": int(sym in n500),
            "hist": hist, "o0": r2(o[-1]), "v0": int(v[-1]),
            "va_i": r2(v[-20:].mean(), 0), "va_x": r2(v[-21:-1].mean(), 0) if k > 21 else r2(v[:-1].mean(), 0),
            "atr": r2(atr), "h52x": r2(h52x), "l52x": r2(l52x), "yp": yhlc(y0 - 1), "yc": yhlc(y0), "yq": yhlc(y0 - 2),
            "sma50": r2(pd.Series(c).rolling(50).mean().iloc[-1]), "sma200": r2(pd.Series(c).rolling(200).mean().iloc[-1]),
            "w": r2(w, 0), "tv": tk,
        })
        sym_index[sym] = len(stocks) - 1
    log(f"{len(stocks)} stocks in the universe ({sum(s['fo'] for s in stocks)} F&O)")

    # ---- sector lists -> indexes into `stocks`
    sectors = []
    for code, label in SECTORS:
        mem = [sym_index[s] for s in sorted(lists.get(code, set())) if s in sym_index]
        if len(mem) >= 5:
            sectors.append({"code": code, "label": label, "size": code in SIZE_LISTS, "m": mem, "tv": ni.TV_INDEX.get(code)})

    # ---- indices TradingView carries (actual values on the page) with their own H/L/C history
    ixs = []
    ix = istore.load((nse_date - pd.Timedelta(days=40)).date())
    for code, tv in ni.TV_INDEX.items():
        g = ix[ix["code"] == ni.index_code(code)] if len(ix) else pd.DataFrame()
        if len(g) == 0:
            g = ix[ix["code"] == code] if len(ix) else pd.DataFrame()
        g = g.drop_duplicates("date").sort_values("date")
        g = g[g["date"] <= nse_date]
        if not len(g):
            continue
        by = {pd.Timestamp(x): [r2(a), r2(b), r2(cc)] for x, a, b, cc in zip(g["date"], g["high"], g["low"], g["close"])}
        ixs.append({"code": code, "tv": tv, "label": INDEX_LABEL.get(code, code), "hist": [by.get(pd.Timestamp(x)) for x in sess],
                    "o0": r2(g["open"].iloc[-1])})

    # ---- Swing Lab setups ready at the last close (trigger prices), if that page was built in this run
    swing, snames = {}, {}
    sp = site / "swinglab-data.js"
    if sp.exists():
        try:
            sd = json.loads(sp.read_text(encoding="utf-8")[len("window.SL_DATA="):].rstrip().rstrip(";"))
            snames = {s["id"]: s["name"] for s in sd["strategies"]}
            for r in sd["radar"]["ready"]:
                if r["sym"] in sym_index and r.get("trigger") and r["sid"] not in ("pp", "kpp"):   # pocket pivots need a volume day, not a price
                    swing.setdefault(r["sym"], []).append([r["sid"], r["trigger"], r["stop"]])
            log(f"Swing Lab triggers: {sum(len(v) for v in swing.values())} on {len(swing)} stocks")
        except Exception as exc:     # the page works without them
            log(f"Swing Lab data not read ({exc})")
    for s in stocks:
        if s["s"] in swing:
            s["sw"] = swing[s["s"]]

    out = {"meta": {"generated": now.strftime("%Y-%m-%d %H:%M IST"), "nse_date": nse_date.strftime("%Y-%m-%d"), "hist": HIST,
                    "dates": [pd.Timestamp(x).strftime("%Y-%m-%d") for x in sess]},
           "stocks": stocks, "sectors": sectors, "indices": ixs, "swing_names": snames}
    site.mkdir(parents=True, exist_ok=True)
    txt = "window.IP_DATA=" + json.dumps(sl.clean(out), separators=(",", ":"), ensure_ascii=False, allow_nan=False) + ";\n"
    (site / "intraday-data.js").write_text(txt, encoding="utf-8")
    log(f"wrote intraday-data.js ({len(txt) / 1e3:.0f} KB, {len(sectors)} sector lists, {len(ixs)} indices) in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
