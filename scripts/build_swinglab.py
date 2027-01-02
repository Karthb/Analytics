"""
Build the data files for the Swing Lab page (site/swinglab.html).

    python scripts/build_swinglab.py                 # fetch TradingView fundamentals + macro, then build
    python scripts/build_swinglab.py --no-download   # rebuild from stored NSE data only (no research notes)

Writes next to the page:
  site/swinglab-data.js     strategy leaderboard (every rule x every exit), model portfolios vs Nifty 50 and the
                            equal-weight universe, market regime, radar (setups forming / triggered / open),
                            "which stocks it works in" profiles, macro readings
  site/sl-hist/hNN.js       per-stock daily OHLCV, past trades of every rule and the research note
                            (128 shards, loaded on demand by CRC32 of the symbol, like sm-hist)

What is tested
  * 23 swing rules from Market Lab (github.com/heysanjeevv/market-lab, MIT) ported as written, plus two of
    Karthik's own systems from the project handbooks: the yearly-R4 / 52-week-high breakout (+10% swing,
    trend and leader variants) and the optimised Pocket Pivot R4.
  * Every rule under 11 exits (Market Lab's 7 + the handbooks' 4), signal at a day's close, entry at the next
    day's open (Market Lab) and, for the handbook systems, also at the signal day's close (their documented
    "buy in the last 30 minutes" practice). Stops are placed before entry; a gap through the stop fills at the
    open. Delivery costs on every round trip.
  * Universe, point in time and survivorship-free: each day the 800 most liquid NSE main-board stocks by 60-day
    median traded value (EQ/BE series, close >= Rs 20, >= 252 sessions of history). Stocks that later
    delisted stay in the test until their last session.

Data: the NSE EOD store (data/eod, ~5 years) adjusted for splits/bonuses exactly like the other pages, plus
announced ratios for 2022-23 when NSE published no issue sizes; Nifty 50 from data/indices.
Educational research, not investment advice.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import multiprocessing as mp
import os
import re
import sys
import time
import warnings
import zlib
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_data as bd  # noqa: E402
import fundamentals as fnd  # noqa: E402
import nse_data as nse  # noqa: E402
import nse_indices as ni  # noqa: E402
import sl_industries as IND  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
IST = ZoneInfo("Asia/Kolkata")
warnings.filterwarnings("ignore", message="(Mean of empty slice|All-NaN slice encountered|invalid value encountered|divide by zero)")
np.seterr(all="ignore")

VERSION = "1.0"
TOP_N = 800              # universe size (by 60-day median traded value)
MIN_PRICE = 20.0
MIN_BARS = 252           # sessions of history before a stock can be traded (52-week features)
SHARDS = 128
CAPITAL = 1_000_000
SLOTS_ML, SLOTS_K = 10, 15
LIQ_COST_RANK = 400      # less liquid half of the universe pays extra slippage
CLOSED_SESSIONS = 60     # radar: model-portfolio trades closed in the last N sessions (the page shows 10 unless asked for more)
# NSE index lists for the radar's Size filter (bit n of the "ix" map; current constituents, like the other pages)
INDEX_BITS = [("N50", "Nifty 50"), ("NN50", "Nifty Next 50"), ("N100", "Nifty 100"), ("N200", "Nifty 200"), ("N500", "Nifty 500"),
              ("NTM", "Nifty Total Market"), ("MID150", "Nifty Midcap 150"), ("SML250", "Nifty Smallcap 250"),
              ("MICRO250", "Nifty Microcap 250")]
MAIN_SERIES = {"EQ", "BE"}


def log(msg: str) -> None:
    print(f"[swinglab] {msg}", flush=True)


# Delivery (CNC) round trip as a fraction, Market Lab's cost model: STT 0.1% on buy and sell, stamp 0.015% on the
# buy, NSE txn 0.00297% x2, SEBI 0.0001% x2, DP ~Rs 16 on the sell (on Rs 1 lakh), GST 18% on txn+SEBI+DP,
# slippage 0.05% a side; brokerage 0 (most brokers: free delivery). = 0.341%.
def cost_frac(notional: float = 100000.0) -> float:
    stt, stamp, txn, sebi, dp, slip = 0.002, 0.00015, 2 * 0.0000297, 2 * 0.000001, 15.93 / notional, 0.001
    return stt + stamp + txn + sebi + dp + 0.18 * (txn + sebi + dp) + slip


COST = cost_frac()
COST_ILLIQ = COST + 0.002   # +0.1% slippage a side outside the 400 most liquid (handbook: 0.6% for the less liquid half)


# --------------------------------------------------------------------------- small helpers (Market Lab's)
def shift(x, k=1, fill=np.nan):
    x = np.asarray(x, dtype=float)
    out = np.empty_like(x, dtype=float)
    if k > 0:
        out[:k] = fill
        out[k:] = x[:-k]
    else:
        out[:] = x
    return out


def ema(x, n):
    return pd.Series(x).ewm(span=n, adjust=False).mean().values


def rma(x, n):
    return pd.Series(x).ewm(alpha=1 / n, adjust=False).mean().values


def supertrend(h, l, c, atr, mult=3.0):
    hl2 = (h + l) / 2
    up, dn = hl2 - mult * atr, hl2 + mult * atr
    n = len(c)
    fu, fd, d = up.copy(), dn.copy(), np.ones(n)
    for i in range(1, n):
        fu[i] = max(up[i], fu[i - 1]) if c[i - 1] > fu[i - 1] else up[i]
        fd[i] = min(dn[i], fd[i - 1]) if c[i - 1] < fd[i - 1] else dn[i]
        d[i] = 1 if c[i] > fd[i - 1] else -1 if c[i] < fu[i - 1] else d[i - 1]
    return d, np.where(d > 0, fu, fd)


def X(cond):
    return np.nan_to_num(np.asarray(cond, float)) > 0


def roll(a, n, fn="max", minp=None):
    s = pd.Series(a).rolling(n, min_periods=minp or n)
    return getattr(s, fn)().values


def r2(x, nd=2):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return round(f, nd) if math.isfinite(f) else None


# --------------------------------------------------------------------------- corporate-action ratios (2022-23)
_FV = re.compile(r"(?:FV|FACE\s*VALUE)?\s*(?:SPLT|SPLIT|SUB[- ]?DIV\w*)[^0-9]*?(?:RS|RE)?\.?\s*([\d.]+)\D+?(?:TO|-)\s*(?:RS|RE)?\.?\s*([\d.]+)", re.I)
_BONUS = re.compile(r"BONUS\D*(\d+)\s*:\s*(\d+)", re.I)
_CONS = re.compile(r"CONSOL\w*[^0-9]*?(?:RS|RE)?\.?\s*([\d.]+)\D+?(?:TO|-)\s*(?:RS|RE)?\.?\s*([\d.]+)", re.I)


def ratio_of(purpose: str) -> float | None:
    """Price factor implied by an NSE Bc purpose text (None if it is not a split / bonus / consolidation)."""
    p = purpose.upper()
    if re.search(r"NCRPS|PREF|DEBENTURE|\bNCD\b|WARRANT", p):
        return None          # bonus preference shares / debentures do not change the equity price
    m = _BONUS.search(p)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        return b / (a + b) if a > 0 and b > 0 else None
    m = _CONS.search(p)
    if m:
        old, new = float(m.group(1)), float(m.group(2))
        return new / old if old > 0 and new > old else None
    m = _FV.search(p)
    if m:
        old, new = float(m.group(1)), float(m.group(2))
        return new / old if old > 0 and 0 < new < old else None
    return None


def load_ca_ratios(meta: Path) -> dict:
    p = meta / "corp_actions.csv"
    if not p.exists():
        return {}
    ca = pd.read_csv(p, dtype=str, keep_default_na=False).drop_duplicates()
    out: dict = {}
    for sym, raw, purpose in zip(ca["symbol"], ca["ex_date"], ca["purpose"]):
        f = ratio_of(purpose)
        if f is None:
            continue
        d = None
        for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y"):
            try:
                d = pd.Timestamp(dt.datetime.strptime(raw.strip(), fmt))
                break
            except ValueError:
                continue
        if d is None:
            continue
        key = (sym.strip(), d)
        out.setdefault(key, {})[purpose.strip().upper()] = f     # the same notice can repeat across files
    return {k: float(np.prod(list(v.values()))) for k, v in out.items()}


# --------------------------------------------------------------------------- history
def load_history(store, ref, start):
    raw = store.load(start)
    if raw.empty:
        return None
    raw = nse.remove_duplicate_days(store, raw)
    have = set(raw["date"].dt.date)
    no_sess = store.no_session_dates()
    unknown = [d for d in pd.bdate_range(raw["date"].min(), raw["date"].max()).date
               if d not in have and d not in no_sess]
    nse_date = raw["date"].max()
    df = bd.apply_symbol_changes(raw, ref["symchg"])
    df = bd.link_by_isin(df)
    df["_p"] = df["series"].map(nse.SERIES_PRIORITY).fillna(9)
    df = df.sort_values(["symbol", "date", "_p"]).drop_duplicates(["symbol", "date"], keep="first").drop(columns="_p")
    df, events = bd.adjust_corporate_actions(df, unknown, bd.load_ca_notices(store.meta), ratios=load_ca_ratios(store.meta))
    return df.sort_values(["symbol", "date"]).reset_index(drop=True), events, nse_date


# --------------------------------------------------------------------------- per-stock features
def features(o, h, l, c, v, mkt_up, mkt_roc63, rsr, rank):
    """Market Lab's swing features (lab/swing.py) on one stock's own trading days, plus the handbook gates.
    mkt_up / mkt_roc63: Nifty 50 above its 200-day SMA and its 63-day change, aligned to the stock's days;
    rsr: RS Rating (1-99, rotation-page formula); rank: liquidity rank in the universe (NaN = not in it)."""
    n = len(c)
    f = {"o": o, "h": h, "l": l, "c": c, "v": v, "n": n}
    tr = np.maximum(h - l, np.maximum(abs(h - shift(c, 1, c[0])), abs(l - shift(c, 1, c[0]))))
    f["atr"] = rma(tr, 14)
    s = pd.Series(c)
    for k in (5, 10, 20, 50, 100, 150, 200):
        f[f"sma{k}"] = s.rolling(k).mean().values
    for k in (10, 20, 50):
        f[f"ema{k}"] = ema(c, k)
    dlt = np.diff(c, prepend=c[0])
    for k in (2, 14):
        f[f"rsi{k}"] = 100 - 100 / (1 + rma(np.maximum(dlt, 0), k) / np.maximum(rma(np.maximum(-dlt, 0), k), 1e-12))
    sd = s.rolling(20).std().values
    f["bbu"], f["bbl"] = f["sma20"] + 2 * sd, f["sma20"] - 2 * sd
    f["bbw"] = 4 * sd / f["sma20"]
    f["bbw_min"] = roll(f["bbw"], 120, "min")
    f["hh10"] = roll(h, 10, "max")
    f["ll10i"] = roll(l, 10, "min")
    f["hh20"] = shift(roll(h, 20, "max"))
    f["hh55"] = shift(roll(h, 55, "max"))
    f["hh252"] = shift(roll(h, 252, "max"))
    f["h252i"] = roll(h, 252, "max", 200)          # including today (for "within 5% of the 52-week high")
    f["ll10"] = roll(l, 10, "min")
    f["ll20"] = roll(l, 20, "min")
    f["ll20p"] = shift(f["ll20"])                   # the previous 20 days' low (trend exit)
    f["vavg"] = shift(roll(v, 50, "mean"))
    m = ema(c, 12) - ema(c, 26)
    f["macd"], f["macds"] = m, ema(m, 9)
    f["st"], f["stl"] = supertrend(h, l, c, rma(tr, 10), 3.0)
    up, dn = h - shift(h, 1, h[0]), shift(l, 1, l[0]) - l
    pdm, mdm = np.where((up > dn) & (up > 0), up, 0), np.where((dn > up) & (dn > 0), dn, 0)
    a = np.maximum(f["atr"], 1e-12)
    pdi, mdi = 100 * rma(pdm, 14) / a, 100 * rma(mdm, 14) / a
    f["adx"], f["pdi"], f["mdi"] = rma(100 * abs(pdi - mdi) / np.maximum(pdi + mdi, 1e-12), 14), pdi, mdi
    rng = h - l
    f["nr7"] = rng <= roll(rng, 7, "min")
    f["inside"] = (h < shift(h)) & (l > shift(l))
    f["roc63"] = s.pct_change(63).values * 100
    f["roc126"] = s.pct_change(126).values * 100
    f["gap"] = (o / shift(c) - 1) * 100
    f["chg"] = (c / shift(c) - 1) * 100
    body = abs(c - o)
    f["bull_engulf"] = (c > o) & (shift(c) < shift(o)) & (c >= shift(o)) & (o <= shift(c))
    f["hammer"] = ((np.minimum(o, c) - l) >= 2 * body) & ((h - np.maximum(o, c)) <= 0.3 * np.maximum(rng, 1e-9))
    f["mkt_up"] = np.asarray(mkt_up, bool)
    f["rs63"] = f["roc63"] - mkt_roc63
    f["uptrend"] = (c > f["sma200"]) & (f["sma50"] > f["sma200"]) & (f["ema20"] > f["sma50"])
    # ---- handbook gates (NSE +10% Swing handbook v2 / Pocket Pivot R4 handbook)
    f["rsr"], f["rank"] = rsr, rank
    f["stage2"] = X(c > f["sma150"]) & X(f["sma150"] > shift(f["sma150"], 20))
    f["near52"] = X(c >= 0.95 * f["h252i"])
    f["atrp"] = f["atr"] / c * 100
    f["atr_ok"] = X(f["atrp"] >= 2.5) & X(f["atrp"] <= 7)
    f["no_big"] = ~X(roll(f["chg"], 20, "max", 1) > 15)
    f["rs80"] = X(rsr >= 80)
    return f


def yearly_camarilla(dates_np, h, l, c):
    """Previous calendar year's H/L/C of the stock's own (adjusted) bars -> Camarilla R4 and R3 for every bar."""
    yr = pd.DatetimeIndex(dates_np).year.values
    df = pd.DataFrame({"y": yr, "h": h, "l": l, "c": c})
    g = df.groupby("y").agg(H=("h", "max"), L=("l", "min"), C=("c", "last"))
    prev = g.shift(1)                          # levels for year Y come from year Y-1
    hh, ll, cc = (prev[k].reindex(yr).values for k in ("H", "L", "C"))
    rng = hh - ll
    return cc + rng * 1.1 / 2, cc + rng * 1.1 / 4  # R4, R3


def next_session_r4(dates_np, h, l, c, r4_last, next_year):
    """Yearly Camarilla R4 in force at the NEXT session, which is what the radar's "ready" triggers are for.

    Inside a year it is the last bar's own level. When the next session starts a new calendar year the levels
    switch to the year just ended (its H / L / C), exactly as the backtest does on that session: without this the
    radar built after the last session of December still quoted last year's R4 for the first session of January."""
    y = int(pd.Timestamp(dates_np[-1]).year)
    if next_year is None or next_year <= y:
        return r4_last
    m = pd.DatetimeIndex(dates_np).year.values == y
    return float(c[m][-1] + (np.max(h[m]) - np.min(l[m])) * 1.1 / 2)


