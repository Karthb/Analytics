"""
Build the data files for the Momentum page (site/momentum.html).

    python scripts/build_momentum.py

Reads the NSE store only (no downloads, about a minute). Writes next to the page:

  site/momentum-data.js   today's inputs for every liquid NSE main-board stock (and liquid ETFs): the closes 1, 3, 6 and
                          12 months back (so the page can score any weights you pick), 1-year volatility, RS Rating and
                          its 1M / 3M / 6M / 12M parts, the Minervini trend template, Weinstein stage, 52-week high / low,
                          RS line vs Nifty 500, liquidity, market cap, index and sector membership, the pivot state for
                          the "Near breakout" screen (today and the session before), the same returns a week and a month
                          ago (rank change), roll helpers for the in-page live refresh, Nifty 500 closes for the RS line
                          and the market state (Nifty 500 trend, breadth)
  site/momentum-hist.js   month-end snapshots, point in time: every stock trading at least Rs 1 cr a day at that month-end
                          with its returns, volatility, distance from the 52-week high, trend flags, liquidity, market cap,
                          RS Rating, price, the next session's close (the fill) and the return to the next month's fill
                          (a stock that stops trading exits at its last price). Plus NSE benchmark indices at every fill
                          (Nifty 50 / 500, Nifty200 Momentum 30, Nifty500 Momentum 50, ...) and their trend at every
                          month-end. Loaded when the "As of" menu, the backtest or the checks are opened.
  site/mo-hist/hNN.js     per-stock daily bars (last ~2 years) and weekly bars (all stored history) for the chart,
                          128 shards loaded on demand by CRC32 of the symbol

Prices are split / bonus adjusted with the Swing Lab's loader, so returns match the other pages. RS Rating, RS line,
trend template and stage use the Sector Rotation page's formulas. Educational research, not investment advice.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import sys
import time
import zlib
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_data as bd  # noqa: E402
import build_swinglab as sl  # noqa: E402  (same split/bonus loader and CA ratios as the Swing Lab)
import fundamentals as fnd  # noqa: E402
import nse_data as nse  # noqa: E402
import nse_indices as ni  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
IST = ZoneInfo("Asia/Kolkata")
VERSION = "1.0"

LOOK = (21, 63, 126, 252)       # 1, 3, 6 and 12 months in sessions
LIQ_FLOOR = 1.0                 # Rs cr/day (20-session average traded value): stocks below it are left out, index members kept
ETF_LIQ_FLOOR = 1.0
SNAP_LIQ_FLOOR = 1.0            # month-end snapshots keep stocks trading at least this much at that month-end
MIN_BARS = 63                   # sessions of history before a stock is listed (3-month return)
DAILY_BARS = 520                # daily chart bars per stock (~2 years); weekly bars cover all stored history
SHARDS = 128
MAIN_SERIES = {"EQ", "BE"}

# index lists -> bit in the "u" field (current constituents from NSE's index files)
INDEX_BITS = [("N50", "Nifty 50"), ("NN50", "Nifty Next 50"), ("N100", "Nifty 100"), ("N200", "Nifty 200"), ("N500", "Nifty 500"),
              ("NTM", "Nifty Total Market"), ("MID150", "Nifty Midcap 150"), ("SML250", "Nifty Smallcap 250"),
              ("MICRO250", "Nifty Microcap 250"), ("FO", "F&O stocks")]
# benchmark / market-filter indices (index store codes); the first two are required, the others used when present
BENCH = [("NIFTY50", "Nifty 50"), ("NIFTY500", "Nifty 500"), ("NIFTYTOTALMARKET", "Nifty Total Market"),
         ("NIFTY200MOMENTUM30", "Nifty200 Momentum 30"), ("NIFTY500MOMENTUM50", "Nifty500 Momentum 50"),
         ("NIFTYMIDCAP150MOMENTUM50", "Nifty Midcap150 Momentum 50"), ("NIFTYMIDCAP150", "Nifty Midcap 150"),
         ("NIFTYSMALLCAP250", "Nifty Smallcap 250"), ("NIFTY500EQUALWEIGHT", "Nifty500 Equal Weight")]

# ETF categories from the symbol / name (NSE publishes no ETF classification)
ETF_RULES = [
    ("Debt & liquid", r"LIQUID|LIQ|CASE$|CASHIETF|GILT|GSEC|G-SEC|SDL|BHARAT ?BOND|EBBETF|BBETF|BOND|1D RATE|OVERNIGHT|MONEY|TBILL|CPSE BOND|CRISIL"),
    ("Gold", r"GOLD"),
    ("Silver", r"SILVER|SILV|SLVR"),
    ("International", r"NASDAQ|MON100|MAFANG|FANG|HNGSNG|HANG ?SENG|HANGSENG|S&P|SP500|MASPTOP|MAHKTECH|NYSE|US |GLOBAL|CHINA|JAPAN|TAIWAN|EMERGING|MSCI"),
    ("Factor", r"MOMENTUM|MOM\d|MOM30|MOM50|MOMMID|MOMENT|ALPHA|ALPL|LOWVOL|LOW ?VOL|LW ?VL|VALUE|VAL\d|VALETF|QUALITY|QUAL|EQUAL|EQLWT|EWETF|DIVOPP|DIVIDEND|MULTIFACTOR|ESG"),
    ("Sector & theme", r"BANK|BNK|PSU|IT$|ITBEES|ITIETF|ITETF|TECH|PHARMA|HEALTH|HEALTHY|HOSPI|FMCG|CONSUM|AUTO|METAL|ENERGY|OIL|REALTY|INFRA|DEFEN|DEFNC|CPSE|"
                       r"CHEMICAL|RAIL|POWER|INSUR|CAPITAL|FIN|BFSI|TOURISM|MANUF|MNC|COMMOD|DIGITAL|SERVICE|MEDIA|EV|MOBILITY|LOGIST|HOUSING|PVT|PRIVATE|SHARIAH|IPO"),
    ("Broad market", r"NIFTY|SENSEX|BEES|NIF|N50|50|100|150|250|500|NEXT|JUNIOR|MID|SML|SMALL|TOP|BSE|LARGE|MULTI|TOTAL|BHARAT 22|ICICIB22|NV20|NIFTY1"),
]


def log(msg: str) -> None:
    print(f"[momentum] {msg}", flush=True)


def r2(x, nd=2):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return round(f, nd) if math.isfinite(f) else None


def sig(x, n=6):
    """Round to n significant digits (prices), None for NaN."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    if f == 0:
        return 0.0
    d = n - 1 - int(math.floor(math.log10(abs(f))))
    return round(f, max(0, d))


