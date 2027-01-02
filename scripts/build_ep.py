"""
Build the data files for the Episodic Pivot page (site/ep.html).

    python scripts/build_ep.py

An episodic pivot (EP) is a stock that gaps up on heavy volume because something changed (most often quarterly results),
preferably after a quiet stretch, and then re-prices over the following days and weeks. The setup comes from Pradeep Bonde
(Stockbee) and Kristjan Kullamagi (Qullamaggie); the NSE adaptation follows TradeTM's EP playbook and masterclass: a 3% gap
as the objective cut-off, results timing from NSE's board-meeting calendar, circuit limits, a market-cap floor, and the
follow-through ("delayed") entries that Indian traders mostly have to use.

Reads the NSE store (same split / bonus adjusted loader as the Momentum page), the catalyst store in data/ep (board-meeting
calendar, results broadcast times, price bands: see nse_ep.py), the Research Desk's announcement store (order wins, M&A,
approvals ...) and TradingView's screener feed (quarterly sales / profit history, analyst count). Writes next to the page:

  site/ep-data.js   every liquid main-board stock with what matters for tomorrow's gap (context, run-up, base, price band,
                    averages for live relative volume, last / next results, latest growth), the EP events of the last
                    sessions with their catalysts and scores, the follow-through radar and the results watch list
  site/ep-hist.js   the EP database: every EP day in the store (about four years) with its context at the time, catalyst,
                    score and what happened next (forward returns, run-up / drawdown, stop at the EP-day low, three exit
                    rules), the universe's average forward return per day, and quarterly numbers per stock. Loaded on demand.

Charts reuse the Momentum page's files (site/mo-hist). Educational research, not investment advice.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_data as bd  # noqa: E402
import build_momentum as mo  # noqa: E402  (same loader, sector and index helpers as the Momentum page)
import build_swinglab as sl  # noqa: E402
import fundamentals as fnd  # noqa: E402
import nse_data as nse  # noqa: E402
import nse_ep as eps  # noqa: E402
import nse_indices as ni  # noqa: E402
import nse_research as nr  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
IST = ZoneInfo("Asia/Kolkata")
VERSION = "1.0"

# ---- universe (checked on the day, with what was known the evening before)
MIN_PRICE = 20.0          # previous close
MIN_LIQ = 1.0             # Rs cr/day, 20-session average traded value
MIN_MCAP = 300.0          # Rs cr (TradeTM's floor; the page defaults to Rs 1,000 cr)
MIN_BARS = 20
# ---- what counts as an EP day
GAP_MIN = 3.0             # % gap up at the open vs the previous close (TradeTM's objective cut-off)
GAP_RVOL = 1.5            # x the 50-session average volume (a locked upper circuit is kept whatever the volume)
MOVE_CHG = 5.0            # no-gap "move" days: close up at least this much ...
MOVE_RVOL = 5.0           # ... on at least this multiple of average volume ...
MOVE_CLV = 0.6            # ... closing in the upper part of the day's range
BANDS = (2, 5, 10, 20)
RECENT = 60               # sessions of events sent in ep-data.js (the rest is in ep-hist.js)
RADAR = 30                # sessions an EP stays on the follow-through radar (Bonde watches a delayed EP for about a month)
KEEP_MOVES = 60           # no-gap moves without a results link are kept only for this many sessions
FWD = (5, 10, 20, 40, 60)
INDEX_BITS = mo.INDEX_BITS


def log(msg: str) -> None:
    print(f"[ep] {msg}", flush=True)


def r1(x):
    return mo.r2(x, 1)


def r2(x):
    return mo.r2(x, 2)


def i10(x):
    return mo.i10(x)


def iround(x):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return int(math.floor(f + 0.5)) if math.isfinite(f) else None      # half up, like Math.round on the page


def shift_rows(a, k):
    out = np.full(a.shape, np.nan, dtype=float)
    if k > 0:
        out[k:] = a[:-k]
    elif k < 0:
        out[:k] = a[-k:]
    else:
        out[:] = a
    return out


def rollp(a, n, fn, minp):
    """Rolling statistic over the n rows before each row (the row itself excluded)."""
    return getattr(pd.DataFrame(a).shift(1).rolling(n, min_periods=minp), fn)().to_numpy()


def results_season(d: pd.Timestamp) -> bool:
    """Rough results windows, used only where the board-meeting calendar has no data for that date."""
    md = d.month * 100 + d.day
    return (115 <= md <= 215) or (415 <= md <= 531) or (715 <= md <= 815) or (1015 <= md <= 1115)


# --------------------------------------------------------------------------- TradingView fundamentals
TV_FIELDS = ["name", "market_cap_basic", "recommendation_total", "price_target_average", "earnings_release_date", "earnings_release_next_date",
             "fiscal_period_end_fq", "total_revenue_fq_h", "net_income_fq_h", "earnings_per_share_diluted_fq_h", "ebitda_fq_h"]


def fetch_tv(session) -> dict | None:
    payload = {"filter": [{"left": "exchange", "operation": "equal", "right": "NSE"}, {"left": "type", "operation": "equal", "right": "stock"}],
               "options": {"lang": "en"}, "markets": ["india"], "symbols": {"query": {"types": []}, "tickers": []},
               "columns": TV_FIELDS, "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"}, "range": [0, 10000]}
    try:
        data = sl.tv_post(session, fnd.TV_SCAN_URL, payload)
    except Exception as exc:
        log(f"TradingView fundamentals unavailable ({exc}); growth figures left blank this run")
        return None
    out = {}
    for it in data:
        d = it.get("d") or []
        out[str(it.get("s", "")).split(":", 1)[-1]] = {k: (d[i] if i < len(d) else None) for i, k in enumerate(TV_FIELDS)}
    log(f"TradingView fundamentals: {len(out)} NSE stocks")
    return out or None


def _num(x):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _arr(v, n=16):
    out = [_num(x) for x in (v if isinstance(v, list) else [])][:n]
    return out + [None] * (n - len(out))


def yoy(a, k):
    """Growth of quarter k (0 = latest) over the same quarter a year earlier, %. None when the base is not positive."""
    x, y = a[k] if k < len(a) else None, a[k + 4] if k + 4 < len(a) else None
    if x is None or y is None or y <= 0:
        return None
    return (x / y - 1) * 100


def qoq(a, k):
    """Growth of quarter k (0 = latest) over the quarter before it, %. None when the base is not positive."""
    x, y = a[k] if k < len(a) else None, a[k + 1] if k + 1 < len(a) else None
    if x is None or y is None or y <= 0:
        return None
    return (x / y - 1) * 100


def month_end(y: int, m: int) -> dt.date:
    return dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)


def quarter_back(qe: dt.date, k: int) -> dt.date:
    """The quarter end k quarters before qe (quarter ends are month ends)."""
    m = qe.year * 12 + (qe.month - 1) - 3 * k
    y, mm = divmod(m, 12)
    nxt = dt.date(y + (mm == 11), (mm + 1) % 12 + 1, 1)
    return nxt - dt.timedelta(days=1)


def growth_at(q: dict, k: int) -> dict | None:
    """Growth picture of the quarter k steps back in a TradingView row (arrays are newest first)."""
    if not q or k < 0 or k > 7:
        return None
    rev, pat, eps_, ebd = q["rev"], q["pat"], q["eps"], q["ebd"]
    if rev[k] is None and eps_[k] is None:
        return None
    sg, eg, og, pg = yoy(rev, k), yoy(eps_, k), yoy(ebd, k), yoy(pat, k)
    sg1, eg1 = yoy(rev, k + 1), yoy(eps_, k + 1)
    base = pat[k + 4] if k + 4 < len(pat) else None
    turn = bool(pat[k] is not None and base is not None and base <= 0 < pat[k])            # loss a year ago, profit now
    narrow = bool(pat[k] is not None and base is not None and pat[k] < 0 and base < 0 and pat[k] > base * 0.5)   # loss halved
    acc = bool((sg is not None and sg1 is not None and sg >= sg1 + 5) or (eg is not None and eg1 is not None and eg >= eg1 + 10))
    hist_r = [x for x in rev[k + 1:] if x is not None]
    hist_e = [x for x in eps_[k + 1:] if x is not None]
    ath_s = bool(rev[k] is not None and len(hist_r) >= 4 and rev[k] > max(hist_r))
    ath_e = bool(eps_[k] is not None and eps_[k] > 0 and len(hist_e) >= 4 and eps_[k] > max(hist_e))
    # quarter on quarter: TradeTM's starting screen asks for 30% in sales and EPS both year on year and quarter on quarter
    sq, eq_ = qoq(rev, k), qoq(eps_, k)
    return {"sg": sg, "eg": eg if eg is not None else pg, "og": og, "pg": pg, "sg1": sg1, "eg1": eg1,
            "sq": sq, "eq": eq_ if eq_ is not None else qoq(pat, k),
            "turn": turn, "narrow": narrow, "acc": acc, "ath_s": ath_s, "ath_e": ath_e}


def growth_score(g: dict | None) -> float:
    """0-18: how strong the reported quarter was (TradeTM's "very good sequence": sales ~25%, operating profit 30-35%, EPS 40-50%)."""
    if not g:
        return 6.0
    s = 0.0
    sg, eg, og = g.get("sg"), g.get("eg"), g.get("og")
    if sg is not None:
        s += 6 if sg >= 25 else 4 if sg >= 15 else 2 if sg >= 8 else 0
    if g.get("turn"):
        s += 5
    elif eg is not None:
        s += 6 if eg >= 40 else 4 if eg >= 25 else 2 if eg >= 10 else 0
    elif g.get("narrow"):
        s += 2
    if og is not None:
        s += 3 if og >= 30 else 2 if og >= 15 else 0
    if g.get("acc"):
        s += 2
    s += (1 if g.get("ath_s") else 0) + (1 if g.get("ath_e") else 0)
    return min(18.0, s)


def gflags(g: dict | None) -> int:
    if not g:
        return 0
    return (1 if g["acc"] else 0) | (2 if g["ath_s"] else 0) | (4 if g["ath_e"] else 0) | (8 if g["turn"] else 0) | (16 if g["narrow"] else 0)


# --------------------------------------------------------------------------- scores
def score_price(gap, chg, clv, adr, lock, half_held, kind):
    """0-25: size of the surprise and how the day closed."""
    size = gap if kind == 0 else chg
    s = min(10.0, max(0.0, (size - 3.0) / 7.0 * 10.0))
    if adr and adr > 0 and size / adr >= 2:
        s += 3
    if lock:
        s += 10
    else:
        s += 10 if clv >= 0.85 else 8 if clv >= 0.7 else 5 if clv >= 0.5 else 2 if clv >= 0.35 else 0
    if half_held:
        s += 2
    return min(25.0, s)


def score_volume(rv, lock):
    """0-10. Very large multiples score a little lower: on NSE they marked blow-offs more often than beginnings."""
    if lock:
        return 5.0
    if rv is None or not math.isfinite(rv):
        return 0.0
    return 7.0 if rv > 12 else 10.0 if rv >= 5 else 7.0 if rv >= 3 else 4.0 if rv >= 2 else 2.0 if rv >= 1.5 else 0.0


def score_context(dh, a200, r5, r21, bl):
    """0-25: where the stock was before the day. Near its highs, above the 200-day average, not already run up, out of a base."""
    s = 0.0
    if dh is not None and math.isfinite(dh):
        s += 8 if dh >= -25 else 4 if dh >= -35 else 0
    if a200 is None or not math.isfinite(a200):
        s += 3
    elif a200 > 0:
        s += 5
    if r5 is not None and math.isfinite(r5):
        s += 6 if r5 <= 5 else 4 if r5 <= 10 else 1 if r5 <= 20 else 0
    else:
        s += 3
    if r21 is None or not math.isfinite(r21) or r21 <= 20:
        s += 2
    if bl is not None and math.isfinite(bl):
        s += 4 if bl >= 50 else 2 if bl >= 25 else 0
    return min(25.0, s)


def score_trade(mc, liq, band):
    """0-10: can it be traded. Mid-sized, liquid, not in a 2% / 5% price band."""
    s = 0.0
    if mc is not None and math.isfinite(mc):
        s += 5 if 1000 <= mc < 30000 else 2
    if liq is not None and math.isfinite(liq) and liq >= 3:
        s += 2
    s += {2: 0, 5: 0, 10: 2}.get(band, 3)
    return min(10.0, s)


def score_catalyst(res, cats, theme, g, known, season):
    """0-30: what happened. Results score by how good they were; other filings less; nothing found scores nothing."""
    if res in (2, 3) or (res == 1):
        return 12.0 + growth_score(g)
    s = 0.0
    if cats:
        if any(c in cats for c in ("ORD", "MNA", "LIC", "CAP", "AGR")):
            s = 10.0
        elif any(c in cats for c in ("BUY", "BON")):
            s = 6.0
        else:
            s = 4.0
    if theme:
        s += 6.0
    if not known and not cats:
        s = max(s, 6.0 if season else 2.0)          # no calendar for that date: results season is the only clue
    return min(14.0, s)


def context_code(dh, a200, r5, r21, r63, bl, s150up, age_y):
    """0 base near highs, 1 mild uptrend, 2 extended, 3 recovering, 4 downtrend, 5 new listing, 6 other."""
    f = lambda x: x is not None and math.isfinite(x)  # noqa: E731
    if f(age_y) and age_y < 1.0:
        return 5
    if (f(r5) and r5 > 10) or (f(r21) and r21 > 25):
        return 2
    near = f(dh) and dh >= -25
    above = f(a200) and a200 > 0
    if near and above:
        return 0 if (f(bl) and bl >= 25) else 1
    if not above and f(a200):
        if f(s150up) and s150up < 0 and f(dh) and dh < -25:
            return 4
        return 3
    return 6


# --------------------------------------------------------------------------- trade paths after an EP day
def simulate(t0, j, O, H, L, C, E10, E21, T):
    """Entry at the EP day's close, stop at the EP day's low (exit at the stop, or at the open if it gaps below).
    Returns first-failure day, and (return %, sessions held) for three exits:
      x10  first close below the 10-day EMA after at least 3 sessions (max 60)
      x21  TradeTM's trail: after a close below the 21-day EMA, exit when that bar's low is broken (max 120)
      t20  20 sessions
    A trade still open at the end of the data is marked to the last close."""
    e, stop = C[t0, j], L[t0, j]
    kf = 0
    out = {}
    done = {"x10": None, "x21": None, "t20": None}
    sig_low = None
    last_c, last_k = e, 0
    for k in range(1, 121):
        u = t0 + k
        if u >= T:
            break
        c = C[u, j]
        if not np.isfinite(c):
            continue
        o, lo = O[u, j], L[u, j]
        last_c, last_k = c, k
        if kf == 0 and c < stop and k <= 60:
            kf = k
        hit = lo < stop
        px_stop = min(o, stop) if hit else None
        for key, lim in (("x10", 60), ("x21", 120), ("t20", 20)):
            if done[key] is not None:
                continue
            if hit:
                done[key] = (px_stop, k)
                continue
            if key == "x21" and sig_low is not None and lo < sig_low:
                done[key] = (min(o, sig_low), k)
                continue
            if key == "x10" and k >= 3 and c < E10[u, j]:
                done[key] = (c, k)
            elif k >= lim:
                done[key] = (c, k)
        if sig_low is None and c < E21[u, j] and k >= 2:
            sig_low = lo
        if all(v is not None for v in done.values()) and (kf or k >= 60):
            break
    for key in done:
        px, k = done[key] if done[key] is not None else (last_c, last_k)
        out[key] = ((px / e - 1) * 100 if k else None, k)
    return kf, out


def radar_state(t0, j, last, O, H, L, C, V, E10, E21, ADR, clv0):
    """Where an EP of the last month stands at the last close, with a buy-above price and a stop when there is a setup."""
    h0, l0, c0 = H[t0, j], L[t0, j], C[t0, j]
    k = last - t0
    c = C[last, j]
    if not np.isfinite(c):
        return None
    adr = ADR[last, j] if np.isfinite(ADR[last, j]) else 4.0
    seg_h, seg_c = H[t0:last + 1, j], C[t0 + 1:last + 1, j]
    hh = float(np.nanmax(seg_h))
    pull = (c / hh - 1) * 100
    e10, e21 = E10[last, j], E21[last, j]
    ext = (c / e10 - 1) * 100 if np.isfinite(e10) else None
    state, trig, stop = "watch", None, None
    tight = None
    if k == 0:
        state, trig, stop = "new", h0, l0
    else:
        failed = bool(np.nanmin(seg_c) < l0) if len(seg_c) else False
        nb = min(k, 3)
        hi3, lo3 = float(np.nanmax(H[last - nb + 1:last + 1, j])), float(np.nanmin(L[last - nb + 1:last + 1, j]))
        tight = (hi3 / lo3 - 1) * 100
        lo_last = L[last, j]
        near10 = np.isfinite(e10) and lo_last <= e10 * 1.015 and c >= e10 * 0.985
        near21 = np.isfinite(e21) and lo_last <= e21 * 1.015 and c >= e21 * 0.985
        if failed and c < l0:
            state = "failed"
        elif failed:
            state, trig = "reset", H[last, j]
            stop = float(np.nanmin(L[max(t0 + 1, last - 4):last + 1, j]))
        elif ext is not None and ext > max(8.0, 2 * adr) and not near10:
            state = "extended"
        elif k >= 2 and (near10 or near21):
            state, trig, stop = ("pb10" if near10 else "pb21"), H[last, j], min(lo_last, L[last - 1, j])
        elif k >= 2 and tight <= max(6.0, 1.5 * adr) and pull >= -8 and (not np.isfinite(e10) or c >= e10):
            state, trig, stop = "flag", hi3, lo3
        elif k == 1 and clv0 >= 0.5 and c >= (h0 + l0) / 2:
            state, trig, stop = "day2", max(h0, H[last, j]), L[last, j]
    vd = None
    if k >= 1 and np.isfinite(V[t0, j]) and V[t0, j] > 0:
        vd = float(np.nanmean(V[max(t0 + 1, last - 2):last + 1, j]) / V[t0, j])
    risk = (trig / stop - 1) * 100 if trig and stop and stop > 0 else None
    return {"st": state, "k": k, "trig": r2(trig), "stop": r2(stop), "risk": r1(risk), "pull": r1(pull), "ext": r1(ext), "tight": r1(tight),
            "vd": r2(vd), "hh": r2(hh), "since": r1((c / c0 - 1) * 100)}


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--site", default=str(ROOT / "site"))
    ap.add_argument("--now", help="pretend current IST time, e.g. 2027-01-02T08:00 (testing)")
    ap.add_argument("--no-download", action="store_true", help="do not call NSE or TradingView (use what is stored)")
    ap.add_argument("--no-fundamentals", action="store_true", help="skip TradingView (growth figures stay blank)")
    ap.add_argument("--tv-file", help="testing: read TradingView rows from this JSON file instead of the feed")
    ap.add_argument("--until", help="testing: ignore NSE sessions after this date (YYYY-MM-DD)")
    args = ap.parse_args()

    t0 = time.time()
    now = dt.datetime.fromisoformat(args.now).replace(tzinfo=IST) if args.now else dt.datetime.now(IST)
    data_dir, site = Path(args.data), Path(args.site)
    store, istore = nse.EodStore(data_dir), ni.IndexStore(data_dir)
    start = nse.store_start(now.date())
    session = nse.make_session()
    ref = bd.load_reference(session, store.meta, offline=True)
    loaded = mo.load_store(store, ref, start, args.until)
    if loaded is None:
        log("ERROR: no NSE stock data in the store")
        return 1
    df, _ca, nse_date = loaded
    cls_p = store.meta / "tv_classification.csv"
    tv_cls = pd.read_csv(cls_p, keep_default_na=False, na_values={"float_pct": [""]}) if cls_p.exists() else None
    nse_sec, tv_by, ind_map, sec_map = mo.sector_maps(ref, store.meta, tv_cls)
    lists = mo.index_bits(ref, store.meta)
    names = ref.get("names") or {}
    eq = ref.get("equity")
    eq_names = dict(zip(eq["symbol"], eq["company"])) if eq is not None else {}
    listed = {}
    if eq is not None and "listed" in eq.columns:
        for s_, d_ in zip(eq["symbol"], eq["listed"]):
            iso = eps._date(d_)
            if iso:
                listed[s_] = iso
    float_pct = {r.tv: r.float_pct for r in tv_cls.itertuples(index=False)} if tv_cls is not None else {}
    log(f"loaded {len(df):,} rows, {df['symbol'].nunique():,} symbols to {pd.Timestamp(nse_date).date()} ({time.time() - t0:.0f}s)")

    # ---- catalyst store (best effort) and TradingView
    est = eps.EpStore(data_dir)
    store_status = {}
    if not args.no_download:
        try:
            store_status = eps.update_all(est, session, now, start.year)
            log(f"catalyst store: calendar {store_status.get('cal')}, results {store_status.get('res')}, bands {store_status.get('bands')}")
        except Exception as exc:       # the store must never stop the build
            log(f"catalyst store not refreshed ({exc})")
    tvr = None
    if args.tv_file:
        tvr = json.loads(Path(args.tv_file).read_text(encoding="utf-8"))
        log(f"TradingView rows from {args.tv_file}: {len(tvr)}")
    elif not (args.no_download or args.no_fundamentals):
        tvr = fetch_tv(session)

    # ---- the same session list as the Momentum page (its chart files are indexed by it), stocks only for the panels
    last_isin = df.groupby("symbol")["isin"].agg(lambda s: next((x for x in s[::-1] if x), ""))
    kind = {}
    for sym, isin in last_isin.items():
        if re.search(r"-RE\d*$", sym):
            continue
        tvt = (tv_by.get(fnd.tv_key(sym)) or (None, None, None, None))[3]
        kind[sym] = "E" if str(isin).startswith("INF") or tvt == "fund" else "S"
    df = df[df["symbol"].isin(set(kind)) & df["series"].isin({"EQ", "BE", "BZ"})]
    dates = pd.DatetimeIndex(sorted(df["date"].unique()))
    df = df[df["symbol"].map(kind) == "S"]
    syms = sorted(df["symbol"].unique())
    T0, N = len(dates), len(syms)
    # one empty row after the last session: its "before the day" features are the context for the next session
    nxt = dates[-1] + pd.offsets.BDay(1)
    dates_x = dates.append(pd.DatetimeIndex([nxt]))
    T = T0 + 1

    def wide(col, dtype=float):
        return df.pivot(index="date", columns="symbol", values=col).reindex(index=dates_x, columns=syms).to_numpy(dtype=dtype)

    O, H, L, C, V, VAL, MCR, DP = (wide(k) for k in ("open", "high", "low", "close", "volume", "value", "mcr", "deliv_pct"))
    SER = wide("series", object)
    df = None
    traded = np.isfinite(C) & (np.nan_to_num(V) > 0) & np.isfinite(O) & np.isfinite(H) & np.isfinite(L) & (np.nan_to_num(C) > 0)
    O, H, L, C, V, VAL = (np.where(traded, x, np.nan) for x in (O, H, L, C, V, VAL))
    Cf = pd.DataFrame(C).ffill().to_numpy()
    PC = shift_rows(Cf, 1)
    nbars = np.cumsum(traded, axis=0)
    idx = np.where(traded, np.arange(T)[:, None], np.nan)
    prev_tr = shift_rows(pd.DataFrame(idx).ffill().to_numpy(), 1)
    fresh = (np.arange(T)[:, None] - np.nan_to_num(prev_tr, nan=-99)) <= 3
    SERf = pd.DataFrame(np.where(traded, SER, None)).ffill().to_numpy(dtype=object)
    main_b = np.isin(SERf, ["EQ", "BE"])
    with np.errstate(divide="ignore", invalid="ignore"):
        GAP, CHG = (O / PC - 1) * 100, (C / PC - 1) * 100
        rng = H - L
        CLV = np.where(rng > 0, (C - L) / rng, 0.5)
        V50 = rollp(V, 50, "mean", 20)
        RV = V / V50
        LIQ = rollp(VAL, 20, "mean", 10) / 1e7
        shares = np.where(np.isfinite(MCR) & (MCR > 0) & np.isfinite(Cf) & (Cf > 0), MCR / Cf, np.nan)
        shares = pd.DataFrame(shares).ffill().bfill().to_numpy()
        MC = shares * PC
        ADR = rollp((H / L - 1) * 100, 20, "mean", 10)
        E10 = pd.DataFrame(Cf).ewm(span=10, adjust=False).mean().to_numpy()
        E21 = pd.DataFrame(Cf).ewm(span=21, adjust=False).mean().to_numpy()
        S50 = pd.DataFrame(Cf).rolling(50).mean().to_numpy()
        S150 = pd.DataFrame(Cf).rolling(150).mean().to_numpy()
        S200 = pd.DataFrame(Cf).rolling(200).mean().to_numpy()
        S50p, S150p, S200p = shift_rows(S50, 1), shift_rows(S150, 1), shift_rows(S200, 1)
        S150up = (S150p / shift_rows(S150p, 20) - 1) * 100
        H252 = rollp(H, 252, "max", 60)
        VMAX = rollp(V, 250, "max", 60)
        RP = {k: (PC / shift_rows(Cf, k + 1) - 1) * 100 for k in (5, 21, 63, 126)}
        DH = (PC / H252 - 1) * 100
        A200 = (PC / S200p - 1) * 100
        BL = np.zeros((T, N))
        okb = np.ones((T, N), bool)
        for k in range(2, 252):                      # sessions back with the close within 15% of the previous close
            okb &= np.abs(shift_rows(Cf, k) / PC - 1) <= 0.15
            BL += okb
            if not okb.any():
                break
        UPH = (H / PC - 1) * 100
        atlim = np.zeros((T, N), bool)
        for b in BANDS:
            atlim |= np.abs(UPH - b) <= 0.12
        UCC = atlim & (C >= H - 1e-9)                                   # closed at the upper circuit
        LOCK = atlim & ((H - L) / H < 0.004) & (O >= H * 0.996)         # opened there and never came off
        HALF = L >= PC * (1 + np.maximum(GAP, 0) / 200)                 # never gave back half of the gap
        SR = pd.DataFrame(V).rank(axis=1, pct=True, ascending=False).to_numpy()   # volume rank among all NSE stocks that day
    UNI = traded & fresh & main_b & (PC >= MIN_PRICE) & (LIQ >= MIN_LIQ) & (MC >= MIN_MCAP) & (nbars > MIN_BARS)
    UNI[T - 1] = False
    log(f"panels: {N} stocks x {T0} sessions {dates[0].date()} .. {dates[-1].date()}, {int(UNI[T0 - 1].sum())} in the universe ({time.time() - t0:.0f}s)")

    # ---- market state per session: Nifty 500 vs its 50 / 200-day averages, breadth of the universe
    reg = np.full(T, -1, dtype=int)
    try:
        ix = istore.load(start)
        g5 = ix[ix["code"].isin([ni.index_code("NIFTY500"), "NIFTY500"])].drop_duplicates("date").sort_values("date") if len(ix) else pd.DataFrame()
        if len(g5):
            s5 = g5.set_index("date")["close"].reindex(dates).ffill()
            m50, m200 = s5.rolling(50).mean(), s5.rolling(200).mean()

            def state(px, a50, a200):
                if not (np.isfinite(px) and np.isfinite(a50)):
                    return -1
                up50 = int(px > a50)
                return up50 + (int(px > a200) if np.isfinite(a200) else up50)

            sv_, a5, a2 = s5.to_numpy(), m50.to_numpy(), m200.to_numpy()
            for t in range(1, T0):                   # known before the day: yesterday's close against yesterday's averages
                reg[t] = state(sv_[t - 1], a5[t - 1], a2[t - 1])
            reg[T - 1] = state(sv_[-1], a5[-1], a2[-1])
    except Exception as exc:
        log(f"Nifty 500 history not read ({exc}); market state left blank")
    with np.errstate(invalid="ignore"):
        BRD = np.array([np.nanmean(np.where(UNI[t], PC[t] > S50p[t], np.nan)) * 100 if UNI[t].any() else np.nan for t in range(T)])
    live_uni = traded[T0 - 1] & main_b[T0 - 1] & (C[T0 - 1] >= MIN_PRICE) & (nbars[T0 - 1] > MIN_BARS)
    with np.errstate(invalid="ignore"):
        liq_now = np.nanmean(VAL[max(0, T0 - 20):T0], axis=0) / 1e7
        mc_now = shares[T0 - 1] * C[T0 - 1]
    live_uni &= (np.nan_to_num(liq_now) >= MIN_LIQ) & (np.nan_to_num(mc_now) >= MIN_MCAP)
    BRD[T - 1] = np.nanmean(np.where(live_uni, C[T0 - 1] > S50[T0 - 1], np.nan)) * 100 if live_uni.any() else np.nan

    # ---- price bands: NSE's list when stored, otherwise inferred from the biggest daily moves of the last 120 sessions
    fo = set(ref.get("fo") or set())
    bands_file = est.load_bands()
    band = np.zeros(N, dtype=int)                 # 0 = no band (or not known)
    band_src = "NSE price-band list" if len(bands_file) >= 500 else "inferred from price history"
    with np.errstate(invalid="ignore"):
        mx = np.nanmax(np.maximum(np.abs(UPH[max(0, T0 - 120):T0]), np.abs((L[max(0, T0 - 120):T0] / PC[max(0, T0 - 120):T0] - 1) * 100)), axis=0)
    for j, s in enumerate(syms):
        if s in fo:
            continue
        b = bands_file.get(s)
        if b is not None:
            band[j] = int(b) if str(b).isdigit() else 0
        elif len(bands_file) < 500 and np.isfinite(mx[j]):
            # a stock whose biggest move of 120 sessions stopped exactly at 2, 5 or 10% was capped there; otherwise assume 20%
            band[j] = next((b_ for b_ in (2, 5, 10) if abs(mx[j] - b_) <= 0.15), 20 if mx[j] <= 20.15 else 0)

    # ---- catalysts: results (broadcast time or board-meeting date), other board-meeting purposes, announcements
    date_s = [d.strftime("%Y-%m-%d") for d in dates_x]
    sym_i = {s: j for j, s in enumerate(syms)}
    cal = est.load_calendar()
    resf = est.load_results()
    cal_lo = cal["date"].min() if len(cal) else None
    cal_years = set(est.state.get("cal_years") or [])
    cal_by = {}                                   # (j) -> sorted [(date, purpose)]
    for s_, d_, p_ in zip(cal["symbol"], cal["date"], cal["purpose"]) if len(cal) else []:
        j = sym_i.get(s_)
        if j is not None:
            cal_by.setdefault(j, []).append((d_, p_))
    res_by = {}
    for s_, ts_, qe_ in zip(resf["symbol"], resf["ts"], resf["qe"]) if len(resf) else []:
        j = sym_i.get(s_)
        if j is not None:
            res_by.setdefault(j, []).append((ts_, qe_))
    res_lo = resf["ts"].min()[:10] if len(resf) else None
    rstore = nr.ResearchStore(data_dir)
    ann = rstore.load_ann()
    ann_lo = ann["ts"].min()[:10] if len(ann) else None
    ann_by = {}
    for s_, ts_, c_, tx_, f_ in zip(ann["symbol"], ann["ts"], ann["cat"], ann["text"], ann["file"]) if len(ann) else []:
        j = sym_i.get(s_)
        if j is not None:
            ann_by.setdefault(j, []).append((ts_, c_, tx_, f_))
    for v in list(cal_by.values()) + list(res_by.values()) + list(ann_by.values()):
        v.sort()
    log(f"catalysts: calendar {len(cal):,} rows from {cal_lo}, results times {len(resf):,} from {res_lo}, announcements {len(ann):,} from {ann_lo}")

    def window(t):
        """(previous session's close, this session's open, this session's close) as 'YYYY-MM-DD HH:MM' strings."""
        prev = date_s[t - 1] if t > 0 else "1900-01-01"
        return f"{prev} 15:30", f"{date_s[t]} 09:15", f"{date_s[t]} 15:30"

    CAT_ORDER = ["ORD", "MNA", "LIC", "CAP", "AGR", "BUY", "BON", "QIP", "RAT", "RUM", "PR", "PRS", "CON"]

    def tag(t, j, kind_):
        """-> (results flag for this event, results flag of the day, time or date of the results, other filing codes,
        whether the stores cover that day). Results flag: 0 none, 1 during that session (or "same day" when only the
        date is known), 2 between the previous close and this open (the classic post-market result)."""
        lo, op, hi = window(t)
        d_today, d_prev = date_s[t], date_s[t - 1] if t > 0 else ""
        d_prev2 = date_s[t - 2] if t > 1 else ""
        res, when, timed = 0, None, False
        for ts_, _qe in res_by.get(j, ()):
            if ts_[:10] < d_prev2:
                continue
            if ts_ > hi:
                break
            timed = True                            # the broadcast time is known: no need to guess from the date
            if lo < ts_ <= op:
                res, when = 2, ts_
            elif op < ts_ <= hi and res == 0:
                res, when = 1, ts_
        other = []
        for d_, p_ in cal_by.get(j, ()):
            if d_ > d_today:
                break
            if d_ < d_prev:
                continue
            if "R" in p_ and not timed:
                if d_ < d_today:                    # meeting on the previous session, or on a day off in between
                    res, when = 2, d_
                elif res == 0:
                    res, when = 1, d_
            other += [c for c in p_ if c in "BNSF"]
        cats = []
        for ts_, c_, _tx, _f in ann_by.get(j, ()):
            if ts_ > hi:
                break
            if ts_ > lo and c_ in CAT_ORDER and c_ not in cats:
                cats.append(c_)
        for c in other:
            code = {"B": "BUY", "N": "BON", "S": "SPL", "F": "QIP"}[c]
            if code not in cats:
                cats.append(code)
        cats.sort(key=lambda c: CAT_ORDER.index(c) if c in CAT_ORDER else 99)
        known = bool((res_lo and d_today >= res_lo) or (cal_lo and d_today >= cal_lo and int(d_today[:4]) in cal_years))
        # Results during the session cannot explain a gap at the open. And when only the date is known, a no-gap move on
        # the results day may have come before the results (most are declared after the close): no credit for it.
        res_event = 0 if (res == 1 and (kind_ == 0 or len(str(when)) <= 10)) else res
        return res_event, res, when, cats, known

    # ---- TradingView quarterly rows
    tvq = {}
    for j, s in enumerate(syms):
        row = (tvr or {}).get(fnd.tv_key(s)) or (tvr or {}).get(fnd.tv_key(s).replace("&", "_"))
        if not row:
            continue
        qe_ts = _num(row.get("fiscal_period_end_fq"))
        if not qe_ts:
            continue
        qd = (dt.datetime.fromtimestamp(qe_ts, dt.timezone.utc) + dt.timedelta(hours=12)).date()
        qe0 = month_end(qd.year, qd.month) if qd.day >= 15 else month_end(qd.year, qd.month) - dt.timedelta(days=qd.day + 15)
        qe0 = month_end(qe0.year, qe0.month)
        tvq[j] = {"qe": qe0, "rev": _arr(row.get("total_revenue_fq_h")), "pat": _arr(row.get("net_income_fq_h")),
                  "eps": _arr(row.get("earnings_per_share_diluted_fq_h")), "ebd": _arr(row.get("ebitda_fq_h")),
                  "an": iround(row.get("recommendation_total")), "er": _num(row.get("earnings_release_date")), "nx": _num(row.get("earnings_release_next_date"))}

    def quarter_index(j, day: dt.date, reported: bool):
        """Index (0 = latest in TradingView) of the quarter whose results an event on `day` reacted to (reported=True),
        or of the latest quarter that had normally been reported by then. None when the feed does not have it."""
        q = tvq.get(j)
        if not q:
            return None
        ref_day = day - dt.timedelta(days=7 if reported else 50)
        if ref_day >= quarter_back(q["qe"], -1):
            return None                            # a newer quarter than the feed has
        for k in range(8):
            if quarter_back(q["qe"], k) <= ref_day:
                return k
        return None

    # ---- theme days: several stocks of one industry moving together on volume
    ind_of = [(tv_by.get(fnd.tv_key(s)) or ("", "", "", ""))[1] for s in syms]
    ind_ids = {}
    for j, i_ in enumerate(ind_of):
        if i_:
            ind_ids.setdefault(i_, []).append(j)
    with np.errstate(invalid="ignore"):
        mover = UNI & (CHG >= 4) & (RV >= 2)
    THEME = np.zeros((T, N), bool)
    for i_, js in ind_ids.items():
        if len(js) < 4:
            continue
        js = np.array(js)
        cnt = mover[:, js].sum(axis=1)
        tot = np.maximum(UNI[:, js].sum(axis=1), 1)
        hot = (cnt >= 3) & (cnt / tot >= 0.15)
        THEME[np.ix_(hot, js)] = True
    THEME &= mover

    # ---- EP days
    with np.errstate(invalid="ignore"):
        is_gap = UNI & (GAP >= GAP_MIN) & ((RV >= GAP_RVOL) | LOCK)
        is_move = UNI & ~is_gap & (GAP < GAP_MIN) & (CHG >= MOVE_CHG) & (RV >= MOVE_RVOL) & (CLV >= MOVE_CLV)
        Cr = Cf.copy()
        Cr[T - 1] = np.nan                           # the empty "next session" row is not a price
        F = {k: (shift_rows(Cr, -k) / C - 1) * 100 for k in FWD}
        UM = {k: [r2(x) for x in np.nanmean(np.where(UNI, F[k], np.nan), axis=1)[:T0]] for k in FWD}
        G1 = (shift_rows(O, -1) / C - 1) * 100
        MFE = (pd.DataFrame(H[::-1]).shift(1).rolling(20, min_periods=1).max().to_numpy()[::-1] / C - 1) * 100
        MAE = (pd.DataFrame(L[::-1]).shift(1).rolling(20, min_periods=1).min().to_numpy()[::-1] / C - 1) * 100
    listed_d = np.array([np.datetime64(listed[s], "D") if s in listed else np.datetime64("NaT", "D") for s in syms], dtype="datetime64[D]")

    def age_years(j, day):
        """Years since listing on `day` (None when NSE's list has no listing date)."""
        if np.isnat(listed_d[j]):
            return None
        return float((np.datetime64(day, "D") - listed_d[j]).astype(int)) / 365.25

    events = []
    last = T0 - 1
    tt, jj = np.nonzero(is_gap | is_move)
    for t, j in zip(tt.tolist(), jj.tolist()):
        kind_ = 0 if is_gap[t, j] else 1
        resg, res_any, when, cats, known = tag(t, j, kind_)
        d = dates_x[t]
        season = results_season(d)
        if kind_ == 1 and not (res_any or (not known and season)) and t < last - KEEP_MOVES + 1:
            continue                               # old no-gap move with no results link: not kept
        day = d.date()
        gk = quarter_index(j, day, bool(resg))
        g = growth_at(tvq.get(j), gk) if gk is not None else None
        ay = age_years(j, day)
        f = lambda A: (float(A[t, j]) if np.isfinite(A[t, j]) else None)  # noqa: E731
        lock, ucc = bool(LOCK[t, j]), bool(UCC[t, j])
        # scored from the figures as they are stored and shown (gap, day and volume to 0.1, close position to 0.01)
        sp = score_price(i10(GAP[t, j]) / 10, i10(CHG[t, j]) / 10, iround(CLV[t, j] * 100) / 100, (i10(f(ADR)) or 0) / 10, lock, bool(HALF[t, j]) and kind_ == 0, kind_)
        sv = score_volume(None if f(RV) is None else i10(f(RV)) / 10, lock)
        sc_ = score_context(f(DH), f(A200), f(RP[5]), f(RP[21]), f(BL))
        st_ = score_trade(f(MC), f(LIQ), int(band[j]))
        sa = score_catalyst(resg, cats, bool(THEME[t, j]), g if resg else None, known, season)
        kf, sim = simulate(t, j, O, H, L, C, E10, E21, T0)
        fl = (1 if lock else 0) | (2 if ucc else 0) | (4 if np.isfinite(VMAX[t, j]) and V[t, j] >= VMAX[t, j] else 0) | (8 if season else 0) \
            | (16 if THEME[t, j] else 0) | (32 if SER[t, j] == "BE" else 0) | (64 if syms[j] in fo else 0) | (128 if HALF[t, j] else 0) \
            | (256 if np.isfinite(SR[t, j]) and SR[t, j] <= 0.02 else 0) | (512 if known else 0)
        events.append({
            "t": t, "j": j, "ty": kind_, "gap": GAP[t, j], "chg": CHG[t, j], "clv": CLV[t, j], "rv": f(RV), "fl": fl,
            "mc": f(MC), "lq": f(LIQ), "adr": f(ADR), "r5": f(RP[5]), "r21": f(RP[21]), "r63": f(RP[63]), "r126": f(RP[126]),
            "dh": f(DH), "a200": f(A200), "bl": f(BL), "age": ay, "s150": f(S150up),
            "ctx": context_code(f(DH), f(A200), f(RP[5]), f(RP[21]), f(RP[63]), f(BL), f(S150up), ay),
            "res": resg, "rday": res_any, "when": when, "cats": cats, "g": g,
            "sa": sa, "sp": sp, "sv": sv, "sx": sc_, "st": st_, "sc": sa + sp + sv + sc_ + st_,
            "dp": f(DP), "reg": int(reg[t]), "brd": BRD[t] if np.isfinite(BRD[t]) else None,
            "g1": f(G1), "f": {k: f(F[k]) for k in FWD}, "mfe": f(MFE), "mae": f(MAE), "kf": kf,
            "rk": (C[t, j] / L[t, j] - 1) * 100 if L[t, j] > 0 else None, "sim": sim,
            "o": O[t, j], "h": H[t, j], "l": L[t, j], "c": C[t, j], "pc": PC[t, j],
        })
    events.sort(key=lambda e: (e["t"], -e["sc"]))
    n_gap = sum(1 for e in events if e["ty"] == 0)
    log(f"EP days: {n_gap:,} gaps + {len(events) - n_gap:,} no-gap moves, {sum(1 for e in events if e['res'] == 2):,} right after results ({time.time() - t0:.0f}s)")

    # ---- follow-through radar: the latest EP of each stock within the last RADAR sessions
    latest = {}
    for i, e in enumerate(events):
        if e["t"] >= last - RADAR + 1:
            latest[e["j"]] = i
    radar = []
    for j, i in latest.items():
        e = events[i]
        if not traded[last, j] or not live_uni[j]:
            continue
        rs = radar_state(e["t"], j, last, O, H, L, C, V, E10, E21, ADR, e["clv"])
        if rs:
            rs["e"] = i
            radar.append(rs)

    # ---- stocks on the page (traded in the last session, liquid): the context a gap tomorrow would have
    today_s = date_s[last]
    last_close_stamp = f"{today_s} 15:30"
    now_stamp = now.strftime("%Y-%m-%d %H:%M")
    stocks, j_row = [], {}
    SC = ["s", "n", "sec", "ind", "u", "fo", "be", "band", "c", "pc", "o", "h", "l", "v", "v50", "v20", "lq", "mc", "ff", "adr", "e10", "e21", "s50",
          "s200", "h52", "r5", "r21", "r63", "r126", "bl", "dh", "a200", "ctx", "sx", "st", "age", "lr", "lrq", "nr", "sg", "eg", "og", "sg1", "eg1",
          "gf", "gs", "an", "qe", "ann", "tv", "dp", "sq", "eq"]
    ix_bits = {code: 1 << b for b, (code, _l) in enumerate(INDEX_BITS)}
    V50n = np.nanmean(np.where(np.isfinite(V[max(0, T0 - 50):T0]), V[max(0, T0 - 50):T0], np.nan), axis=0)
    V20n = np.nanmean(np.where(np.isfinite(V[max(0, T0 - 20):T0]), V[max(0, T0 - 20):T0], np.nan), axis=0)
    H52n = np.nanmax(H[max(0, T0 - 252):T0], axis=0)
    vt = T - 1                                    # the empty "next session" row
    upcoming = []
    for j in np.flatnonzero(live_uni).tolist():
        s = syms[j]
        tk = fnd.tv_key(s)
        tvb = tv_by.get(tk) or ("", "", "", "")
        f = lambda A: (float(A[vt, j]) if np.isfinite(A[vt, j]) else None)  # noqa: E731
        ay = age_years(j, dates[-1].date())
        u = 0
        for code, bit in ix_bits.items():
            if s in lists.get(code, ()):
                u |= bit
        lr, lrq = None, None
        rl = [x for x in res_by.get(j, ()) if x[0] <= now_stamp]
        if rl:
            lr, lrq = max(rl)
        cl = cal_by.get(j, [])
        past = [d_ for d_, p_ in cl if "R" in p_ and d_ <= today_s]
        if past and (lr is None or past[-1] > lr[:10]):
            lr, lrq = past[-1], None
        nr_ = next((d_ for d_, p_ in cl if "R" in p_ and d_ > today_s), None)
        q = tvq.get(j)
        if lr is None and q and q.get("er") and q["er"] <= now.timestamp():
            lr = (dt.datetime.fromtimestamp(q["er"], dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %H:%M")
        if nr_ is None and q and q.get("nx") and q["nx"] > now.timestamp() - 86400:
            nr_ = (dt.datetime.fromtimestamp(q["nx"], dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
        g = growth_at(q, 0) if q else None
        recent = [(ts_, c_, tx_, f_) for ts_, c_, tx_, f_ in ann_by.get(j, ()) if ts_ > f"{date_s[max(0, last - 2)]} 15:30" and c_ in CAT_ORDER][-3:]
        ctx = context_code(f(DH), f(A200), f(RP[5]), f(RP[21]), f(RP[63]), f(BL), f(S150up), ay)
        row = {
            "s": s, "n": (eq_names.get(s) or names.get(s) or tvb[2] or s)[:40], "sec": nse_sec.get(s) or ind_map.get(tvb[1]) or sec_map.get(tvb[0]) or "",
            "ind": tvb[1] or "", "u": u, "fo": int(s in fo), "be": int(SERf[last, j] == "BE"), "band": int(band[j]),
            "c": r2(C[last, j]), "pc": r2(PC[last, j]), "o": r2(O[last, j]), "h": r2(H[last, j]), "l": r2(L[last, j]), "v": iround(V[last, j]),
            "v50": iround(V50n[j]), "v20": iround(V20n[j]), "lq": r1(liq_now[j]), "mc": iround(mc_now[j]),
            "ff": r1(float_pct.get(tk)) if float_pct.get(tk) == float_pct.get(tk) else None, "adr": r1(f(ADR)),
            "e10": r2(E10[last, j]), "e21": r2(E21[last, j]), "s50": r2(S50[last, j]), "s200": r2(S200[last, j]), "h52": r2(H52n[j]),
            "r5": r1(f(RP[5])), "r21": r1(f(RP[21])), "r63": r1(f(RP[63])), "r126": r1(f(RP[126])), "bl": iround(f(BL)), "dh": r1(f(DH)),
            "a200": r1(f(A200)), "ctx": ctx, "sx": r1(score_context(f(DH), f(A200), f(RP[5]), f(RP[21]), f(BL))),
            "st": r1(score_trade(float(mc_now[j]), float(liq_now[j]), int(band[j]))), "age": r1(ay), "lr": lr, "lrq": lrq, "nr": nr_,
            "sg": r1(g["sg"]) if g else None, "eg": r1(g["eg"]) if g else None, "og": r1(g["og"]) if g else None,
            "sg1": r1(g["sg1"]) if g else None, "eg1": r1(g["eg1"]) if g else None, "gf": gflags(g), "gs": r1(growth_score(g)) if g else None,
            "an": q.get("an") if q else None, "qe": q["qe"].isoformat() if q else None,
            "ann": [[ts_, c_, tx_[:120], f_] for ts_, c_, tx_, f_ in recent] or None, "tv": tk, "dp": r1(DP[last, j]),
            "sq": r1(g["sq"]) if g else None, "eq": r1(g["eq"]) if g else None,
        }
        j_row[j] = len(stocks)
        stocks.append([row[k] for k in SC])
        if nr_ and nr_ <= (dates[-1] + pd.Timedelta(days=14)).strftime("%Y-%m-%d"):
            upcoming.append(nr_)
    log(f"{len(stocks)} stocks on the page ({time.time() - t0:.0f}s)")

    # ---- output: recent events (full detail) in ep-data.js, all events (columns) in ep-hist.js
    def ev_row(e, recent_file):
        g = e["g"] or {}
        sim = e["sim"]
        base = [e["t"], (j_row.get(e["j"], -1) if recent_file else e["hj"]), e["ty"], i10(e["gap"]), i10(e["chg"]), iround(e["clv"] * 100), i10(e["rv"]), e["fl"],
                iround(e["mc"]), i10(e["lq"]), i10(e["adr"]), i10(e["r5"]), i10(e["r21"]), iround(e["r63"]), iround(e["r126"]), i10(e["dh"]), i10(e["a200"]),
                iround(e["bl"]), i10(e["age"]), e["ctx"], e["res"], e["rday"], ",".join(e["cats"]) or None, iround(g.get("sg")), iround(g.get("eg")),
                iround(g.get("og")), gflags(e["g"]), iround(e["sc"]), [iround(e[k]) for k in ("sa", "sp", "sv", "sx", "st")],
                iround(e["dp"]), e["reg"], iround(e["brd"]), i10(e["g1"])] + [i10(e["f"][k]) for k in FWD] + [
                i10(e["mfe"]), i10(e["mae"]), e["kf"], i10(e["rk"]),
                i10(sim["x10"][0]), sim["x10"][1], i10(sim["x21"][0]), sim["x21"][1], i10(sim["t20"][0]), sim["t20"][1],
                iround(g.get("sq")), iround(g.get("eq")), i10((e["h"] / e["pc"] - 1) * 100 if e["pc"] and e["pc"] > 0 else None)]
        if recent_file:
            base += [e["when"], r2(e["o"]), r2(e["h"]), r2(e["l"]), r2(e["c"]), r2(e["pc"]), syms[e["j"]]]
        return base

    EC = ["t", "j", "ty", "gap", "chg", "clv", "rv", "fl", "mc", "lq", "adr", "r5", "r21", "r63", "r126", "dh", "a200", "bl", "age", "ctx", "res", "rday",
          "cats", "sg", "eg", "og", "gf", "sc", "parts", "dp", "reg", "brd", "g1"] + [f"f{k}" for k in FWD] + [
          "mfe", "mae", "kf", "rk", "x10", "x10k", "x21", "x21k", "t20", "t20k", "sq", "eq", "hi"]
    hist_syms, hidx = [], {}
    for e in events:
        if e["j"] not in hidx:
            hidx[e["j"]] = len(hist_syms)
            hist_syms.append(syms[e["j"]])
        e["hj"] = hidx[e["j"]]
    rec_from = last - RECENT + 1
    rec_idx = [i for i, e in enumerate(events) if e["t"] >= rec_from]
    rec_pos = {i: k for k, i in enumerate(rec_idx)}
    recent_rows = [ev_row(events[i], True) for i in rec_idx]
    for r in radar:
        r["e"] = rec_pos[r["e"]]
    RC = ["e", "st", "k", "trig", "stop", "risk", "pull", "ext", "tight", "vd", "hh", "since"]
    radar_rows = [[r[k] for k in RC] for r in radar]

    # results since the last close, and board meetings for results up to the next session (the list to prepare before the open)
    watch = []
    horizon = max(now.date().isoformat(), nxt.strftime("%Y-%m-%d"))
    for j, ridx in j_row.items():
        lr = stocks[ridx][SC.index("lr")]
        if lr and len(lr) > 10 and lr > last_close_stamp:
            watch.append([ridx, "out", lr])
            continue
        for d_, p_ in cal_by.get(j, ()):
            if "R" in p_ and today_s <= d_ <= horizon and not (lr and lr[:10] == d_ and len(lr) > 10):
                watch.append([ridx, "cal", d_])
                break

    def cover(lo, what):
        return {"from": lo, "what": what}

    meta = {
        "generated": now.strftime("%Y-%m-%d %H:%M IST"), "version": VERSION, "nse_date": today_s, "next": nxt.strftime("%Y-%m-%d"),
        "first": date_s[0], "dates": date_s[:T0], "shards": mo.SHARDS, "recent_from": date_s[max(0, rec_from)], "radar_sessions": RADAR,
        "rules": {"gap": GAP_MIN, "gap_rvol": GAP_RVOL, "move_chg": MOVE_CHG, "move_rvol": MOVE_RVOL, "move_clv": MOVE_CLV,
                  "min_price": MIN_PRICE, "min_liq": MIN_LIQ, "min_mcap": MIN_MCAP, "fwd": list(FWD)},
        "index_bits": [[c, l] for c, l in INDEX_BITS], "band_src": band_src,
        "cover": {"cal": cover(cal_lo, sorted(cal_years)), "res": cover(res_lo, len(resf)), "ann": cover(ann_lo, len(ann)), "tv": len(tvq),
                  "status": store_status, "last": est.state.get("last", {})},
        "market": {"reg": int(reg[T - 1]), "brd": r1(BRD[T - 1]), "reg_last": int(reg[last])},
        "counts": {"stocks": len(stocks), "events": len(events), "recent": len(recent_rows), "radar": len(radar_rows),
                   "upcoming14": len(upcoming)},
        "sc": SC, "ec": EC + ["when", "o", "h", "l", "c", "pc", "sym"], "rc": RC,
    }
    out = {"meta": meta, "stocks": stocks, "events": recent_rows, "radar": radar_rows, "watch": watch}
    site.mkdir(parents=True, exist_ok=True)
    txt = "window.EP_DATA=" + sl.dumps(out) + ";\n"
    (site / "ep-data.js").write_text(txt, encoding="utf-8")

    quarters = {}
    for j, q in tvq.items():
        if j in j_row or j in hidx:
            quarters[syms[j]] = [q["qe"].isoformat(), [iround(x / 1e5) if x is not None else None for x in q["rev"][:12]],
                                 [iround(x / 1e5) if x is not None else None for x in q["ebd"][:12]],
                                 [iround(x / 1e5) if x is not None else None for x in q["pat"][:12]], [r2(x) for x in q["eps"][:12]]]
    hist = {"generated": meta["generated"], "ec": EC, "syms": [[s, (eq_names.get(s) or names.get(s) or s)[:40]] for s in hist_syms],
            "ev": [ev_row(e, False) for e in events], "um": {str(k): UM[k] for k in FWD},
            "reg": [int(x) for x in reg[:T0]], "brd": [iround(x) if np.isfinite(x) else None for x in BRD[:T0]], "q": quarters}
    htxt = "window.EP_HISTORY=" + sl.dumps(hist) + ";\n"
    (site / "ep-hist.js").write_text(htxt, encoding="utf-8")
    log(f"wrote ep-data.js ({len(txt) / 1e6:.2f} MB: {len(stocks)} stocks, {len(recent_rows)} recent EP days, {len(radar_rows)} on the radar, "
        f"{len(watch)} on the results watch) and ep-hist.js ({len(htxt) / 1e6:.2f} MB: {len(events):,} EP days) in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