# --------------------------------------------------------------------------- strategies: fn(f) -> (signal, stop)
def s_breakout20(f):
    return X(f["c"] > f["hh20"]) & f["uptrend"], f["c"] - 2 * f["atr"]


def s_breakout55(f):
    return X(f["c"] > f["hh55"]) & f["uptrend"], f["c"] - 2.5 * f["atr"]


def s_52wk(f):
    return X(f["c"] > f["hh252"]) & X(f["v"] > 1.5 * f["vavg"]), f["c"] - 2.5 * f["atr"]


def s_pullback20(f):
    touch = X(f["l"] <= f["ema20"]) & X(f["c"] > f["ema20"]) & X(f["c"] > f["o"])
    return touch & f["uptrend"], np.fmin(f["l"], shift(f["l"])) - 0.5 * f["atr"]


def s_pullback50(f):
    touch = X(f["l"] <= f["sma50"] * 1.01) & X(f["c"] > f["sma50"]) & X(f["c"] > f["o"])
    return touch & X(f["c"] > f["sma200"]) & X(f["sma50"] > f["sma200"]), f["l"] - 0.5 * f["atr"]


def s_rsi2(f):
    return X(f["rsi2"] < 10) & X(f["c"] > f["sma200"]), f["c"] - 2.5 * f["atr"]


def s_3down(f):
    d3 = X(f["c"] < shift(f["c"])) & X(shift(f["c"]) < shift(f["c"], 2)) & X(shift(f["c"], 2) < shift(f["c"], 3))
    return d3 & f["uptrend"], f["c"] - 2.5 * f["atr"]


def s_bb_low(f):
    return X(f["c"] < f["bbl"]) & X(f["c"] > f["sma200"]), f["c"] - 2.5 * f["atr"]


def s_squeeze(f):
    tight = X(shift(f["bbw"]) <= shift(f["bbw_min"]) * 1.1)
    return tight & X(f["c"] > f["bbu"]) & X(f["c"] > f["sma200"]), f["sma20"] - 0.5 * f["atr"]


def s_nr7(f):
    was = shift(f["nr7"].astype(float), 1, 0) > 0
    return was & X(f["c"] > shift(f["h"])) & f["uptrend"], shift(f["l"]) - 0.3 * f["atr"]


def s_inside(f):
    was = shift(f["inside"].astype(float), 1, 0) > 0
    return was & X(f["c"] > shift(f["h"], 2)) & f["uptrend"], shift(f["l"]) - 0.3 * f["atr"]


def s_flag(f):
    pole = (shift(f["c"], 5) / shift(f["c"], 15) - 1) * 100
    fh = shift(roll(f["h"], 5, "max"))
    fl = shift(roll(f["l"], 5, "min"))
    ok = X(pole > 12) & X((fh - fl) < 2.0 * f["atr"]) & X(f["c"] > fh)
    return ok & X(f["c"] > f["sma50"]), fl - 0.3 * f["atr"]


def s_ema_cross(f):
    x = X(f["ema20"] > f["sma50"]) & X(shift(f["ema20"]) <= shift(f["sma50"]))
    return x & X(f["c"] > f["sma200"]), f["c"] - 2.5 * f["atr"]


def s_golden(f):
    x = X(f["sma50"] > f["sma200"]) & X(shift(f["sma50"]) <= shift(f["sma200"]))
    return x, f["c"] - 3 * f["atr"]


def s_macd(f):
    x = X(f["macd"] > f["macds"]) & X(shift(f["macd"]) <= shift(f["macds"])) & X(f["macd"] > 0)
    return x & f["uptrend"], f["c"] - 2.5 * f["atr"]


def s_supertrend(f):
    return (f["st"] > 0) & (shift(f["st"]) < 0) & X(f["c"] > f["sma200"]), f["stl"]


def s_adx(f):
    strong = X(f["adx"] > 25) & X(f["pdi"] > f["mdi"])
    dip = X(f["c"] > f["ema10"]) & X(shift(f["c"]) <= shift(f["ema10"]))
    return strong & dip & f["uptrend"], f["ll10"] - 0.3 * f["atr"]


def s_engulf(f):
    near = X(f["l"] <= f["ema20"] * 1.01)
    return f["bull_engulf"] & near & f["uptrend"], np.fmin(f["l"], shift(f["l"])) - 0.3 * f["atr"]


def s_hammer(f):
    near = X(f["l"] <= f["sma50"] * 1.01) | X(f["l"] <= f["ema20"])
    return f["hammer"] & near & f["uptrend"], f["l"] - 0.3 * f["atr"]


def s_pocket(f):
    v, c = f["v"], f["c"]
    down_v = np.where(c < shift(c), v, 0)
    mx = shift(roll(down_v, 10, "max"))
    return X(c > shift(c)) & X(v > mx) & X(c > f["ema10"]) & f["uptrend"] & X(f["l"] <= f["sma50"] * 1.05), f["c"] - 2 * f["atr"]


def s_gap_go(f):
    return X(f["gap"] > 3) & X(f["v"] > 2.5 * f["vavg"]) & X(f["c"] > f["o"]) & X(f["c"] > f["sma50"]), f["l"] - 0.3 * f["atr"]


def s_vcp(f):
    """Tightening near highs: 10-day range under 3.6 ATR within 8% of the 52-week high, then a break."""
    r10 = shift(roll(f["h"], 10, "max")) - shift(roll(f["l"], 10, "min"))
    near = X(f["c"] >= 0.92 * f["hh252"])
    hh10 = shift(roll(f["h"], 10, "max"))
    return X(r10 < 1.8 * f["atr"] * 2) & near & X(f["c"] > hh10) & f["uptrend"] & X(f["v"] > 1.3 * f["vavg"]), \
        shift(roll(f["l"], 10, "min")) - 0.3 * f["atr"]


def s_rs_leader(f):
    dip = X(f["c"] > f["ema10"]) & X(shift(f["c"]) <= shift(f["ema10"]))
    return dip & X(f["rs63"] > 15) & f["uptrend"], f["ll10"] - 0.3 * f["atr"]


def k_gates(f):
    return f["stage2"] & f["near52"] & f["rs80"] & f["atr_ok"] & f["no_big"]


def k_breakout(f):
    """Handbook v2 trigger: first close >= 1.01 x yearly R4 after 15 sessions below it, or the first close at a
    new 52-week high in 20 sessions; gates: Stage 2, within 5% of the 52-week high, RS >= 80, ATR 2.5-7%,
    no one-day gain > 15% in 20 sessions. Stop -10%."""
    c, r4 = f["c"], f["r4"]
    lvl = 1.01 * r4
    below15 = X(shift(roll(c, 15, "max")) < lvl)
    trig_a = X(c >= lvl) & below15
    new_hi = X(c > f["hh252"])
    trig_b = new_hi & ~X(shift(roll(new_hi.astype(float), 20, "max", 1)) > 0)
    return (trig_a | trig_b) & k_gates(f), c * 0.9


def k_pp_r4(f):
    """Pocket Pivot R4 handbook, optimised setup (liquidity rank 51-800 is checked with the universe)."""
    o, h, l, c, v, r4 = f["o"], f["h"], f["l"], f["c"], f["v"], f["r4"]
    down_v = np.where(c < shift(c), v, 0)
    pp = X(c > shift(c)) & X(v > shift(roll(down_v, 10, "max")))
    upper = X((c - l) >= 0.5 * (h - l))
    wick_ok = ~X(h >= r4) | X((h - np.maximum(o, c)) < abs(c - o))
    near_r4 = X(abs(c / r4 - 1) <= 0.10)
    above50 = X(c >= 1.05 * f["sma50"])
    return pp & upper & wick_ok & near_r4 & above50 & k_gates(f) & X(f["rank"] >= 51), c * 0.9