def bps(x):
    """Decimal return -> integer basis points (None for NaN)."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return int(round(f * 10000)) if math.isfinite(f) else None


def i10(x):
    """One decimal kept as an integer x10."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return int(round(f * 10)) if math.isfinite(f) else None


def shift_rows(a, k):
    out = np.full(a.shape, np.nan, dtype=float)
    if 0 < k < len(a):
        out[k:] = a[:-k]
    elif k == 0:
        out[:] = a
    return out


def sma(a, n, minp=None):
    return pd.DataFrame(a).rolling(n, min_periods=minp or n).mean().to_numpy()


def roll(a, n, fn, minp):
    return getattr(pd.DataFrame(a).rolling(n, min_periods=minp), fn)().to_numpy()


def pct_rank_rows(score, ref_mask, minref=50):
    """Per row: percentile 1-99 of each finite score against the finite scores where ref_mask is True."""
    out = np.full(score.shape, np.nan)
    for t in range(score.shape[0]):
        s = score[t]
        fin = np.isfinite(s)
        ref = s[fin & ref_mask[t] if ref_mask.ndim == 2 else fin & ref_mask]
        if len(ref) < minref:
            continue
        ref = np.sort(ref)
        p = np.searchsorted(ref, s[fin], side="right") / len(ref)
        out[t, fin] = np.clip(np.floor(p * 98.999) + 1, 1, 99)
    return out


def pct_vs(values, ref):
    """Percentile 1-99 of each value against a reference sample."""
    ref = np.sort(ref[np.isfinite(ref)])
    out = np.full(len(values), np.nan)
    if len(ref) < 20:
        return out
    fin = np.isfinite(values)
    p = np.searchsorted(ref, values[fin], side="right") / len(ref)
    out[fin] = np.clip(np.floor(p * 98.999) + 1, 1, 99)
    return out


def dumps(o):
    return sl.dumps(o)


def shard_of(sym: str) -> int:
    """Stable shard number; the page uses the same CRC32 to find a stock's file."""
    return zlib.crc32(sym.encode("utf-8")) % SHARDS


def etf_category(sym: str, name: str) -> str:
    text = f"{sym} {name}".upper()
    for cat, rx in ETF_RULES:
        if re.search(rx, text):
            return cat
    return "Other"


def etf_theme(sym: str, name: str, cat: str) -> str:
    """Rough 'underlying' key so the page can keep one ETF per underlying (most liquid)."""
    t = f"{sym} {name}".upper()
    keys = [("GOLD", "Gold"), ("SILV", "Silver"), ("NASDAQ|MON100", "Nasdaq 100"), ("FANG", "NYSE FANG+"), ("HNGSNG|HANGSENG|HANG SENG", "Hang Seng"),
            ("MAHKTECH|HK TECH", "Hang Seng Tech"), ("S&P|SP500|MASPTOP", "S&P 500"), ("PSU ?B|PSUBN|PSUBANK|PSUBK|PSBK|PSBNK", "PSU Bank"),
            ("PVT|PRIVATE", "Private Bank"), ("BANK|BNK|BKETF|BANETF", "Bank"), ("MOMENTUM ?50|MOMENTUM50|MOM50", "Momentum 50"),
            ("MOMENTUM ?30|MOMENTUM30|MOM30", "Momentum 30"), ("MOMMID|MIDCAP ?MOM", "Midcap Momentum"), ("ALPHA ?LOW|ALPL", "Alpha Low-Vol"),
            ("ALPHA", "Alpha"), ("LOWVOL|LOW ?VOL|LW ?VL", "Low Volatility"), ("QUAL", "Quality"), ("VALUE|VALETF|VAL\\d", "Value"),
            ("DEFEN|DEFNC", "Defence"), ("CPSE", "CPSE"), ("PHARMA", "Pharma"), ("HEALTH|HOSPI", "Healthcare"), ("FMCG", "FMCG"),
            ("CONSUM", "Consumption"), ("AUTO", "Auto"), ("METAL", "Metal"), ("ENERGY|OIL", "Energy"), ("REALTY", "Realty"),
            ("INFRA", "Infrastructure"), ("CHEMICAL", "Chemicals"), ("RAIL", "Railways"), ("POWER", "Power"), ("INSUR", "Insurance"),
            ("CAPITAL", "Capital Markets"), ("BFSI|FIN", "Financial Services"), ("TOURISM", "Tourism"), ("MANUF", "Manufacturing"),
            ("MNC", "MNC"), ("DIGITAL", "Digital"), ("EV|MOBILITY", "EV & Mobility"), ("IT|TECH", "IT"),
            ("JUNIOR|NEXT ?50|NXT50|NEXT50", "Nifty Next 50"), ("MID ?150|MID150|M150|MAM150", "Midcap 150"), ("MIDSMALL|MIDSML", "MidSmallcap 400"),
            ("SML ?250|SMALL ?250|SMALL250|SML250", "Smallcap 250"), ("SML ?100|SMALL|SML", "Smallcap"), ("MID ?100|MID100|MIDCAP", "Midcap"),
            ("SENSEX", "Sensex"), ("500", "Nifty 500"), ("NIFTY ?100|NIF100|TOP100|N100", "Nifty 100"), ("BHARAT 22|BHARATIWIN|ICICIB22", "Bharat 22"),
            ("NIFTY|NIF|N50|NIFTYBEES|SETFNIF50|TOP ?50|NIFTY1", "Nifty 50")]
    if cat == "Debt & liquid":
        return "Debt: " + ("Liquid" if re.search("LIQ|CASE|CASH|OVERNIGHT|1D", t) else "Bonds")
    for rx, label in keys:
        if re.search(rx, t):
            return label
    return sym