# id -> (name, family, kind, fn, source, rule text)
STRATS = {
    "bo20": ("20-day breakout", "Breakout", "trend", s_breakout20, "ml", "Uptrend (close > 200 SMA, 50 SMA > 200 SMA, 20 EMA > 50 SMA). Close above the previous 20-day high. Stop 2 ATR below the close."),
    "bo55": ("55-day breakout (Turtle)", "Breakout", "trend", s_breakout55, "ml", "Uptrend. Close above the previous 55-day high. Stop 2.5 ATR below."),
    "hi52": ("52-week high + volume", "Breakout", "trend", s_52wk, "ml", "Close above the previous 52-week high on volume >= 1.5x the 50-day average. Stop 2.5 ATR below."),
    "pb20": ("Pullback to 20 EMA", "Pullback", "trend", s_pullback20, "ml", "Uptrend. The low touches the 20 EMA and the day closes green above it. Stop 0.5 ATR under the lower of today's and yesterday's low."),
    "pb50": ("Pullback to 50 SMA", "Pullback", "trend", s_pullback50, "ml", "Above the 200 SMA with 50 SMA > 200 SMA. Low within 1% of the 50 SMA, green close above it. Stop 0.5 ATR under the low."),
    "rsi2": ("RSI(2) dip", "Mean reversion", "mr", s_rsi2, "ml", "RSI(2) under 10 while above the 200 SMA. Stop 2.5 ATR below."),
    "dn3": ("3 down days in uptrend", "Mean reversion", "mr", s_3down, "ml", "Three lower closes in a row inside an uptrend. Stop 2.5 ATR below."),
    "bbl": ("Close under lower Bollinger", "Mean reversion", "mr", s_bb_low, "ml", "Close below the lower Bollinger band (20, 2) while above the 200 SMA. Stop 2.5 ATR below."),
    "sqz": ("Volatility squeeze break", "Breakout", "trend", s_squeeze, "ml", "Bollinger width yesterday within 10% of its 120-day low, then a close above the upper band, above the 200 SMA. Stop 0.5 ATR under the 20 SMA."),
    "nr7": ("NR7 breakout", "Breakout", "trend", s_nr7, "ml", "Yesterday had the narrowest range of 7 days; today closes above yesterday's high in an uptrend. Stop 0.3 ATR under yesterday's low."),
    "ins": ("Inside-day breakout", "Breakout", "trend", s_inside, "ml", "Yesterday was an inside day; today closes above the mother bar's high in an uptrend. Stop 0.3 ATR under yesterday's low."),
    "flag": ("Bull flag", "Breakout", "trend", s_flag, "ml", "A 12%+ pole, then a 5-day flag tighter than 2 ATR, then a close above the flag high, above the 50 SMA. Stop 0.3 ATR under the flag low."),
    "emax": ("EMA20/SMA50 cross", "Momentum", "trend", s_ema_cross, "ml", "20 EMA crosses above the 50 SMA while above the 200 SMA. Stop 2.5 ATR below."),
    "gold": ("Golden cross", "Momentum", "trend", s_golden, "ml", "50 SMA crosses above the 200 SMA. Stop 3 ATR below."),
    "macd": ("MACD cross > 0", "Momentum", "trend", s_macd, "ml", "MACD crosses above its signal line while above zero, in an uptrend. Stop 2.5 ATR below."),
    "st": ("Supertrend flip", "Momentum", "trend", s_supertrend, "ml", "Supertrend (10, 3) turns up while above the 200 SMA. Stop at the Supertrend line."),
    "adx": ("ADX trend dip-buy", "Momentum", "trend", s_adx, "ml", "ADX > 25 with +DI > -DI; price closes back above the 10 EMA after a dip, in an uptrend. Stop 0.3 ATR under the 10-day low."),
    "eng": ("Bullish engulfing @EMA", "Candles", "trend", s_engulf, "ml", "Bullish engulfing candle with the low within 1% of the 20 EMA, in an uptrend. Stop 0.3 ATR under the two-day low."),
    "ham": ("Hammer @MA", "Candles", "trend", s_hammer, "ml", "Hammer touching the 20 EMA or within 1% of the 50 SMA, in an uptrend. Stop 0.3 ATR under the low."),
    "pp": ("Pocket pivot", "Volume", "trend", s_pocket, "ml", "Up day on volume above the largest down-day volume of the last 10 days, above the 10 EMA, within 5% of the 50 SMA, in an uptrend. Stop 2 ATR below."),
    "gap": ("Earnings-style gap & go", "Volume", "trend", s_gap_go, "ml", "Gap up > 3% on volume >= 2.5x average, green close above the 50 SMA. Stop 0.3 ATR under the low."),
    "vcp": ("VCP tightening break", "Breakout", "trend", s_vcp, "ml", "Uptrend, within 8% of the 52-week high, last 10 days' range under 3.6 ATR; close above the 10-day high on volume >= 1.3x average. Stop 0.3 ATR under the 10-day low."),
    "rsl": ("RS leader dip-buy", "Momentum", "trend", s_rs_leader, "ml", "Beat Nifty by 15+ points over 3 months; closes back above the 10 EMA after a dip, in an uptrend. Stop 0.3 ATR under the 10-day low."),
    "kbo": ("R4 / 52-week breakout", "Your systems", "trend", k_breakout, "k", "Stage 2 (above a rising 150-day SMA), within 5% of the 52-week high, RS Rating >= 80, ATR 2.5-7%, no one-day gain > 15% in 20 sessions. Trigger: first close >= 1.01 x yearly Camarilla R4 after 15 sessions below it, or the first close at a new 52-week high in 20 sessions. Stop -10%."),
    "kpp": ("Pocket pivot R4", "Your systems", "trend", k_pp_r4, "k", "Liquidity rank 51-800, Stage 2, RS Rating >= 80, within 5% of the 52-week high, >= 5% above the 50 SMA, ATR 2.5-7%, no > 15% day in 20 sessions. Pocket-pivot day (up close on volume above the largest down-day volume of the prior 10), close in the upper half of the range, upper wick smaller than the body if the day touched R4, close within +-10% of yearly R4. Stop -10%."),
}
SIDS = list(STRATS)
EXITS = {   # id -> (name, max sessions, source)
    "trail3": ("3-ATR trailing stop", 120, "ml"),
    "ema20": ("Close under 20 EMA", 120, "ml"),
    "rr2_20": ("2R or 20 days", 20, "ml"),
    "rr3_40": ("3R or 40 days", 40, "ml"),
    "time5": ("5 days", 5, "ml"),
    "time10": ("10 days", 10, "ml"),
    "mr5": ("Close above 5 SMA", 10, "ml"),
    "pct10": ("+10% / -10% / 40 days", 40, "k"),
    "low20": ("Close under 20-day low (-10% stop)", 750, "k"),
    "sma200": ("Close under 200 SMA (-15% stop)", 750, "k"),
    "ppbook": ("Playbook: 1/4 at +15%, day-100 review, 200 SMA", 750, "k"),
}
EIDS = list(EXITS)
K_STOP = {"pct10": 0.10, "low20": 0.10, "sma200": 0.15, "ppbook": 0.10}
K_EXITS = ["pct10", "low20", "sma200", "ppbook"]
# the handbook systems featured on the page: (id, strategy, exit, entry, market gate, slots, label, handbook result)
SYSTEMS = [
    ("swing", "kbo", "pct10", "close", "breadth60", SLOTS_K, "+10% swing",
     "Handbook v2 (2012-2026): 14.0% CAGR, -22.1% max DD at breakout-day close; 4.5% at next-day close."),
    ("trend", "kbo", "low20", "close", "none", SLOTS_K, "Trend (20-day-low exit)",
     "Handbook v2: 21.9% CAGR, -31.5% max DD; next-day entry 16.1%."),
    ("leader", "kbo", "sma200", "close", "none", SLOTS_K, "Leader breakout (200-SMA exit)",
     "Handbook v2: 34.0% CAGR, -31.9% max DD, Sharpe 1.55 (15 slots, no breadth gate); next-day 28.5%."),
    ("ppr4", "kpp", "ppbook", "close", "none", SLOTS_K, "Pocket Pivot R4 playbook",
     "Pocket Pivot R4 handbook: 30.0% CAGR / -31.3% DD on the RS-ranked path with 1/4 booked at +15%."),
    ("mlvcp", "vcp", "rr3_40", "open", "nifty200", SLOTS_ML, "Market Lab's system: VCP, 3R / 40 days",
     "Market Lab's featured candidate (VCP, Nifty above its 200-DMA, 10 slots)."),
]
REGIMES = ["Strong", "Mixed", "Weak"]


def regime_of(b):
    return "Strong" if b >= 70 else "Mixed" if b >= 40 else "Weak"


# --------------------------------------------------------------------------- the trade simulator
def follow(F, ie, e, st, mode, first):
    """One long entered at price e on bar ie. `first` is the first bar checked for exits (ie for an entry at the
    open, ie + 1 for an entry at the close). Returns (exit bar, exit price, booked-quarter price or None,
    still open because the data ended)."""
    o, h, l, c, n = F["o"], F["h"], F["l"], F["c"], F["n"]
    maxd = EXITS[mode][1]
    end = min(n, first + maxd)
    r = e - st
    tgt = e + 2 * r if mode == "rr2_20" else e + 3 * r if mode == "rr3_40" else e * 1.10 if mode == "pct10" else None
    peak, book = e, None
    atr, ema20, sma5, sma50, sma200, ll20p = F["atr"], F["ema20"], F["sma5"], F["sma50"], F["sma200"], F["ll20p"]
    for j in range(first, end):
        if j > ie and o[j] <= st:
            return j, o[j], book, False                      # gapped through the stop
        if l[j] <= st:
            return j, st, book, False
        if tgt is not None and h[j] >= tgt:
            return j, (max(tgt, o[j]) if j > ie else tgt), book, False
        cj = c[j]
        if mode == "trail3":
            if cj > peak:
                peak = cj
            if peak >= e + r and st < e:
                st = e
            t = peak - 3 * atr[j]
            if t > st:
                st = t
        elif mode == "ema20":
            if j > ie and cj < ema20[j]:
                return j, cj, book, False
        elif mode == "mr5":
            if cj > sma5[j]:
                return j, cj, book, False
        elif mode == "low20":
            if cj < ll20p[j]:
                return j, cj, book, False
        elif mode == "sma200":
            if cj < sma200[j]:
                return j, cj, book, False
        elif mode == "ppbook":
            if book is None and h[j] >= e * 1.15:
                book = max(e * 1.15, o[j]) if j > ie else e * 1.15
            k = j - ie
            if k == 100 and (cj < sma50[j] or cj < e):
                return j, cj, book, False
            if k > 100 and cj < sma200[j]:
                return j, cj, book, False
    j = end - 1
    return j, c[j], book, (end == n and end - first < maxd)


TR_COLS = ["sid", "ex", "ent", "sym", "t_sig", "t_in", "t_out", "e", "px", "stop", "tgt", "gross", "days",
           "rank", "rsr", "breadth", "mkt_up", "rs63", "val_cr", "open", "atrp"]
G: dict = {}


def stock_job(j):
    """Everything for one stock: features, every rule's signals, trades under every exit, and the radar state
    at the last session. Uses the panels in G (shared with forked workers)."""
    traded = G["traded"][:, j]
    idx = np.flatnonzero(traded)
    if len(idx) < MIN_BARS or not G["elig"][idx, j].any():
        return None
    T = G["T"]
    o, h, l, c, v = (G[k][idx, j] for k in ("O", "H", "L", "C", "V"))
    n = len(idx)
    elig = G["elig"][idx, j]
    rank = G["rank"][idx, j]
    rsr = G["rsr"][idx, j]
    f = features(o, h, l, c, v, G["mkt_up"][idx], G["mroc63"][idx], rsr, rank)
    f["r4"], f["r3"] = yearly_camarilla(G["dates_np"][idx], h, l, c)
    ratio = c / shift(c, 1, c[0])
    bad = np.zeros(n, bool)
    for i in np.flatnonzero(np.abs(np.nan_to_num(f["chg"])) > 35):
        bad[i] = bd._snap(float(ratio[i])) is not None          # looks like an unadjusted split / bonus
    F = {k: np.asarray(f[k], float).tolist() for k in ("o", "h", "l", "c", "atr", "ema20", "sma5", "sma50", "sma200", "ll20p")}
    F["n"] = n
    breadth = G["breadth"][idx]
    med = G["med60"][idx, j] / 1e7
    rows, sigs = [], {}
    for si, sid in enumerate(SIDS):
        name, fam, kind, fn, src, _ = STRATS[sid]
        sig, stop = fn(f)
        sig = np.asarray(sig, bool) & elig
        stop = np.asarray(stop, float)
        sigs[sid] = (sig, stop)
        pts = np.flatnonzero(sig)
        if not len(pts):
            continue
        entries = ("open", "close") if src == "k" else ("open",)
        for ei, ex in enumerate(EIDS):
            if ex == "mr5" and kind != "mr":
                continue
            for ent in entries:
                busy = -1
                for i in pts:
                    if i >= n - 1:
                        continue                                    # fired at the last close: radar, not a trade
                    ie = i + 1 if ent == "open" else i
                    if ie <= busy:
                        continue
                    e = o[ie] if ent == "open" else c[i]
                    st = e * (1 - K_STOP[ex]) if ex in K_STOP else stop[i]
                    if not (np.isfinite(st) and np.isfinite(e)) or e <= 0:
                        continue
                    r = e - st
                    if r <= 0 or r / e > 0.25 or bad[max(0, i - 5):ie + 1].any():
                        continue
                    first = ie if ent == "open" else ie + 1
                    jx, px, book, still = follow(F, ie, e, st, ex, first)
                    if bad[ie:jx + 1].any():
                        continue
                    busy = jx
                    g = px / e - 1
                    if ex == "ppbook" and book is not None:
                        g = 0.25 * (book / e - 1) + 0.75 * g
                    tgt = e + 2 * r if ex == "rr2_20" else e + 3 * r if ex == "rr3_40" else e * 1.1 if ex == "pct10" else np.nan
                    rows.append((si, ei, 0 if ent == "open" else 1, j, idx[i], idx[ie], idx[jx], e, px, st, tgt, g, jx - ie + (1 if ent == "open" else 0),
                                 rank[i], rsr[i], breadth[i], float(f["mkt_up"][i]), f["rs63"][i], med[i],
                                 float(still and idx[-1] == T - 1), f["atrp"][i]))
    trades = np.array(rows, dtype=float) if rows else np.zeros((0, len(TR_COLS)))
    radar = None
    if idx[-1] == T - 1 and elig[-1]:
        radar = radar_state(f, n - 1, sigs, next_session_r4(G["dates_np"][idx], h, l, c, f["r4"][-1], G.get("next_year")))
    i = n - 1
    tech = {"uptrend": bool(f["uptrend"][i]), "rs63": r2(f["rs63"][i], 1), "atrp": r2(f["atrp"][i]),
            "from_high": r2((c[i] / f["h252i"][i] - 1) * 100, 1), "last": int(idx[-1])}
    return j, trades, radar, int(idx[0]), tech


def max_down_vol(f, i):
    """Largest volume on a down day among the last 10 sessions (what tomorrow's pocket pivot has to beat)."""
    cc, vv = f["c"], f["v"]
    return float(max([vv[k] for k in range(max(1, i - 9), i + 1) if cc[k] < cc[k - 1]], default=0.0))


def radar_state(f, i, sigs, r4n=None):
    """Setups ready (waiting for the trigger) and rules that fired at the latest close, for one stock.
    r4n: the yearly R4 in force at the next session (see next_session_r4); default the latest bar's own."""
    c, atr = f["c"][i], f["atr"][i]
    if r4n is None:
        r4n = f["r4"][i]
    out = {"ready": [], "fired": [], "close": r2(c), "atrp": r2(f["atrp"][i]), "rsr": r2(f["rsr"][i], 0),
           "rs63": r2(f["rs63"][i], 1), "from_high": r2((c / f["h252i"][i] - 1) * 100, 1), "uptrend": bool(f["uptrend"][i]),
           "r4": r2(r4n), "vavg": r2(f["vavg"][i], 0), "rank": r2(f["rank"][i], 0)}
    for sid, (sig, stop) in sigs.items():
        if sig[i] and np.isfinite(stop[i]) and stop[i] < c:
            out["fired"].append({"sid": sid, "entry": r2(c), "stop": r2(stop[i]), "risk": r2((c - stop[i]) / c * 100)})

    def ready(sid, trig, st, vol=None, note=""):
        if not (np.isfinite(trig) and np.isfinite(st)) or trig <= 0 or st >= trig:
            return
        dist = (trig / c - 1) * 100
        if dist < (-3 if vol else 0) or dist > 5 or sigs[sid][0][i]:
            return
        risk = (trig - st) / trig * 100
        if risk > 25:
            return
        out["ready"].append({"sid": sid, "trigger": r2(trig), "stop": r2(st), "dist": r2(dist), "risk": r2(risk),
                             "vol": r2(vol, 0) if vol else None, "note": note})

    h, l, v = f["h"], f["l"], f["v"]
    up = bool(f["uptrend"][i])
    vnext = float(np.nanmean(v[max(0, i - 49):i + 1]))            # tomorrow's 50-day average volume
    if up and np.isfinite(f["hh252"][i]) and c >= 0.92 * f["hh252"][i]:
        hh10, ll10 = float(h[i - 9:i + 1].max()), float(l[i - 9:i + 1].min())
        if hh10 - ll10 < 3.6 * atr:
            ready("vcp", hh10 + 0.05, ll10 - 0.3 * atr, 1.3 * vnext, "close above the 10-day high on 1.3x volume")
    if up:
        ready("bo20", float(h[max(0, i - 19):i + 1].max()) + 0.05, float(h[max(0, i - 19):i + 1].max()) - 2 * atr, None, "close above the 20-day high")
        ready("bo55", float(h[max(0, i - 54):i + 1].max()) + 0.05, float(h[max(0, i - 54):i + 1].max()) - 2.5 * atr, None, "close above the 55-day high")
        if f["nr7"][i]:
            ready("nr7", h[i] + 0.05, l[i] - 0.3 * atr, None, "close above today's high (NR7 day)")
        if f["inside"][i]:
            ready("ins", h[i - 1] + 0.05, l[i] - 0.3 * atr, None, "close above the mother bar's high")
        if c > f["ema10"][i] and l[i] <= f["sma50"][i] * 1.05:
            ready("pp", c + 0.05, c + 0.05 - 2 * atr, max_down_vol(f, i), "an up day on volume above the biggest down-day volume of 10 days")
    hi = float(h[max(0, i - 251):i + 1].max())
    ready("hi52", hi + 0.05, hi - 2.5 * atr, 1.5 * vnext, "close above the 52-week high on 1.5x volume")
    if c > f["sma50"][i] and i >= 15:
        pole = (c / f["c"][i - 10] - 1) * 100 if f["c"][i - 10] > 0 else 0
        fh, fl = float(h[i - 4:i + 1].max()), float(l[i - 4:i + 1].min())
        if pole > 12 and fh - fl < 2 * atr:
            ready("flag", fh + 0.05, fl - 0.3 * atr, None, "close above the flag high")
    if np.isfinite(f["bbw_min"][i]) and f["bbw"][i] <= f["bbw_min"][i] * 1.1 and c > f["sma200"][i]:
        ready("sqz", f["bbu"][i], f["sma20"][i] - 0.5 * atr, None, "close above the upper Bollinger band")
    gates = bool(k_gates(f)[i])
    if gates:
        trig = []
        lvl = 1.01 * r4n
        if np.isfinite(lvl) and float(np.max(f["c"][i - 14:i + 1])) < lvl:
            trig.append(lvl)
        if not (f["c"][i - 19:i + 1] > f["hh252"][i - 19:i + 1]).any():
            trig.append(hi + 0.05)
        if trig:
            t = min(trig)
            via_r4 = np.isfinite(lvl) and abs(t - lvl) < 1e-9
            ready("kbo", t, t * 0.9, None, "close >= 1.01 x yearly R4" if via_r4 else "first close at a new 52-week high")
        if (np.nan_to_num(f["rank"][i]) >= 51) and c >= 1.05 * f["sma50"][i] and np.isfinite(r4n) and abs(c / r4n - 1) <= 0.10:
            ready("kpp", c + 0.05, (c + 0.05) * 0.9, max_down_vol(f, i),
                  "a pocket-pivot day: up close in the upper half of the range, volume above the biggest down-day volume of 10 days")
    return out


# --------------------------------------------------------------------------- panels, universe, market
def build_panels(df, tv, ref, istore, start):
    """Wide date x stock arrays, the point-in-time universe, RS Rating, Nifty regime, breadth and the
    equal-weight universe index. Fills the module-level G used by stock_job."""
    eq = ref["equity"]
    tv_type = dict(zip(tv["tv"], tv["tv_type"])) if tv is not None and "tv_type" in tv.columns else {}
    last_isin = df.groupby("symbol")["isin"].agg(lambda s: next((x for x in s[::-1] if x), ""))
    ser_any = df.groupby("symbol")["series"].agg(lambda s: bool(set(s) & MAIN_SERIES))
    keep = []
    for sym in last_isin.index:
        if re.search(r"-RE\d*$", sym) or str(last_isin[sym]).startswith("INF") or tv_type.get(fnd.tv_key(sym)) == "fund":
            continue                                   # rights entitlements, ETFs and funds
        if ser_any[sym]:
            keep.append(sym)
    df = df[df["symbol"].isin(set(keep)) & df["series"].isin(MAIN_SERIES | {"BZ"})]
    syms = sorted(df["symbol"].unique())
    dates = pd.DatetimeIndex(sorted(df["date"].unique()))
    T, N = len(dates), len(syms)

    def wide(col, dtype=float):
        return df.pivot(index="date", columns="symbol", values=col).reindex(index=dates, columns=syms).to_numpy(dtype=dtype)

    O, H, L, C, V, VAL = (wide(k) for k in ("open", "high", "low", "close", "volume", "value"))
    SER = df.pivot(index="date", columns="symbol", values="series").reindex(index=dates, columns=syms).to_numpy(dtype=object)
    traded = np.isfinite(C) & (np.nan_to_num(V) > 0) & np.isfinite(O) & np.isfinite(H) & np.isfinite(L)
    Cf = pd.DataFrame(np.where(traded, C, np.nan)).ffill().to_numpy()
    nbars = np.cumsum(traded, axis=0)
    med60 = pd.DataFrame(np.where(traded, VAL, np.nan)).rolling(60, min_periods=40).median().to_numpy()
    cand = traded & np.isin(SER, list(MAIN_SERIES)) & (np.nan_to_num(C) >= MIN_PRICE) & (nbars >= MIN_BARS) & np.isfinite(med60)
    score = np.where(cand, med60, -np.inf)
    order = np.argsort(-score, axis=1, kind="stable")
    ranks = np.empty((T, N))
    ranks[np.arange(T)[:, None], order] = np.arange(1, N + 1)[None, :]
    elig = cand & (ranks <= TOP_N)
    rank = np.where(elig, ranks, np.nan)

    # RS Rating, exactly as the Sector Rotation page computes it (percentile 1-99 vs main-board stocks)
    num, den = np.zeros_like(Cf), np.zeros_like(Cf)
    for k, w in [(63, 0.4), (126, 0.2), (189, 0.2), (252, 0.2)]:
        leg = Cf / shift_rows(Cf, k)
        ok = np.isfinite(leg) & (nbars > k)
        num += np.where(ok, w * leg, 0)
        den += np.where(ok, w, 0)
    sc = np.where(den >= 0.4 - 1e-9, num / np.where(den > 0, den, 1), np.nan)
    rsr = np.full_like(sc, np.nan)
    for t in range(T):
        ref_t = sc[t][np.isfinite(sc[t])]
        if len(ref_t) < 50:
            continue
        ref_t = np.sort(ref_t)
        fin = np.isfinite(sc[t])
        pct = np.searchsorted(ref_t, sc[t, fin], side="right") / len(ref_t)
        rsr[t, fin] = np.clip(np.floor(pct * 98.999) + 1, 1, 99)

    # Nifty 50 (index store) -> market filter and Market Lab's relative strength
    ix = istore.load(start)
    nifty = ix[ix["code"] == ni.index_code("Nifty 50")].drop_duplicates("date").set_index("date")["close"] if len(ix) else pd.Series(dtype=float)
    n50 = nifty.reindex(dates).ffill().to_numpy(dtype=float)
    n_sma200 = pd.Series(n50).rolling(200).mean().to_numpy()
    mkt_up = np.nan_to_num(n50) > np.nan_to_num(n_sma200, nan=np.inf)
    mroc63 = pd.Series(n50).pct_change(63).to_numpy() * 100

    # breadth: % of the universe above its 50-day SMA (handbook "market condition")
    sma50 = pd.DataFrame(np.where(traded, C, np.nan)).rolling(50, min_periods=40).mean().to_numpy()
    above = elig & (np.nan_to_num(C) > np.nan_to_num(sma50, nan=np.inf))
    cnt = elig.sum(axis=1)
    breadth = np.where(cnt > 0, above.sum(axis=1) / np.maximum(cnt, 1) * 100, np.nan)

    # equal-weight universe index (same universe, daily rebalanced; |r| < 35% like Market Lab)
    ret = Cf / shift_rows(Cf, 1) - 1
    prev_elig = shift_rows(elig.astype(float), 1) > 0
    rr = np.where(prev_elig & traded & (np.abs(ret) < 0.35), ret, np.nan)
    ew = np.cumprod(1 + np.nan_to_num(np.nanmean(rr, axis=1)))

    G.update(T=T, N=N, dates=dates, dates_np=dates.values, syms=syms, O=O, H=H, L=L, C=C, V=V, Cf=Cf, traded=traded,
             elig=elig, rank=rank, rsr=rsr, med60=med60, mkt_up=mkt_up, mroc63=mroc63, n50=n50, n_sma200=n_sma200,
             breadth=breadth, ew=ew)
    log(f"panels: {N} main-board symbols x {T} sessions {dates[0].date()} .. {dates[-1].date()}; "
        f"universe {int(elig[-1].sum())} today, {int(elig.any(axis=0).sum())} ever")


def shift_rows(a, k):
    out = np.full_like(a, np.nan, dtype=float)
    if k < len(a):
        out[k:] = a[:-k]
    return out