# --------------------------------------------------------------------------- history
def load_store(store, ref, start, until=None):
    """The Swing Lab's loader (symbol changes, ISIN links, split / bonus adjustment), plus each row's market cap
    on that day's own share basis, taken before prices are adjusted. `until` (testing) drops later sessions first,
    so prices are adjusted only for corporate actions known by then."""
    raw = store.load(start)
    if raw.empty:
        return None
    raw = nse.remove_duplicate_days(store, raw)
    if until is not None:
        raw = raw[raw["date"] <= pd.Timestamp(until)].reset_index(drop=True)
    have = set(raw["date"].dt.date)
    no_sess = store.no_session_dates()
    unknown = [d for d in pd.bdate_range(raw["date"].min(), raw["date"].max()).date if d not in have and d not in no_sess]
    nse_date = raw["date"].max()
    df = bd.apply_symbol_changes(raw, ref["symchg"])
    df = bd.link_by_isin(df)
    df["_p"] = df["series"].map(nse.SERIES_PRIORITY).fillna(9)
    df = df.sort_values(["symbol", "date", "_p"]).drop_duplicates(["symbol", "date"], keep="first").drop(columns="_p")
    with np.errstate(invalid="ignore"):
        df["mcr"] = df["close"] * df["issue_size"] / 1e7
    df, events = bd.adjust_corporate_actions(df, unknown, bd.load_ca_notices(store.meta), ratios=sl.load_ca_ratios(store.meta))
    return df.sort_values(["symbol", "date"]).reset_index(drop=True), events, nse_date


def sector_maps(ref, meta: Path, tv_cls):
    """NSE macro sector (from the Nifty index files) for every stock; stocks outside the indices get the NSE sector most
    common among index stocks of the same TradingView industry (or TradingView sector)."""
    nse_sec = dict((ref.get("index") or ({}, {}))[1] or {})
    p = meta / "sector_members.json"
    if p.exists():
        try:
            nse_sec.update(json.loads(p.read_text()).get("industry") or {})
        except (ValueError, OSError):
            pass
    tv_by = {}
    if tv_cls is not None:
        tv_by = {r.tv: (r.sector, r.industry, r.tv_desc, r.tv_type) for r in tv_cls.itertuples(index=False)}
    by_ind, by_sec = {}, {}
    for sym, sec in nse_sec.items():
        t = tv_by.get(fnd.tv_key(sym))
        if not t or not sec:
            continue
        by_ind.setdefault(t[1], {}).setdefault(sec, 0)
        by_ind[t[1]][sec] += 1
        by_sec.setdefault(t[0], {}).setdefault(sec, 0)
        by_sec[t[0]][sec] += 1
    ind_map = {k: max(v.items(), key=lambda x: x[1])[0] for k, v in by_ind.items()}
    sec_map = {k: max(v.items(), key=lambda x: x[1])[0] for k, v in by_sec.items()}
    return nse_sec, tv_by, ind_map, sec_map


def index_bits(ref, meta: Path):
    members = (ref.get("index") or ({}, {}))[0] or {}
    lists = {k: set(v) for k, v in members.items()}
    p = meta / "sector_members.json"
    if p.exists():
        try:
            sm = json.loads(p.read_text()).get("members") or {}
            if sm.get("NIFTYTOTALMARKET"):
                lists["NTM"] = set(sm["NIFTYTOTALMARKET"])
            for code, key in (("NIFTY100", "N100"), ("NIFTY200", "N200"), ("NIFTY500", "N500"), ("NIFTY50", "N50"), ("NIFTYNEXT50", "NN50"),
                              ("NIFTYMIDCAP150", "MID150"), ("NIFTYSMALLCAP250", "SML250"), ("NIFTYMICROCAP250", "MICRO250")):
                if sm.get(code) and not lists.get(key):
                    lists[key] = set(sm[code])
        except (ValueError, OSError):
            pass
    if not lists.get("NTM"):
        lists["NTM"] = set(lists.get("N500", set())) | set(lists.get("MICRO250", set()))
    lists["FO"] = set(ref.get("fo") or set())
    return lists


# --------------------------------------------------------------------------- pivots (near-breakout screen)
def pivot_at(H, C, t, h52, look=130, right=5, left=20, near=0.90):
    """Most recent pivot high p (t-look .. t-right): the highest high of the 20 sessions before it, followed by 5 lower
    highs, within 10% of the 52-week high and not cleared by any close since. Returns (p, price) or (None, None).
    Checked against Market Strength's own "Near breakout" list of 16 Oct 2026: same pivot price and age for all 6 stocks
    (NYKAA, KARURVYSYA, MBAPL, AUROPHARMA, SHRIPISTON, KTKBANK); any left window of 13-23 sessions reproduces it."""
    if not (t >= right + 1 and np.isfinite(h52)):
        return None, None
    lo = max(1, t - look)
    for p in range(t - right, lo - 1, -1):
        hp = H[p]
        if not np.isfinite(hp) or hp < near * h52:
            continue
        after = H[p + 1:p + right + 1]
        if not np.all(np.isnan(after) | (after < hp)):
            continue
        before = H[max(0, p - left):p]
        if np.isfinite(before).any() and np.nanmax(before) > hp:
            continue
        cl = C[p + 1:t + 1]
        if np.isfinite(cl).any() and np.nanmax(cl) > hp:
            continue
        return p, float(hp)
    return None, None


def box_stats(H, L, V, t, wk_id):
    """10-week range (the current week and the 9 before it: highest high - lowest low, as % of the high; this matches
    Market Strength's "10-wk range" column exactly) and the 10-day average volume as % of the 50-day average."""
    if t < 0:
        return None, None
    a = int(np.searchsorted(wk_id, wk_id[t] - 63))
    hh, ll = H[a:t + 1], L[a:t + 1]
    rg = None
    if np.isfinite(hh).sum() >= 25:
        mx, mn = np.nanmax(hh), np.nanmin(ll)
        rg = (mx - mn) / mx * 100 if mx > 0 else None
    v10, v50 = V[max(0, t - 9):t + 1], V[max(0, t - 49):t + 1]
    vr = None
    if np.isfinite(v10).sum() >= 5 and np.isfinite(v50).sum() >= 30:
        m50 = np.nanmean(v50)
        vr = np.nanmean(v10) / m50 * 100 if m50 > 0 else None
    return rg, vr