def run_jobs(procs):
    cols = [j for j in range(G["N"]) if G["elig"][:, j].any()]
    out = []
    t0 = time.time()
    if procs > 1 and "fork" in mp.get_all_start_methods():
        with mp.get_context("fork").Pool(procs) as pool:
            for k, res in enumerate(pool.imap_unordered(stock_job, cols, chunksize=8)):
                if res is not None:
                    out.append(res)
                if k % 300 == 0:
                    log(f"  {k}/{len(cols)} stocks ({time.time() - t0:.0f}s)")
        out.sort(key=lambda res: res[0])    # workers finish in any order: put the stocks back in theirs, so every run
                                            # (and the one-process path below) gives the same trades, ties and numbers
    else:                                   # Windows (run_local.bat): one process, same result
        for k, j in enumerate(cols):
            res = stock_job(j)
            if res is not None:
                out.append(res)
            if k % 300 == 0:
                log(f"  {k}/{len(cols)} stocks ({time.time() - t0:.0f}s)")
    return out


# --------------------------------------------------------------------------- statistics
def trade_frame(results, t_test, cut):
    tr = pd.DataFrame(np.concatenate([r[1] for r in results if len(r[1])]), columns=TR_COLS)
    for k in ("sid", "ex", "ent", "sym", "t_sig", "t_in", "t_out", "days"):
        tr[k] = tr[k].astype(np.int32)
    tr = tr[tr["t_sig"] >= t_test].reset_index(drop=True)
    tr["cost"] = np.where(np.nan_to_num(tr["rank"], nan=TOP_N) <= LIQ_COST_RANK, COST, COST_ILLIQ)
    tr["net"] = tr["gross"] - tr["cost"]
    tr["R"] = tr["net"] * tr["e"] / (tr["e"] - tr["stop"])
    ew = G["ew"]
    base = (tr["t_in"] - (tr["ent"] == 0)).clip(lower=0).to_numpy()
    tr["bench"] = ew[tr["t_out"].to_numpy()] / ew[base] - 1
    tr["excess"] = tr["gross"] - tr["bench"]
    tr["yr"] = G["dates"][tr["t_in"].to_numpy()].year
    tr["oos"] = tr["t_in"] >= cut
    tr["reg"] = pd.cut(tr["breadth"], [-1, 40, 70, 101], right=False, labels=["Weak", "Mixed", "Strong"]).astype(str)
    return tr


def stats_table(tr):
    out = {}
    pct = lambda s: round(float(s.mean() * 100), 2) if len(s) else None
    for (si, ei, en), g in tr.groupby(["sid", "ex", "ent"], sort=False):
        wins, losses = g.loc[g["net"] > 0, "net"], g.loc[g["net"] <= 0, "net"]
        isg, oos = g[~g["oos"]], g[g["oos"]]
        rec = {"n": int(len(g)), "win": round(float((g["net"] > 0).mean() * 100), 1), "net": pct(g["net"]),
               "R": round(float(g["R"].mean()), 3), "days": round(float(g["days"].mean()), 1), "exc": pct(g["excess"]),
               "aw": pct(wins), "al": pct(losses), "is_n": int(len(isg)), "is_net": pct(isg["net"]), "is_exc": pct(isg["excess"]),
               "oos_n": int(len(oos)), "oos_net": pct(oos["net"]), "oos_exc": pct(oos["excess"]), "open": int(g["open"].sum()),
               "yrs": {int(y): pct(s) for y, s in g.groupby("yr")["net"]},
               "reg": {k: [int(len(s)), pct(s)] for k, s in g.groupby("reg")["net"]},
               "mkt": {("up" if k else "down"): [int(len(s)), pct(s)] for k, s in g.groupby(g["mkt_up"] > 0)["net"]}}
        rec["exc20"] = round(rec["exc"] / rec["days"] * 20, 2) if rec["exc"] is not None and rec["days"] else None
        rec["oos_exc20"] = round(rec["oos_exc"] / float(oos["days"].mean()) * 20, 2) if rec["oos_exc"] is not None and len(oos) else None
        rec["yrs_pos"] = sum(1 for v in rec["yrs"].values() if v is not None and v > 0)
        rec["working"] = bool(rec["n"] >= 30 and (rec["exc"] or 0) >= 0.25 and (rec["oos_exc"] or -1) > 0 and (rec["net"] or 0) > 0)
        out[f"{SIDS[si]}|{EIDS[ei]}|{'open' if en == 0 else 'close'}"] = rec
    return out


def best_exits(stats):
    """Best exit per rule and entry = the most excess return over the equal-weight universe per 20 sessions held
    (time-normalised, so a 750-day exit is not favoured just because each trade is longer; trade-level, so it does
    not hang on one portfolio path); among exits with >= 30 trades."""
    best = {}
    for sid in SIDS:
        for ent in ("open", "close"):
            cand = [(k.split("|")[1], v) for k, v in stats.items() if k.startswith(sid + "|") and k.endswith("|" + ent)]
            if not cand:
                continue
            big = [c for c in cand if c[1]["n"] >= 30] or cand
            score = lambda c: (c[1]["exc20"] if c[1]["exc20"] is not None else -999,
                               (c[1].get("pf") or {}).get("cagr") if (c[1].get("pf") or {}).get("cagr") is not None else -999)
            ex, _ = max(big, key=score)
            best.setdefault(sid, {})[ent] = ex
    return best


# --------------------------------------------------------------------------- model portfolios
def simulate(sub, slots, gate, t_test):
    """Rs 10 lakh, at most `slots` equal positions, signals taken by RS Rating when a slot is free, marked to
    market on closing prices, costs on every round trip (Market Lab's swing_pf, made point in time)."""
    T, Cf = G["T"], G["Cf"]
    if gate == "nifty200":
        sub = sub[G["mkt_up"][sub["t_sig"].to_numpy()]]
    elif gate == "breadth60":
        sub = sub[np.nan_to_num(G["breadth"][sub["t_sig"].to_numpy()]) >= 60]
    sub = sub.sort_values(["t_in", "rsr"], ascending=[True, False])
    cols = ["sym", "t_in", "t_out", "e", "gross", "cost", "stop", "tgt", "sid", "ex", "ent", "open"]
    by_in: dict = {}
    for row in sub[cols].itertuples(index=False):
        by_in.setdefault(int(row.t_in), []).append(row)
    cash, pos, log = float(CAPITAL), {}, []
    eq = np.full(T, np.nan)
    inv = np.zeros(T)
    prev = float(CAPITAL)

    def close(sym, t):
        nonlocal cash
        p = pos.pop(sym)
        px = p["e"] * (1 + p["gross"])
        cash += p["sh"] * px - p["sh"] * p["e"] * p["cost"]
        log.append({**p, "t_x": t, "pnl": p["sh"] * (px - p["e"]) - p["sh"] * p["e"] * p["cost"]})

    for t in range(t_test, T):
        for s in [s for s, p in pos.items() if p["t_out"] <= t and p["t_in"] < t and not p["live"]]:
            close(s, t)
        for row in by_in.get(t, ()):
            if len(pos) >= slots or row.sym in pos:
                continue
            alloc = min(prev / slots, cash)
            sh = math.floor(alloc / row.e)
            if sh <= 0:
                continue
            cash -= sh * row.e
            pos[row.sym] = {"sym": int(row.sym), "sh": sh, "e": float(row.e), "t_in": t, "t_out": int(row.t_out),
                            "gross": float(row.gross), "cost": float(row.cost), "stop": float(row.stop),
                            "tgt": float(row.tgt), "live": bool(row.open)}
            if row.t_out <= t and not row.open:
                close(row.sym, t)
        val = 0.0
        for s, p in pos.items():
            c = Cf[t, s]
            val += p["sh"] * (c if np.isfinite(c) else p["e"])
        eq[t] = cash + val
        inv[t] = val / eq[t] if eq[t] > 0 else 0
        prev = eq[t]
    return eq, inv, pos, log


def metrics(eq, t0):
    e = eq[t0:]
    d = G["dates"][t0:]
    ok = np.isfinite(e)
    e, d = e[ok], d[ok]
    if len(e) < 20:
        return None
    yrs = (d[-1] - d[0]).days / 365.25
    r = np.diff(e) / e[:-1]
    dd = float((e / np.maximum.accumulate(e) - 1).min() * 100)
    s = pd.Series(e, index=d)
    by = s.groupby(s.index.year).last()
    prev = s.iloc[0]
    years = {}
    for y, v in by.items():
        years[int(y)] = round(float((v / prev - 1) * 100), 1)
        prev = v
    return {"cagr": round(float(((e[-1] / e[0]) ** (1 / yrs) - 1) * 100), 1) if yrs > 0.2 else None,
            "dd": round(dd, 1), "sharpe": round(float(r.mean() / r.std() * np.sqrt(252)), 2) if r.std() > 0 else 0.0,
            "total": round(float((e[-1] / e[0] - 1) * 100), 1), "years": years}


def weekly(eq, t0):
    d = G["dates"]
    wk = pd.Series(np.arange(t0, G["T"]), index=d[t0:]).groupby(d[t0:].to_period("W")).last().to_numpy()
    base = eq[t0]
    return [[int(t), round(float(eq[t] / base * 100), 2)] for t in wk if np.isfinite(eq[t])]


def run_sim(tr, sid, ex, ent, gate, slots, t_test, curve=True):
    si, ei, en = SIDS.index(sid), EIDS.index(ex), 0 if ent == "open" else 1
    sub = tr[(tr["sid"] == si) & (tr["ex"] == ei) & (tr["ent"] == en)]
    eq, inv, pos, log = simulate(sub, slots, gate, t_test)
    m = metrics(eq, t_test)
    if m is None:
        return None, pos, log
    m["exposure"] = round(float(np.nanmean(inv[t_test:]) * 100), 1)
    m["trades"] = len(log) + len(pos)
    m["win"] = round(float(np.mean([x["pnl"] > 0 for x in log]) * 100), 1) if log else None
    if curve:
        m["curve"] = weekly(eq, t_test)
    return m, pos, log


# --------------------------------------------------------------------------- which stocks it works in
def profile(sub, sector_of):
    v = sub.copy()
    v["sector"] = [sector_of.get(int(s)) or "Other" for s in v["sym"]]
    v["size"] = pd.cut(v["rank"], [0, 100, 300, TOP_N + 1], labels=["Top 100 by turnover", "Rank 101-300", "Rank 301-800"]).astype(str)
    v["liq"] = pd.cut(v["val_cr"], [0, 10, 30, 100, 1e9], labels=["Turnover < Rs 10 cr/day", "Rs 10-30 cr/day", "Rs 30-100 cr/day", "Rs 100 cr+/day"]).astype(str)
    v["vol"] = pd.cut(v["atrp"], [0, 2.5, 4, 7, 100], labels=["Calm (ATR < 2.5%)", "ATR 2.5-4%", "ATR 4-7%", "Wild (ATR > 7%)"]).astype(str)
    v["rsb"] = pd.cut(v["rsr"], [0, 50, 80, 90, 100], labels=["RS Rating < 50", "RS 50-79", "RS 80-89", "RS 90-99 (leaders)"]).astype(str)
    v["regb"] = v["reg"].map({"Strong": "Strong market (breadth >= 70%)", "Mixed": "Mixed (40-70%)", "Weak": "Weak (< 40%)"})
    v["nif"] = np.where(v["mkt_up"] > 0, "Nifty above 200-DMA", "Nifty below 200-DMA")
    out = {}
    for col, title, mn in (("regb", "Market condition at the signal", 15), ("nif", "Nifty trend", 15), ("rsb", "RS Rating", 20),
                           ("size", "Liquidity rank", 20), ("liq", "Turnover", 20), ("vol", "Daily swing (ATR %)", 20), ("sector", "Sector", 15)):
        g = v.groupby(col, observed=True)["net"].agg(["size", "mean", lambda x: (x > 0).mean() * 100])
        g.columns = ["n", "avg", "win"]
        g = g[(g["n"] >= mn) & (g.index != "nan")].sort_values("avg", ascending=False)
        out[title] = [{"k": str(k), "n": int(r.n), "avg": round(float(r.avg * 100), 2), "win": round(float(r.win), 1)} for k, r in g.iterrows()]
    s = v.groupby("sym")["net"].agg(["size", "mean", "sum", lambda x: (x > 0).mean() * 100])
    s.columns = ["n", "avg", "tot", "win"]
    s = s[s["n"] >= 3].sort_values("avg", ascending=False).head(30)
    best = [{"sym": G["syms"][int(k)], "n": int(r.n), "avg": round(float(r.avg * 100), 2), "tot": round(float(r.tot * 100), 1),
             "win": round(float(r.win), 1), "sector": sector_of.get(int(k)) or ""} for k, r in s.iterrows()]
    return out, best


# --------------------------------------------------------------------------- research note (TradingView fundamentals)
R_FIELDS = ["name", "description", "type", "sector", "industry", "close", "market_cap_basic", "price_earnings_ttm", "price_book_fq",
            "price_sales_current", "return_on_equity_fq", "return_on_capital_employed_fy", "debt_to_equity_fq", "net_margin_ttm",
            "operating_margin_ttm", "total_revenue_ttm", "net_income_ttm", "total_revenue_yoy_growth_ttm", "net_income_yoy_growth_ttm",
            "earnings_per_share_diluted_ttm", "dividends_yield_current", "free_cash_flow_ttm", "number_of_employees",
            "piotroski_f_score_fy", "earnings_release_next_date", "fiscal_period_end_current", "total_revenue_fq_h",
            "net_income_fq_h", "ebitda_fq_h", "earnings_per_share_diluted_fq_h", "total_debt_fq", "cash_n_short_term_invest_fq",
            "current_ratio_fq", "float_shares_percent_current", "beta_1_year", "Perf.3M", "Perf.Y"]


def tv_post(session, url, payload):
    headers = {"Content-Type": "application/json", "Origin": "https://in.tradingview.com", "Referer": "https://in.tradingview.com/"}
    r = session.post(url, json=payload, headers=headers, timeout=90)
    r.raise_for_status()
    return r.json().get("data") or []


def fetch_research(session) -> dict | None:
    payload = {"filter": [{"left": "exchange", "operation": "equal", "right": "NSE"}, {"left": "type", "operation": "equal", "right": "stock"}],
               "options": {"lang": "en"}, "markets": ["india"], "symbols": {"query": {"types": []}, "tickers": []},
               "columns": R_FIELDS, "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"}, "range": [0, 10000]}
    try:
        data = tv_post(session, fnd.TV_SCAN_URL, payload)
    except Exception as exc:
        log(f"TradingView fundamentals unavailable ({exc}); research notes skipped this run")
        return None
    out = {}
    for it in data:
        d = it.get("d") or []
        out[str(it.get("s", "")).split(":", 1)[-1]] = {k: (d[i] if i < len(d) else None) for i, k in enumerate(R_FIELDS)}
    log(f"TradingView fundamentals: {len(out)} NSE stocks")
    return out or None


def fetch_macro(session) -> dict:
    url = fnd.TV_SCAN_URL.rsplit("/", 2)[0] + "/global/scan"
    payload = {"symbols": {"tickers": list(IND.MACRO_TICKERS.values()), "query": {"types": []}}, "columns": ["close", "Perf.3M", "description"]}
    try:
        data = tv_post(session, url, payload)
    except Exception as exc:
        log(f"macro readings unavailable ({exc})")
        return {}
    by = {it.get("s"): it.get("d") or [] for it in data}
    out = {}
    for k, tk in IND.MACRO_TICKERS.items():
        d = by.get(tk)
        if d and d[0] is not None:
            out[k] = {"now": r2(d[0]), "chg3m": r2(d[1], 1), "name": d[2] if len(d) > 2 else tk}
    return out


def _num(x):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _lin(v, a, b):
    if v is None:
        return None
    return round(min(10.0, max(0.0, (v - a) / (b - a) * 10)), 1)


def research_notes(syms_proc, tvr: dict, macro: dict, tech: dict, nifty3m):
    """One plain-language note per stock, built only from numbers (Market Lab's lab/research.py rules, on
    TradingView's fundamentals instead of NSE's filings API)."""
    rows = {}
    for k, v in tvr.items():
        rows[k] = v
    by_ind: dict = {}
    for k, v in rows.items():
        by_ind.setdefault(v.get("industry") or "", []).append(k)
    med = {}
    for ind, ks in by_ind.items():
        pes = [_num(rows[k]["price_earnings_ttm"]) for k in ks]
        pes = [p for p in pes if p and 0 < p < 300]
        nms = [_num(rows[k]["net_margin_ttm"]) for k in ks]
        nms = [x for x in nms if x is not None and -50 < x < 80]
        p3 = [_num(rows[k]["Perf.3M"]) for k in ks]
        p3 = [x for x in p3 if x is not None and -90 < x < 500]
        med[ind] = {"pe": float(np.median(pes)) if len(pes) >= 3 else None, "nm": float(np.median(nms)) if len(nms) >= 3 else None,
                    "p3": float(np.median(p3)) if len(p3) >= 3 else None, "n": len(ks)}
    notes = {}
    for sym in syms_proc:
        tk = fnd.tv_key(sym)
        q = rows.get(tk)
        if q is None:
            continue
        try:
            notes[sym] = one_note(sym, q, rows, by_ind, med, macro, tech.get(sym, {}), nifty3m)
        except Exception as exc:   # one odd row must not stop the build
            log(f"research note {sym}: {exc}")
    return notes


def one_note(sym, q, rows, by_ind, med, macro, tech, nifty3m):
    ind, sec = q.get("industry") or "", q.get("sector") or ""
    what, drivers = IND.lookup(ind, sec)
    mcap_cr = (_num(q.get("market_cap_basic")) or 0) / 1e7
    fs = sec == "Finance"
    cr = lambda x: None if _num(x) is None else _num(x) / 1e7
    rev = [cr(x) for x in (q.get("total_revenue_fq_h") or [])[:8]][::-1]
    pat = [cr(x) for x in (q.get("net_income_fq_h") or [])[:8]][::-1]
    ebd = [cr(x) for x in (q.get("ebitda_fq_h") or [])[:8]][::-1]
    eps = [_num(x) for x in (q.get("earnings_per_share_diluted_fq_h") or [])[:8]][::-1]
    n_q = max(len(rev), len(pat))
    labels = []
    fpe = _num(q.get("fiscal_period_end_current"))
    if fpe and n_q:
        end = pd.Timestamp(int(fpe), unit="s")
        for k in range(n_q - 1, -1, -1):
            labels.append((end - pd.DateOffset(months=3 * k)).strftime("%b %y"))
    results = [{"q": labels[i] if i < len(labels) else "", "rev": r2(rev[i] if i < len(rev) else None, 1),
                "pat": r2(pat[i] if i < len(pat) else None, 1), "ebitda": r2(ebd[i] if i < len(ebd) else None, 1),
                "eps": r2(eps[i] if i < len(eps) else None)} for i in range(n_q)]
    full = lambda a: [x for x in a if x is not None]
    ttm_inc = sum(rev[-4:]) if len(full(rev[-4:])) == 4 else cr(q.get("total_revenue_ttm"))
    ttm_pat = sum(pat[-4:]) if len(full(pat[-4:])) == 4 else cr(q.get("net_income_ttm"))
    prev_inc = sum(rev[-8:-4]) if len(rev) >= 8 and len(full(rev[-8:-4])) == 4 else None
    prev_pat = sum(pat[-8:-4]) if len(pat) >= 8 and len(full(pat[-8:-4])) == 4 else None
    g_inc = (ttm_inc / prev_inc - 1) * 100 if ttm_inc is not None and prev_inc and prev_inc > 0 else _num(q.get("total_revenue_yoy_growth_ttm"))
    g_pat = (ttm_pat / prev_pat - 1) * 100 if ttm_pat is not None and prev_pat and prev_pat > 0 else None
    q_yoy = (pat[-1] / pat[-5] - 1) * 100 if len(pat) >= 5 and pat[-1] is not None and pat[-5] and pat[-5] > 0 else None
    margin = ttm_pat / ttm_inc * 100 if ttm_inc and ttm_pat is not None and ttm_inc > 0 else _num(q.get("net_margin_ttm"))
    m_ind = med.get(ind, {})
    norm = m_ind.get("nm") if m_ind.get("nm") and m_ind["nm"] > 0 else 8.0
    pq = [x for x in pat if x is not None]
    profit_q = sum(1 for x in pq if x > 0)
    pe = _num(q.get("price_earnings_ttm"))
    pe = pe if pe and pe > 0 else None
    spe = m_ind.get("pe")
    de = _num(q.get("debt_to_equity_fq"))
    roe, roce = _num(q.get("return_on_equity_fq")), _num(q.get("return_on_capital_employed_fy"))
    p3, p3_ind = _num(q.get("Perf.3M")), m_ind.get("p3")
    rel = (p3_ind - nifty3m) if p3_ind is not None and nifty3m is not None else None

    # peers: the biggest companies in the same TradingView industry
    peers = []
    for k in sorted(by_ind.get(ind, []), key=lambda k: -(_num(rows[k].get("market_cap_basic")) or 0)):
        if k == fnd.tv_key(sym) or len(peers) >= 6:
            continue
        r = rows[k]
        peers.append({"sym": k, "name": (r.get("description") or k)[:30], "mcap": round((_num(r.get("market_cap_basic")) or 0) / 1e7),
                      "pe": r2(r.get("price_earnings_ttm"), 1), "ret1y": r2(r.get("Perf.Y"), 1)})

    # economy: which way each driver is pushing now (3-month moves of crude, rupee, copper, S&P 500, yields, gold)
    econ, tail = [], 0.0
    for fac, eff, why in drivers:
        rd = macro.get(fac)
        push = None
        if rd and rd.get("chg3m") is not None and eff != 0:
            ch = rd["chg3m"]
            thr = 1.5 if fac == "inr" else 4 if fac == "rates" else 3
            if abs(ch) >= thr:
                push = eff * (1 if ch > 0 else -1) * (-1 if fac == "rates" else 1)   # rates: +1 effect = gains when rates FALL
                tail += push
        elif rd and rd.get("chg3m") is not None and eff == 0 and abs(rd["chg3m"]) >= 10:
            push, tail = 0, tail - 0.5
        econ.append({"f": fac, "name": IND.FACTOR_NAMES.get(fac, fac), "eff": eff, "why": why,
                     "chg3m": rd.get("chg3m") if rd else None, "push": push})

    # scores 0-10 and the overall score out of 100
    sc = {}
    size = _lin(math.log10(max(mcap_cr, 1)), 2.5, 5.3)
    cons = profit_q / len(pq) * 10 if pq else None
    parts = [x for x in (size, cons) if x is not None]
    sc["Business"] = round(float(np.mean(parts)), 1) if parts else None
    parts = [x for x in (_lin(g_inc, -10, 25), _lin(g_pat, -20, 40), _lin(q_yoy, -30, 50)) if x is not None]
    sc["Growth"] = round(float(np.mean(parts)), 1) if parts else None
    sc["Profitability"] = _lin(margin / norm if margin is not None else None, 0, 2)
    if fs:
        sc["Financial health"] = round(cons, 1) if cons is not None else None
    else:
        de_s = None if de is None else (10 if de < .3 else 8 if de < .6 else 6 if de < 1 else 3.5 if de < 2 else 1)
        parts = [x for x in (de_s, cons) if x is not None]
        sc["Financial health"] = round(float(np.mean(parts)), 1) if parts else None
    if pe and spe:
        rr = pe / spe
        val = 9 if rr <= .7 else 7.5 if rr <= .9 else 6 if rr <= 1.1 else 4.5 if rr <= 1.4 else 3 if rr <= 2 else 1.5
        if g_pat is not None and g_pat > 25 and rr < 1.6:
            val = min(10, val + 1.5)
        sc["Valuation"] = val
    else:
        sc["Valuation"] = 2 if ttm_pat is not None and ttm_pat <= 0 else None
    indv = _lin(rel, -10, 10)
    sc["Industry & economy"] = round(min(10, max(0, (indv if indv is not None else 5) + tail * 1.5)), 1)
    if tech:
        mom = (4 if tech.get("uptrend") else 0) + (_lin(tech.get("from_high"), -30, 0) or 0) * .3 + (3 if (tech.get("rs63") or 0) > 0 else 0)
        sc["Momentum"] = round(min(10, max(0, mom)), 1)
    W = {"Business": 15, "Growth": 20, "Profitability": 15, "Financial health": 15, "Valuation": 15, "Industry & economy": 10, "Momentum": 10}
    have = {k: v for k, v in sc.items() if v is not None}
    total = round(sum(have[k] * W[k] for k in have) / sum(W[k] for k in have) * 10) if have else None
    grade = None if total is None else ("Strong" if total >= 75 else "Good" if total >= 62 else "Average" if total >= 48 else "Weak" if total >= 35 else "Poor")

    # strengths / weaknesses / opportunities / threats, each from a number
    S_, W_, O_, T_ = [], [], [], []
    if g_pat is not None and g_pat > 20: S_.append(f"Profit is growing fast: up {g_pat:.0f}% on the year before (last 4 quarters vs the 4 before).")
    if g_inc is not None and g_inc > 15: S_.append(f"Sales are growing: up {g_inc:.0f}% on a year earlier.")
    if margin is not None and margin >= norm: S_.append(f"Keeps a healthy share of sales as profit ({margin:.1f}%; the middle company in its industry keeps ~{norm:.0f}%).")
    if pq and profit_q == len(pq) and len(pq) >= 6: S_.append(f"Made a profit in every one of the last {len(pq)} quarters.")
    if not fs and de is not None and de < .3: S_.append(f"Very little debt (debt {de:.2f}x its own capital).")
    if roe is not None and roe >= 18: S_.append(f"High return on its own capital (ROE {roe:.0f}%).")
    if peers and mcap_cr and all(mcap_cr >= p["mcap"] for p in peers): S_.append("The biggest company in its industry on the market.")
    if tech.get("rs63") is not None and tech["rs63"] > 10: S_.append(f"The share has beaten Nifty by {tech['rs63']:.0f} points over 3 months.")
    if margin is not None and margin < norm / 2 and margin >= 0: W_.append(f"Thin profit margin ({margin:.1f}% of sales), so small cost changes hurt.")
    if g_pat is not None and g_pat < -10: W_.append(f"Profit fell {abs(g_pat):.0f}% against a year earlier.")
    if g_inc is not None and g_inc < -5: W_.append(f"Sales shrank {abs(g_inc):.0f}% against a year earlier.")
    if pq and profit_q < len(pq): W_.append(f"Made a loss in {len(pq) - profit_q} of the last {len(pq)} quarters.")
    if not fs and de is not None and de > 1.5: W_.append(f"Carries a lot of debt (debt {de:.1f}x its own capital).")
    if pe and spe and pe > 1.5 * spe: W_.append(f"Expensive: {pe:.0f}x its yearly profit against ~{spe:.0f}x for its industry.")
    if rel is not None and rel > 3: O_.append(f"Its industry ({ind}) has beaten Nifty by {rel:.0f} points over 3 months: money is flowing in.")
    for e in econ:
        if e["push"] == 1: O_.append(f"{e['name']} is moving in its favour ({e['why']}).")
        if e["push"] == -1: T_.append(f"{e['name']} is moving against it ({e['why']}).")
        if e["push"] == 0: T_.append(f"{e['name']} moved {e['chg3m']:+.0f}% in 3 months; big swings hurt it ({e['why']}).")
    if pe and spe and pe < .85 * spe and (g_pat or 0) > 0: O_.append(f"Cheaper than its industry ({pe:.0f}x vs ~{spe:.0f}x profit) while profit is still growing.")
    if tech.get("uptrend") and tech.get("from_high") is not None and tech["from_high"] > -8: O_.append("The share is in an uptrend and close to its 52-week high.")
    if any(e["f"] == "reg" for e in econ): T_.append("Depends on government or regulator decisions (" + next(e["why"] for e in econ if e["f"] == "reg") + ").")
    if any(e["f"] == "china" for e in econ): T_.append("Cheap Chinese imports can cut its selling prices.")
    if rel is not None and rel < -3: T_.append(f"Its industry has lagged Nifty by {abs(rel):.0f} points over 3 months.")
    if tech.get("atrp") and tech["atrp"] > 3.5: T_.append(f"The share swings a lot (about {tech['atrp']:.1f}% on a normal day).")
    if tech.get("from_high") is not None and tech["from_high"] < -30: T_.append(f"The share is {abs(tech['from_high']):.0f}% below its 52-week high.")

    name = q.get("description") or sym
    size_word = "very large" if mcap_cr >= 100000 else "large" if mcap_cr >= 50000 else "mid-sized" if mcap_cr >= 15000 else "small" if mcap_cr >= 3000 else "very small"
    lines = [f"{name}: {what}", f"It is a {size_word} company: the market values the whole business at about ₹{mcap_cr:,.0f} crore."]
    if ttm_inc:
        lines.append(f"In the last 12 months it brought in ₹{ttm_inc:,.0f} crore and kept ₹{ttm_pat:,.0f} crore as profit"
                     + (f", about ₹{margin:.1f} of profit on every ₹100 of sales." if margin is not None else ".") if ttm_pat is not None else
                     f"In the last 12 months it brought in ₹{ttm_inc:,.0f} crore.")
    if g_inc is not None or g_pat is not None:
        bits = [x for x in (f"income is {'up' if g_inc >= 0 else 'down'} {abs(g_inc):.0f}%" if g_inc is not None else None,
                            f"profit is {'up' if g_pat >= 0 else 'down'} {abs(g_pat):.0f}%" if g_pat is not None else None) if x]
        lines.append("Compared with the 12 months before, " + ", ".join(bits) + ".")
    if pe:
        cmp_ = "" if not spe else (" – cheaper than" if pe < .9 * spe else " – more expensive than" if pe > 1.1 * spe else " – about the same as") + f" its industry (~{spe:.0f}×)"
        lines.append(f"At today's price you pay about {pe:.0f}× one year's profit{cmp_}.")
    elif ttm_pat is not None and ttm_pat <= 0:
        lines.append("It made a loss over the last 12 months, so a price-to-profit ratio does not apply.")
    nxt = _num(q.get("earnings_release_next_date"))
    return {"name": name, "sector": sec, "industry": ind, "what": what, "summary": lines, "mcap": round(mcap_cr),
            "pe": r2(pe, 1), "ind_pe": r2(spe, 1), "pb": r2(q.get("price_book_fq"), 2), "roe": r2(roe, 1), "roce": r2(roce, 1),
            "de": r2(de, 2), "npm": r2(margin, 1), "ind_npm": r2(norm, 1), "dy": r2(q.get("dividends_yield_current"), 2),
            "pio": q.get("piotroski_f_score_fy"), "emp": q.get("number_of_employees"), "fin": fs,
            "ttm": {"rev": r2(ttm_inc, 0), "pat": r2(ttm_pat, 0), "g_rev": r2(g_inc, 1), "g_pat": r2(g_pat, 1), "q_yoy": r2(q_yoy, 1),
                    "profit_q": profit_q, "n_q": len(pq)},
            "results": results, "peers": peers, "ind": {"name": ind, "p3": r2(p3_ind, 1), "nifty3m": r2(nifty3m, 1), "rel": r2(rel, 1), "n": m_ind.get("n")},
            "econ": econ, "scores": sc, "weights": W, "total": total, "grade": grade,
            "swot": {"Strengths": S_ or ["Nothing stands out."], "Weaknesses": W_ or ["No obvious weak spot in the numbers."],
                     "Opportunities": O_ or ["No clear tailwind right now."], "Threats": T_ or ["No clear headwind right now."]},
            "next_res": dt.datetime.fromtimestamp(nxt, IST).strftime("%d %b %Y") if nxt else None}