# --------------------------------------------------------------------------- chart encoding
def enc_bars(o, h, l, c, v):
    """Close as a running delta in paise (first one absolute), open / high / low relative to the close in paise,
    volume as round(20 x ln(1 + v)). Non-traded sessions are null."""
    C, O, Hh, Ll, Vv = [], [], [], [], []
    prev = None
    for k in range(len(c)):
        ck = c[k]
        if not (np.isfinite(ck) and ck > 0):
            C.append(None); O.append(None); Hh.append(None); Ll.append(None); Vv.append(None)
            continue
        cp = int(round(ck * 100))
        C.append(cp if prev is None else cp - prev)
        prev = cp
        ok = lambda x: x if np.isfinite(x) and x > 0 else ck  # noqa: E731
        O.append(int(round(ok(o[k]) * 100)) - cp)
        Hh.append(int(round(max(ok(h[k]), ck) * 100)) - cp)
        Ll.append(int(round(min(ok(l[k]), ck) * 100)) - cp)
        Vv.append(int(round(20 * math.log1p(v[k]))) if np.isfinite(v[k]) and v[k] > 0 else 0)
    return {"c": C, "o": O, "h": Hh, "l": Ll, "v": Vv}


def weekly_rows(dates: pd.DatetimeIndex) -> np.ndarray:
    """Week id (Monday-start) for every session."""
    d = dates.to_numpy().astype("datetime64[D]").astype(np.int64)
    return d - (d + 3) % 7


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--site", default=str(ROOT / "site"))
    ap.add_argument("--now", help="pretend current IST time, e.g. 2026-12-11T08:00 (testing)")
    ap.add_argument("--no-charts", action="store_true", help="skip the chart shards (faster, for testing)")
    ap.add_argument("--until", help="testing: ignore NSE sessions after this date (YYYY-MM-DD), e.g. to compare with an old screenshot")
    args = ap.parse_args()

    t0 = time.time()
    now = dt.datetime.fromisoformat(args.now).replace(tzinfo=IST) if args.now else dt.datetime.now(IST)
    data_dir, site = Path(args.data), Path(args.site)
    store, istore = nse.EodStore(data_dir), ni.IndexStore(data_dir)
    start = nse.store_start(now.date())
    ref = bd.load_reference(nse.make_session(), store.meta, offline=True)
    loaded = load_store(store, ref, start, args.until)
    if loaded is None:
        log("ERROR: no NSE stock data in the store")
        return 1
    df, events, nse_date = loaded
    if args.until:
        log(f"testing: sessions after {args.until} ignored")
    cls_p = store.meta / "tv_classification.csv"
    tv_cls = pd.read_csv(cls_p, keep_default_na=False, na_values={"float_pct": [""]}) if cls_p.exists() else None
    nse_sec, tv_by, ind_map, sec_map = sector_maps(ref, store.meta, tv_cls)
    lists = index_bits(ref, store.meta)
    names = ref.get("names") or {}
    eq_names = dict(zip(ref["equity"]["symbol"], ref["equity"]["company"])) if ref.get("equity") is not None else {}
    log(f"loaded {len(df):,} rows, {df['symbol'].nunique():,} symbols ({time.time() - t0:.0f}s)")

    # ---- kinds: main-board stock / ETF (rights entitlements, SME and funds that are not ETFs are left out)
    last_isin = df.groupby("symbol")["isin"].agg(lambda s: next((x for x in s[::-1] if x), ""))
    kind = {}
    for sym, isin in last_isin.items():
        if re.search(r"-RE\d*$", sym):
            continue
        tvt = (tv_by.get(fnd.tv_key(sym)) or (None, None, None, None))[3]
        kind[sym] = "E" if str(isin).startswith("INF") or tvt == "fund" else "S"
    df = df[df["symbol"].isin(set(kind)) & df["series"].isin({"EQ", "BE", "BZ"})]
    syms = sorted(df["symbol"].unique())
    dates = pd.DatetimeIndex(sorted(df["date"].unique()))
    T, N = len(dates), len(syms)
    isS = np.array([kind[s] == "S" for s in syms])
    isE = ~isS

    def wide(frame, col, dtype=float):
        return frame.pivot(index="date", columns="symbol", values=col).reindex(index=dates, columns=syms).to_numpy(dtype=dtype)

    O, H, L, C, V, VAL, MCR = (wide(df, k) for k in ("open", "high", "low", "close", "volume", "value", "mcr"))
    SER = wide(df, "series", object)
    df = None
    traded = np.isfinite(C) & (np.nan_to_num(V) > 0) & np.isfinite(O) & np.isfinite(H) & np.isfinite(L) & (np.nan_to_num(C) > 0)
    Ct = np.where(traded, C, np.nan)
    Ht, Lt, Vt, VALt = (np.where(traded, x, np.nan) for x in (H, L, V, VAL))
    Cf = pd.DataFrame(Ct).ffill().to_numpy()
    Hf = pd.DataFrame(Ht).ffill().to_numpy()
    Lf = pd.DataFrame(Lt).ffill().to_numpy()
    nbars = np.cumsum(traded, axis=0)
    idx = np.where(traded, np.arange(T)[:, None], np.nan)
    last_tr = pd.DataFrame(idx).ffill().to_numpy()               # index of the last traded session so far
    alive = np.isfinite(last_tr) & (np.arange(T)[:, None] - np.nan_to_num(last_tr, nan=-99) <= 5)
    SERf = pd.DataFrame(np.where(traded, SER, None)).ffill().to_numpy(dtype=object)
    main_now = np.isin(SERf, list(MAIN_SERIES))
    log(f"panels: {int(isS.sum())} stocks + {int(isE.sum())} ETFs x {T} sessions {dates[0].date()} .. {dates[-1].date()}")
    ym = dates.year * 12 + dates.month
    all_me = np.flatnonzero(np.r_[ym[1:] != ym[:-1], True])        # last session of every month (the current one included)
    first_tr = np.where(traded.any(axis=0), np.argmax(traded, axis=0), T)

    # ---- returns, volatility, highs / lows, moving averages, liquidity, market cap
    R = {}
    for k in LOOK:
        with np.errstate(divide="ignore", invalid="ignore"):
            r = Cf / shift_rows(Cf, k) - 1
        R[k] = np.where((nbars > k) & alive, r, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        lr = np.log(Cf / shift_rows(Cf, 1))
    lr[~np.isfinite(lr)] = np.nan
    VOL = roll(lr, 252, "std", 120) * math.sqrt(252) * 100
    h52 = roll(Ht, 252, "max", 20)
    l52 = roll(Lt, 252, "min", 20)
    h52tt = roll(Hf, 252, "max", 200)                           # rotation page's trend-template window
    l52tt = roll(Lf, 252, "min", 200)
    S50, S150, S200 = sma(Cf, 50), sma(Cf, 150), sma(Cf, 200)
    S200m = shift_rows(S200, 21)
    S150m = shift_rows(S150, 20)
    LIQ = roll(VALt, 20, "mean", 10) / 1e7
    with np.errstate(divide="ignore", invalid="ignore"):
        shares = np.where(np.isfinite(MCR) & (MCR > 0) & np.isfinite(Cf) & (Cf > 0), MCR / Cf, np.nan)
    shares = pd.DataFrame(shares).ffill().bfill().to_numpy()
    MCAP = shares * Cf
    log(f"returns, volatility, averages ({time.time() - t0:.0f}s)")

    # ---- RS Rating (rotation / Swing Lab formula), percentile vs main-board stocks every session
    num, den = np.zeros_like(Cf), np.zeros_like(Cf)
    for k, w in [(63, 0.4), (126, 0.2), (189, 0.2), (252, 0.2)]:
        with np.errstate(divide="ignore", invalid="ignore"):
            leg = Cf / shift_rows(Cf, k)
        ok = np.isfinite(leg) & (nbars > k)
        num += np.where(ok, w * leg, 0)
        den += np.where(ok, w, 0)
    with np.errstate(divide="ignore", invalid="ignore"):
        RSRAW = np.where(den >= 0.4 - 1e-9, num / np.where(den > 0, den, 1), np.nan)
    RSRAW[~alive] = np.nan
    ref_mask = np.broadcast_to(isS, RSRAW.shape) & main_now
    RSR = pct_rank_rows(np.where(isS[None, :], RSRAW, np.nan), ref_mask)
    last = T - 1
    RSR_E = pct_vs(RSRAW[last], RSRAW[last][isS & main_now[last]])
    RSR[last, isE] = RSR_E[isE]
    if T > 1:
        RSR_E1 = pct_vs(RSRAW[last - 1], RSRAW[last - 1][isS & main_now[last - 1]])
        RSR[last - 1, isE] = RSR_E1[isE]
    log(f"RS Rating ({time.time() - t0:.0f}s)")

    # ---- trend template (8 rules, rotation formula) every session, and a daily stage-2 flag for snapshots
    with np.errstate(invalid="ignore"):
        rules = [(Cf > S150) & (Cf > S200), S150 > S200, S200 > S200m, (S50 > S150) & (S50 > S200), Cf > S50,
                 Cf >= 1.3 * l52tt, Cf >= 0.75 * h52tt, RSR >= 70]
        TT = np.zeros(Cf.shape)
        TTB = np.zeros(Cf.shape, dtype=np.int64)
        for b, r in enumerate(rules):
            TT += r
            TTB |= (r.astype(np.int64) << b)
        TT[np.isnan(S200) | np.isnan(h52tt)] = np.nan
        STG2 = (Cf >= S150) & (S150 / S150m - 1 > 0.01)

    # ---- index store: benchmarks and the Nifty 500 RS line
    ix = istore.load(start)
    IX = {}
    if len(ix):
        piv = ix.drop_duplicates(["date", "code"]).pivot(index="date", columns="code", values="close")
        piv = piv.reindex(dates).ffill()
        for code, label in BENCH:
            if code in piv.columns and piv[code].notna().sum() > 60:
                IX[code] = piv[code].to_numpy(dtype=float)
    n500 = IX.get("NIFTY500")
    if n500 is None:
        log("WARNING: Nifty 500 not in the index store; RS line and benchmarks limited")

    # RS line vs Nifty 500 (rotation formula): new 52-week high in the last 5 sessions, and the O'Neil "blue dot"
    rsnh5 = np.full(N, np.nan)
    bdot = np.full(N, np.nan)
    if n500 is not None:
        with np.errstate(divide="ignore", invalid="ignore"):
            rl = Cf / n500.reshape(-1, 1)
        rhi = roll(rl, 252, "max", 126)
        at_hi = rl >= rhi * 0.9999
        phi = roll(Hf, 252, "max", 126)
        rsnh5 = at_hi[-5:].any(axis=0).astype(float)
        bdot = (at_hi[-5:].any(axis=0) & (Cf[last] < phi[last] * 0.97)).astype(float)
        nohist = np.isnan(rhi[last])
        rsnh5[nohist] = np.nan
        bdot[nohist] = np.nan

    # Weinstein stage at the last session (rotation formula: 30-week SMA of weekly closes, 4-week slope)
    wk_id = weekly_rows(dates)
    wk_last = np.flatnonzero(np.r_[wk_id[1:] != wk_id[:-1], True])
    Cw = Cf[wk_last]
    ma30 = sma(Cw, 30)
    stage = np.full(N, np.nan)
    if len(wk_last) >= 35:
        m_now, m_4 = ma30[-1], ma30[-5]
        m_20 = ma30[-21] if len(wk_last) > 21 else ma30[0]
        with np.errstate(divide="ignore", invalid="ignore"):
            slope, prior = m_now / m_4 - 1, m_now / m_20 - 1
        px = Cw[-1]
        for i in range(N):
            if not (np.isfinite(slope[i]) and np.isfinite(px[i])):
                continue
            if slope[i] > 0.01:
                stage[i] = 2 if px[i] >= m_now[i] else 3
            elif slope[i] < -0.01:
                stage[i] = 4 if px[i] < m_now[i] else 1
            else:
                stage[i] = 3 if (np.isfinite(prior[i]) and prior[i] > 0.03) else 1

    # ---- today's universe
    liq_now = LIQ[last]
    in_any = set().union(*[lists.get(k, set()) for k, _ in INDEX_BITS if k != "FO"])
    pick = []
    for j, s in enumerate(syms):
        if not alive[last, j] or nbars[last, j] < MIN_BARS:
            continue
        if isS[j]:
            if not main_now[last, j]:
                continue
            if not (np.nan_to_num(liq_now[j]) >= LIQ_FLOOR or s in in_any):
                continue
        else:
            if not (np.nan_to_num(liq_now[j]) >= ETF_LIQ_FLOOR):
                continue
        pick.append(j)
    pick = np.array(pick, dtype=int)
    log(f"today's list: {int(isS[pick].sum())} stocks, {int(isE[pick].sum())} ETFs")

    # RS Rating by timeframe (percentile of each period's return among main-board stocks)
    refS = isS & main_now[last] & alive[last]
    rs_tf = {k: pct_vs(R[k][last], R[k][last][refS]) for k in LOOK}

    def name_of(s):
        t = tv_by.get(fnd.tv_key(s))
        return (eq_names.get(s) or names.get(s) or (t[2] if t else "") or s)[:48]

    cols = ["s", "n", "sec", "ind", "tv", "u", "k", "be", "c", "pc", "a1", "a3", "a6", "a12", "w1", "w3", "w6", "w12", "m1", "m3", "m6", "m12",
            "vol", "h52", "l52", "rs", "rsp", "rsw", "rs1", "rs3", "rs6", "rs12", "rsl", "bd", "stg", "tt", "ttb", "s50", "s150", "s200",
            "liq", "mc", "bars", "v", "pv", "pva", "rg", "vr", "pvy", "pvay", "rgy", "vry", "s50y", "tty", "rsy",
            "b1", "b3", "b6", "b12", "h52n", "l52n", "q49", "q149", "q199", "s200p", "e1", "e3", "e6", "e12"]
    rows = []
    t5, t21 = max(0, last - 5), max(0, last - 21)
    bit_of = {k: b for b, (k, _) in enumerate(INDEX_BITS)}
    for j in pick:
        s = syms[j]
        Cc = Cf[:, j]
        u = 0
        for k_, b in bit_of.items():
            if s in lists.get(k_, set()):
                u |= 1 << b
        if isS[j]:
            t = tv_by.get(fnd.tv_key(s))
            tv_ind = t[1] if t else ""
            sec = nse_sec.get(s) or ind_map.get(tv_ind) or (sec_map.get(t[0]) if t else None) or "Others"
            nm = name_of(s)
            ind = tv_ind
        else:
            nm = name_of(s)
            sec = etf_category(s, nm)
            ind = etf_theme(s, nm, sec)
        # pivots today and at the previous session
        p, pv = pivot_at(Ht[:, j], Ct[:, j], last, h52[last, j])
        py, pvy = pivot_at(Ht[:, j], Ct[:, j], last - 1, h52[last - 1, j]) if last > 0 else (None, None)
        rg, vr = box_stats(Ht[:, j], Lt[:, j], Vt[:, j], last, wk_id)
        rgy, vry = box_stats(Ht[:, j], Lt[:, j], Vt[:, j], last - 1, wk_id)
        anc = lambda k: Cc[last - k] if last - k >= 0 and nbars[last, j] > k else np.nan  # noqa: E731
        nxt = lambda k: Cc[last - k + 1] if last - k + 1 >= 0 and nbars[last, j] >= k else np.nan  # noqa: E731
        win = lambda n: Cc[max(0, last - n + 1):last + 1]  # noqa: E731
        q = lambda n: float(np.sum(win(n))) if np.isfinite(win(n)).all() and len(win(n)) == n else None  # noqa: E731
        rows.append([
            s, nm, sec, ind, fnd.tv_key(s), u, "S" if isS[j] else "E", 1 if SERf[last, j] == "BE" else 0,
            sig(Cc[last]), sig(Cc[last - 1]) if last > 0 else None,
            sig(anc(21)), sig(anc(63)), sig(anc(126)), sig(anc(252)),
            bps(R[21][t5, j]), bps(R[63][t5, j]), bps(R[126][t5, j]), bps(R[252][t5, j]),
            bps(R[21][t21, j]), bps(R[63][t21, j]), bps(R[126][t21, j]), bps(R[252][t21, j]),
            r2(VOL[last, j], 1), sig(h52[last, j]), sig(l52[last, j]),
            r2(RSR[last, j], 0), r2(RSR[last - 1, j], 0) if last > 0 else None, r2(RSR[t5, j], 0),
            r2(rs_tf[21][j], 0), r2(rs_tf[63][j], 0), r2(rs_tf[126][j], 0), r2(rs_tf[252][j], 0),
            r2(rsnh5[j], 0), r2(bdot[j], 0), r2(stage[j], 0), r2(TT[last, j], 0), int(TTB[last, j]) if np.isfinite(TT[last, j]) else None,
            sig(S50[last, j]), sig(S150[last, j]), sig(S200[last, j]),
            r2(liq_now[j], 2), r2(MCAP[last, j], 0), int(nbars[last, j]), int(V[last, j]) if traded[last, j] else None,
            sig(pv), (last - p) if p is not None else None, r2(rg, 1), r2(vr, 0),
            sig(pvy), (last - 1 - py) if py is not None else None, r2(rgy, 1), r2(vry, 0),
            sig(S50[last - 1, j]) if last > 0 else None, r2(TT[last - 1, j], 0) if last > 0 else None, r2(RSR[last - 1, j], 0) if last > 0 else None,
            sig(nxt(21)), sig(nxt(63)), sig(nxt(126)), sig(nxt(252)),
            sig(np.nanmax(Ht[max(0, last - 250):last + 1, j]) if np.isfinite(Ht[max(0, last - 250):last + 1, j]).any() else np.nan),
            sig(np.nanmin(Lt[max(0, last - 250):last + 1, j]) if np.isfinite(Lt[max(0, last - 250):last + 1, j]).any() else np.nan),
            r2(q(49), 2), r2(q(149), 2), r2(q(199), 2), sig(S200[last - 20, j]) if last >= 20 else None,
            *[sig(Cc[all_me[-1 - k]]) if len(all_me) > k and first_tr[j] <= all_me[-1 - k] else None for k in (1, 3, 6, 12)],
        ])
    log(f"today's rows ({time.time() - t0:.0f}s)")

    # ---- market state (Nifty 500 trend, breadth of today's stock list)
    sp = pick[isS[pick]]
    with np.errstate(invalid="ignore"):
        a50 = float(np.mean(Cf[last, sp] > S50[last, sp]) * 100) if len(sp) else None
        a200 = float(np.mean(Cf[last, sp] > S200[last, sp]) * 100) if len(sp) else None
        tt8 = float(np.mean(np.nan_to_num(TT[last, sp]) >= 8) * 100) if len(sp) else None
    market = {"date": str(dates[last].date()), "breadth50": r2(a50, 1), "breadth200": r2(a200, 1), "tt8": r2(tt8, 1)}
    if n500 is not None:
        n_s50, n_s200 = sma(n500.reshape(-1, 1), 50)[:, 0], sma(n500.reshape(-1, 1), 200)[:, 0]
        c_, s5, s2 = n500[last], n_s50[last], n_s200[last]
        if c_ > s2:
            reg = ("Uptrend" if s5 > s2 else "Recovery") if c_ > s5 else "Pullback"
        else:
            reg = "Recovery" if c_ > s5 else "Downtrend"
        market.update({"n500": r2(c_, 2), "n500_chg": r2((c_ / n500[last - 1] - 1) * 100, 2), "n500_s50": r2(s5, 2), "n500_s200": r2(s2, 2),
                       "regime": reg, "n500_1m": r2((c_ / n500[last - 21] - 1) * 100, 1), "n500_3m": r2((c_ / n500[last - 63] - 1) * 100, 1),
                       "n500_6m": r2((c_ / n500[last - 126] - 1) * 100, 1), "n500_12m": r2((c_ / n500[last - 252] - 1) * 100, 1) if last >= 252 else None})

    # ---- month-end snapshots (point in time). Returns here are month-end to month-end (1, 3, 6 and 12 month-ends back),
    # exactly as Market Strength's month-end views and backtest compute them (checked on its "End of Aug 2026" table).
    MR = {}
    for k in (1, 3, 6, 12):
        out = np.full((len(all_me), N), np.nan)
        for pos in range(k, len(all_me)):
            a, t = all_me[pos - k], all_me[pos]
            with np.errstate(divide="ignore", invalid="ignore"):
                r = Cf[t] / Cf[a] - 1
            out[pos] = np.where((first_tr <= a) & np.isfinite(r), r, np.nan)
        MR[k] = out
    me_pos = {int(t): pos for pos, t in enumerate(all_me)}
    me = all_me[all_me <= T - 2]                                   # month-ends that already have a fill session
    first_ok = None
    for t in me:
        if np.isfinite(MR[6][me_pos[int(t)]][isS]).sum() >= 300:
            first_ok = t
            break
    me = me[me >= first_ok] if first_ok is not None else me[:0]
    snaps, hsyms, hidx = [], [], {}

    def hj(j):
        if j not in hidx:
            hidx[j] = len(hsyms)
            hsyms.append(j)
        return hidx[j]

    for n_, t in enumerate(me):
        x = t + 1                                                  # fill: the next session's close
        x_next = me[n_ + 1] + 1 if n_ + 1 < len(me) else None
        ok = isS & main_now[t] & alive[t] & (nbars[t] >= MIN_BARS) & (np.nan_to_num(LIQ[t]) >= SNAP_LIQ_FLOOR) & np.isfinite(Cf[x])
        js = np.flatnonzero(ok)
        rec = {k: [] for k in ("j", "r1", "r3", "r6", "r12", "v", "fh", "fl", "tt", "lq", "mc", "px", "xp", "nx", "rs")}
        for j in js:
            xp = Cf[x, j]
            if x_next is not None:
                nx = Cf[x_next, j] / xp - 1 if np.isfinite(Cf[x_next, j]) else np.nan
            else:
                nx = np.nan
            fl = (1 if Cf[t, j] > S200[t, j] else 0) | (2 if Cf[t, j] > S50[t, j] else 0) | (4 if SERf[t, j] == "BE" else 0) | (8 if STG2[t, j] else 0)
            pos = me_pos[int(t)]
            rec["j"].append(hj(j))
            rec["r1"].append(bps(MR[1][pos, j])); rec["r3"].append(bps(MR[3][pos, j])); rec["r6"].append(bps(MR[6][pos, j])); rec["r12"].append(bps(MR[12][pos, j]))
            rec["v"].append(i10(VOL[t, j])); rec["fh"].append(i10((Cf[t, j] / h52[t, j] - 1) * 100) if np.isfinite(h52[t, j]) else None)
            rec["fl"].append(fl); rec["tt"].append(int(TT[t, j]) if np.isfinite(TT[t, j]) else None)
            rec["lq"].append(i10(LIQ[t, j])); rec["mc"].append(int(round(MCAP[t, j])) if np.isfinite(MCAP[t, j]) else None)
            rec["px"].append(sig(Cf[t, j])); rec["xp"].append(sig(xp)); rec["nx"].append(bps(nx)); rec["rs"].append(int(RSR[t, j]) if np.isfinite(RSR[t, j]) else None)
        rec["d"] = str(dates[t].date())
        rec["x"] = str(dates[x].date())
        rec["xn"] = str(dates[x_next].date()) if x_next is not None else None
        rec["n"] = int(len(js))
        snaps.append(rec)
    # the open period after the last month-end: return from its fill to the latest close (marks the open positions)
    if snaps:
        t = me[-1]
        x = t + 1
        hj_inv = {v: k for k, v in hidx.items()}
        snaps[-1]["nxn"] = [bps(Cf[last, hj_inv[h]] / Cf[x, hj_inv[h]] - 1) if np.isfinite(Cf[last, hj_inv[h]]) else None for h in snaps[-1]["j"]]
    bench = {}
    for code, label in BENCH:
        a = IX.get(code)
        if a is None:
            continue
        fills = [sig(a[t + 1]) for t in me]
        trend = {}
        for n in (50, 100, 200):
            s_ = sma(a.reshape(-1, 1), n)[:, 0]
            trend[str(n)] = [bps(a[t] / s_[t] - 1) for t in me]
        bench[code] = {"label": label, "fill": fills, "last": sig(a[last]), "trend": trend,
                       "now": {str(n): bps(a[last] / sma(a.reshape(-1, 1), n)[last, 0] - 1) for n in (50, 100, 200)},
                       "first": str(dates[int(np.flatnonzero(np.isfinite(a))[0])].date())}
    hist_syms = []
    for j in hsyms:
        s = syms[j]
        t = tv_by.get(fnd.tv_key(s))
        sec = nse_sec.get(s) or (ind_map.get(t[1]) if t else None) or (sec_map.get(t[0]) if t else None) or "Others"
        hist_syms.append([s, name_of(s), sec])
    log(f"{len(snaps)} month-end snapshots {snaps[0]['d'] if snaps else '-'} .. {snaps[-1]['d'] if snaps else '-'}, "
        f"{len(hist_syms)} stocks ({time.time() - t0:.0f}s)")

    # ---- chart shards: daily bars (last DAILY_BARS sessions) and weekly bars (all history)
    sh_count = 0
    if not args.no_charts:
        hdir = site / "mo-hist"
        hdir.mkdir(parents=True, exist_ok=True)
        for old in hdir.glob("h*.js"):
            old.unlink()
        shards = {k: {} for k in range(SHARDS)}
        d0 = max(0, T - DAILY_BARS)
        wk_first = np.r_[True, wk_id[1:] != wk_id[:-1]]
        wstart = np.flatnonzero(wk_first)
        wend = np.r_[wstart[1:] - 1, T - 1]
        for j in pick:
            s = syms[j]
            first = int(np.flatnonzero(traded[:, j])[0])
            i0 = max(d0, first)
            daily = enc_bars(O[i0:, j], H[i0:, j], L[i0:, j], Ct[i0:, j], V[i0:, j])
            wo, wh, wl, wc, wv, wt = [], [], [], [], [], []
            for a, b in zip(wstart, wend):
                if b < first:
                    continue
                m = traded[a:b + 1, j]
                if not m.any():
                    continue
                ii = np.flatnonzero(m) + a
                wo.append(O[ii[0], j]); wh.append(np.max(H[ii, j])); wl.append(np.min(L[ii, j])); wc.append(C[ii[-1], j]); wv.append(np.sum(V[ii, j]))
                wt.append(int(ii[-1]))
            weekly = enc_bars(np.array(wo), np.array(wh), np.array(wl), np.array(wc), np.array(wv))
            weekly["t"] = [wt[0]] + [b - a for a, b in zip(wt[:-1], wt[1:])] if wt else []
            shards[shard_of(s)][s] = {"i0": i0, "d": daily, "w": weekly}
        for k, obj in shards.items():
            (hdir / f"h{k:03d}.js").write_text(f"window.MO_HIST_CB({k},{dumps({'s': obj})});\n", encoding="utf-8")
        size = sum((hdir / f"h{k:03d}.js").stat().st_size for k in range(SHARDS)) / 1e6
        sh_count = SHARDS
        log(f"wrote {SHARDS} chart shards in mo-hist/ ({size:.1f} MB, {time.time() - t0:.0f}s)")

    # ---- write
    sectors = sorted({r[2] for r in rows if r[6] == "S"})
    etf_cats = [c for c, _ in ETF_RULES] + ["Other"]
    nxt_session = bd.next_weekday(dates[last])
    out = {
        "meta": {"generated": now.strftime("%Y-%m-%d %H:%M IST"), "nse_date": str(nse_date.date()), "version": VERSION,
                 "first": str(dates[0].date()), "dates": [d.strftime("%Y-%m-%d") for d in dates], "next": str(nxt_session.date()),
                 "liq_floor": LIQ_FLOOR, "etf_floor": ETF_LIQ_FLOOR, "snap_floor": SNAP_LIQ_FLOOR, "min_bars": MIN_BARS,
                 "shards": sh_count, "daily_bars": DAILY_BARS, "t5": str(dates[t5].date()), "t21": str(dates[t21].date()),
                 "adjust_events": int(len(events)), "index_bits": [[k, lbl] for k, lbl in INDEX_BITS], "etf_cats": etf_cats,
                 "snap_first": snaps[0]["d"] if snaps else None, "snap_last": snaps[-1]["d"] if snaps else None, "snaps": len(snaps),
                 "snap_dates": [x["d"] for x in snaps], "snap_fills": [x["x"] for x in snaps]},
        "cols": cols, "rows": rows, "sectors": sectors, "market": market,
        "n500": [sig(x) for x in n500] if n500 is not None else None,
    }
    site.mkdir(parents=True, exist_ok=True)
    (site / "momentum-data.js").write_text("window.MO_DATA=" + dumps(out) + ";\n", encoding="utf-8")
    hist = {"meta": {"generated": out["meta"]["generated"], "nse_date": out["meta"]["nse_date"], "floor": SNAP_LIQ_FLOOR,
                     "last": str(dates[last].date())},
            "syms": hist_syms, "snaps": snaps, "bench": bench}
    (site / "momentum-hist.js").write_text("window.MO_HISTORY=" + dumps(hist) + ";\n", encoding="utf-8")
    log(f"wrote momentum-data.js ({(site / 'momentum-data.js').stat().st_size / 1e6:.2f} MB) and momentum-hist.js "
        f"({(site / 'momentum-hist.js').stat().st_size / 1e6:.2f} MB) in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