# --------------------------------------------------------------------------- output helpers
def clean(o):
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return f if math.isfinite(f) else None
    if isinstance(o, np.bool_):
        return bool(o)
    return o


def dumps(o):
    return json.dumps(clean(o), separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def shard_of(sym: str) -> int:
    """Stable shard number; the page uses the same CRC32 to find a stock's file."""
    return zlib.crc32(sym.encode("utf-8")) % SHARDS


def paise(a):
    return [None if not np.isfinite(x) else int(round(x * 100)) for x in a]


def target_for(ex, trig, stop):
    r = trig - stop
    return trig + 2 * r if ex == "rr2_20" else trig + 3 * r if ex == "rr3_40" else trig * 1.1 if ex == "pct10" else None


# --------------------------------------------------------------------------- main

def index_lists(members: dict, meta_dir: Path) -> dict[str, set]:
    """Current constituents of the NSE indices in INDEX_BITS (the screener's cached lists; Total Market from the
    rotation build's cache, else Nifty 500 + Microcap 250)."""
    lists = {k: set(v) for k, v in (members or {}).items()}
    if not lists.get("N500"):
        lists["N500"] = set().union(*(lists.get(k, set()) for k in ("N100", "MID150", "SML250")))
    ntm: set = set()
    p = Path(meta_dir) / "sector_members.json"
    if p.exists():
        try:
            ntm = set((json.loads(p.read_text(encoding="utf-8")).get("members") or {}).get("NIFTYTOTALMARKET") or [])
        except (ValueError, OSError):
            ntm = set()
    lists["NTM"] = ntm or (lists.get("N500", set()) | lists.get("MICRO250", set()))
    return {k: lists.get(k, set()) for k, _ in INDEX_BITS}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--site", default=str(ROOT / "site"))
    ap.add_argument("--now", help="pretend current IST time, e.g. 2026-11-20T20:00 (testing)")
    ap.add_argument("--no-download", action="store_true", help="do not contact TradingView (no research notes)")
    ap.add_argument("--research-json", help="testing: TradingView fundamentals saved as JSON {ticker: {field: value}}")
    ap.add_argument("--macro-json", help="testing: macro readings saved as JSON")
    ap.add_argument("--procs", type=int, default=max(1, min(4, os.cpu_count() or 1)))
    args = ap.parse_args()

    t_start = time.time()
    now = dt.datetime.fromisoformat(args.now).replace(tzinfo=IST) if args.now else dt.datetime.now(IST)
    start = nse.store_start(now.date())
    data_dir, site = Path(args.data), Path(args.site)
    store, istore = nse.EodStore(data_dir), ni.IndexStore(data_dir)
    session = nse.make_session()
    ref = bd.load_reference(session, store.meta, offline=True)
    loaded = load_history(store, ref, start)
    if loaded is None:
        log("ERROR: no NSE stock data in the store")
        return 1
    df, events, nse_date = loaded
    cls_p = store.meta / "tv_classification.csv"
    tv_cls = pd.read_csv(cls_p, keep_default_na=False, na_values={"float_pct": [""]}) if cls_p.exists() else None
    build_panels(df, tv_cls, ref, istore, start)
    del df
    T, dates, syms = G["T"], G["dates"], G["syms"]
    # the year of the session the radar's triggers are for: the next weekday, or today's year once the calendar has
    # turned (a build on 1 Jan before that day's NSE file arrives)
    G["next_year"] = max(int(bd.next_weekday(pd.Timestamp(dates[-1])).year), int(now.year))
    ever = np.flatnonzero(G["elig"].any(axis=1))
    if not len(ever):
        log("ERROR: not enough history for the universe yet (need 252 sessions)")
        return 1
    t_test = int(ever[0])
    cut_day = dates[t_test] + (dates[-1] - dates[t_test]) * 0.6
    cut_day = pd.Timestamp(cut_day.year, cut_day.month, 1)
    cut = int(np.searchsorted(dates.values, np.datetime64(cut_day)))
    log(f"test window {dates[t_test].date()} .. {dates[-1].date()} (in-sample to {dates[cut - 1].date()}, out-of-sample after)")

    results = run_jobs(args.procs)
    tr = trade_frame(results, t_test, cut)
    log(f"{len(tr):,} simulated trades on {tr['sym'].nunique()} stocks ({time.time() - t_start:.0f}s)")
    stats = stats_table(tr)
    ew_cagr = (metrics(G["ew"], t_test) or {}).get("cagr")
    for key, rec in stats.items():          # a model portfolio for every rule x exit x entry (no market gate)
        sid, ex, ent = key.split("|")
        m, _p, _l = run_sim(tr, sid, ex, ent, "none", SLOTS_K if STRATS[sid][4] == "k" else SLOTS_ML, t_test, curve=False)
        rec["pf"] = {k: m.get(k) for k in ("cagr", "dd", "sharpe", "exposure", "trades")} if m else None
        rec["working"] = bool(rec["working"] and m and m.get("cagr") is not None and ew_cagr is not None and m["cagr"] > ew_cagr)
    best = best_exits(stats)
    log(f"{len(stats)} rule x exit x entry combinations, each with a model portfolio ({time.time() - t_start:.0f}s)")

    cls_by = {}
    if tv_cls is not None:
        cls_by = {r.tv: (r.sector, r.industry, r.tv_desc) for r in tv_cls.itertuples(index=False)}
    names = ref.get("names") or {}
    eq_names = dict(zip(ref["equity"]["symbol"], ref["equity"]["company"])) if ref.get("equity") is not None else {}
    sector_of = {j: (cls_by.get(fnd.tv_key(s)) or ("", "", ""))[0] for j, s in enumerate(syms)}

    # ---- model portfolios: every rule at its best exit, and the handbook systems
    sims, open_pos, closed_recent = {}, [], []
    recent_from = T - CLOSED_SESSIONS

    def add_sim(sid, ex, ent, gate, slots, keep_positions):
        key = f"{sid}|{ex}|{ent}|{gate}"
        if key in sims:
            return key
        m, pos, lg = run_sim(tr, sid, ex, ent, gate, slots, t_test)
        sims[key] = m
        if keep_positions and m is not None:
            for p in pos.values():
                c = G["Cf"][T - 1, p["sym"]]
                open_pos.append({"key": key, "sid": sid, "sym": syms[p["sym"]], "t_in": p["t_in"], "e": r2(p["e"]), "close": r2(c),
                                 "pnl": r2((c / p["e"] - 1) * 100, 1), "stop": r2(p["stop"]), "tgt": r2(p["tgt"]), "days": int(T - 1 - p["t_in"])})
            for x in lg:
                if x["t_x"] >= recent_from:
                    closed_recent.append({"key": key, "sid": sid, "sym": syms[x["sym"]], "t_in": x["t_in"], "t_out": x["t_x"], "e": r2(x["e"]),
                                          "px": r2(x["e"] * (1 + x["gross"])), "pct": r2((x["gross"] - x["cost"]) * 100, 1)})
        return key

    for sid in SIDS:
        ex = best.get(sid, {}).get("open")
        if ex:
            k_ = STRATS[sid][4] == "k"
            add_sim(sid, ex, "open", "none", SLOTS_K if k_ else SLOTS_ML, False)
            add_sim(sid, ex, "open", "nifty200", SLOTS_K if k_ else SLOTS_ML, not k_ and stats.get(f"{sid}|{ex}|open", {}).get("working", False))
    systems = []
    for sys_id, sid, ex, ent, gate, slots, label, hb in SYSTEMS:
        main_key = add_sim(sid, ex, ent, gate, slots, True)
        alt = {g: add_sim(sid, ex, ent, g, slots, False) for g in ("none", "nifty200", "breadth60") if g != gate}
        other_ent = "open" if ent == "close" else ("close" if STRATS[sid][4] == "k" else None)
        alt_ent = add_sim(sid, ex, other_ent, gate, slots, False) if other_ent else None
        systems.append({"id": sys_id, "sid": sid, "ex": ex, "ent": ent, "gate": gate, "slots": slots, "label": label, "handbook": hb,
                        "key": main_key, "alt": alt, "alt_ent": alt_ent, "stats": f"{sid}|{ex}|{ent}"})
    bench = {"nifty": metrics(np.where(np.isfinite(G["n50"]), G["n50"], np.nan), t_test), "ew": metrics(G["ew"], t_test)}
    if bench["nifty"]:
        bench["nifty"]["curve"] = weekly(G["n50"], t_test)
    bench["ew"]["curve"] = weekly(G["ew"], t_test)
    log(f"{len(sims)} model portfolios ({time.time() - t_start:.0f}s)")

    # ---- which stocks each rule works in
    profiles, best_stocks = {}, {}
    keys = {f"{sid}|{best[sid]['open']}|open" for sid in best if "open" in best[sid]} | {s["stats"] for s in systems}
    for key in keys:
        sid, ex, ent = key.split("|")
        sub = tr[(tr["sid"] == SIDS.index(sid)) & (tr["ex"] == EIDS.index(ex)) & (tr["ent"] == (0 if ent == "open" else 1))]
        if len(sub) >= 30:
            profiles[key], best_stocks[key] = profile(sub, sector_of)

    # ---- radar
    ready, fired, tech = [], [], {}
    for j, _trades, rad, _i0, tch in results:
        tech[syms[j]] = tch
        if not rad:
            continue
        s = syms[j]
        sec, ind, desc = cls_by.get(fnd.tv_key(s)) or ("", "", "")
        base = {"sym": s, "name": (eq_names.get(s) or names.get(s) or desc or s)[:40], "sector": sec, "industry": ind,
                **{k: rad[k] for k in ("close", "atrp", "rsr", "rs63", "from_high", "rank", "r4")}}
        for it in rad["ready"]:
            ent = "close" if STRATS[it["sid"]][4] == "k" else "open"
            ex = best.get(it["sid"], {}).get(ent)
            ready.append({**base, **it, "ex": ex, "tgt": r2(target_for(ex, it["trigger"], it["stop"]))})
        for it in rad["fired"]:
            ent = "close" if STRATS[it["sid"]][4] == "k" else "open"
            ex = best.get(it["sid"], {}).get(ent)
            fired.append({**base, **it, "ex": ex, "tgt": r2(target_for(ex, it["entry"], it["stop"]))})
    for rows in (open_pos, closed_recent):
        for r in rows:
            sec, ind, desc = cls_by.get(fnd.tv_key(r["sym"])) or ("", "", "")
            r.update(name=(eq_names.get(r["sym"]) or names.get(r["sym"]) or desc or r["sym"])[:40], sector=sec)
    ready.sort(key=lambda x: (x["dist"], -(x["rsr"] or 0)))
    fired.sort(key=lambda x: -(x["rsr"] or 0))
    lists = index_lists((ref.get("index") or ({}, {}))[0], store.meta)
    ix_bits = [(k, lbl) for k, lbl in INDEX_BITS if lists[k]]
    radar_syms = sorted({r["sym"] for rows in (ready, fired, open_pos, closed_recent) for r in rows})
    radar_ix = {s: sum(1 << b for b, (k, _) in enumerate(ix_bits) if s in lists[k]) for s in radar_syms}
    log(f"radar: {len(ready)} setups ready, {len(fired)} fired at the last close, {len(open_pos)} open model positions")

    # ---- research notes
    proc = [syms[r[0]] for r in results]
    tvr, macro = None, {}
    if args.research_json:
        tvr = json.loads(Path(args.research_json).read_text())
    elif not args.no_download:
        tvr = fetch_research(session)
    if args.macro_json:
        macro = json.loads(Path(args.macro_json).read_text())
    elif not args.no_download:
        macro = fetch_macro(session)
    n3 = G["n50"]
    nifty3m = float((n3[-1] / n3[-64] - 1) * 100) if T > 64 and np.isfinite(n3[-64]) else None
    notes = research_notes(proc, tvr, macro, tech, nifty3m) if tvr else {}
    log(f"research notes: {len(notes)}")

    # ---- per-stock shards: prices, trades of every rule (best exit) and the systems, research note
    show_keys = {f"{sid}|{best[sid]['open']}|open" for sid in best if "open" in best[sid]} | {s["stats"] for s in systems}
    key_idx = {k: (SIDS.index(k.split("|")[0]), EIDS.index(k.split("|")[1]), 0 if k.split("|")[2] == "open" else 1) for k in show_keys}
    sel = np.zeros(len(tr), bool)
    for si, ei, en in key_idx.values():
        sel |= (tr["sid"].to_numpy() == si) & (tr["ex"].to_numpy() == ei) & (tr["ent"].to_numpy() == en)
    trs = tr[sel]
    tr_by = {j: g for j, g in trs.groupby("sym")}
    inv_key = {v: k for k, v in key_idx.items()}
    shards = {k: {} for k in range(SHARDS)}
    for j, _trades, _rad, i0, _t in results:
        s = syms[j]
        c = G["C"][i0:, j]
        ok = G["traded"][i0:, j]
        cc = np.where(ok, c, np.nan)
        cp = paise(cc)
        rec = {"i0": i0, "c": cp,
               "o": [None if x is None else int(round(G["O"][i0 + k, j] * 100)) - x for k, x in enumerate(cp)],
               "h": [None if x is None else int(round(G["H"][i0 + k, j] * 100)) - x for k, x in enumerate(cp)],
               "l": [None if x is None else int(round(G["L"][i0 + k, j] * 100)) - x for k, x in enumerate(cp)],
               "v": [None if x is None else int(G["V"][i0 + k, j]) for k, x in enumerate(cp)], "tr": {}}
        g = tr_by.get(j)
        if g is not None:
            for (si, ei, en), gg in g.groupby(["sid", "ex", "ent"]):
                rec["tr"][inv_key[(si, ei, en)]] = [[int(t.t_in), int(t.t_out), r2(t.e), r2(t.e * (1 + t.gross)), r2(t.stop), r2(t.tgt),
                                                    r2(t.net * 100), r2(t.R), int(t.days), int(t.open)] for t in gg.sort_values("t_in").itertuples()]
        if s in notes:
            rec["rn"] = notes[s]
        shards[shard_of(s)][s] = rec
    hdir = site / "sl-hist"
    hdir.mkdir(parents=True, exist_ok=True)
    for old in hdir.glob("h*.js"):
        old.unlink()
    for k, obj in shards.items():
        (hdir / f"h{k:02d}.js").write_text(f"window.SL_HIST_CB({k},{dumps({'s': obj})});\n", encoding="utf-8")
    size = sum((hdir / f"h{k:02d}.js").stat().st_size for k in range(SHARDS)) / 1e6
    log(f"wrote {SHARDS} stock shards in sl-hist/ ({size:.1f} MB)")

    # ---- the page's main file
    wk = pd.Series(np.arange(T), index=dates).groupby(dates.to_period("W")).last().to_numpy()
    wk = wk[wk >= max(0, t_test - 52)]
    last = T - 1
    sym_list = []
    for j, _trades, _rad, _i0, tch in results:
        s = syms[j]
        sec, ind, desc = cls_by.get(fnd.tv_key(s)) or ("", "", "")
        sym_list.append([s, (eq_names.get(s) or names.get(s) or desc or s)[:40], sec, r2(G["rank"][last, j], 0), r2(G["Cf"][last, j]),
                         r2(G["V"][last, j], 0) if G["traded"][last, j] else None])
    out = {
        "meta": {"generated": now.strftime("%Y-%m-%d %H:%M IST"), "nse_date": str(nse_date.date()), "version": VERSION,
                 "first": str(dates[0].date()), "test_start": str(dates[t_test].date()), "t_test": t_test, "cut": str(dates[cut].date()), "t_cut": cut,
                 "cost": round(COST * 100, 3), "cost_illiq": round(COST_ILLIQ * 100, 3), "top_n": TOP_N, "min_price": MIN_PRICE,
                 "trades": int(len(tr)), "stocks": int(tr["sym"].nunique()), "shards": SHARDS, "capital": CAPITAL,
                 "dates": [d.strftime("%Y-%m-%d") for d in dates], "research": bool(notes), "macro": macro,
                 "adjust_events": int(len(events)), "closed_sessions": CLOSED_SESSIONS,
                 "index_bits": [[k, lbl] for k, lbl in ix_bits]},
        "strategies": [{"id": k, "name": v[0], "family": v[1], "kind": v[2], "source": v[4], "rule": v[5]} for k, v in STRATS.items()],
        "exits": [{"id": k, "name": v[0], "maxd": v[1], "source": v[2]} for k, v in EXITS.items()],
        "stats": stats, "best": best, "sims": sims, "systems": systems, "bench": bench,
        "market": {"date": str(dates[last].date()), "nifty": r2(G["n50"][last], 1), "sma200": r2(G["n_sma200"][last], 1),
                   "up": bool(G["mkt_up"][last]), "breadth": r2(G["breadth"][last], 1), "regime": regime_of(np.nan_to_num(G["breadth"][last])),
                   "breadth_5": r2(G["breadth"][max(0, last - 5)], 1), "universe": int(G["elig"][last].sum())},
        "regime": {"t": [int(t) for t in wk], "breadth": [r2(G["breadth"][t], 1) for t in wk], "nifty": [r2(G["n50"][t], 1) for t in wk],
                   "sma200": [r2(G["n_sma200"][t], 1) for t in wk], "ew": [r2(G["ew"][t] / G["ew"][t_test] * 100, 2) for t in wk]},
        "radar": {"ready": ready, "fired": fired, "open": open_pos, "closed": closed_recent},
        "profiles": profiles, "best_stocks": best_stocks, "syms": sym_list,
        "ix": radar_ix,
    }
    site.mkdir(parents=True, exist_ok=True)
    (site / "swinglab-data.js").write_text("window.SL_DATA=" + dumps(out) + ";\n", encoding="utf-8")
    log(f"wrote swinglab-data.js ({(site / 'swinglab-data.js').stat().st_size / 1e6:.2f} MB) in {time.time() - t_start:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
