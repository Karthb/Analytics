"""
Research Desk page data: an investment-committee style report for every liquid NSE stock, built by fixed rules.

    python scripts/build_research.py                     # NSE store + TradingView fundamentals + NSE filings lists
    python scripts/build_research.py --no-download       # no NSE filings refresh (uses what is stored)
    python scripts/build_research.py --tv-json FILE      # testing: TradingView answer saved as JSON(.gz)

Writes
  site/research-data.js    one row per stock: the five price-independent section scores, the veto, and every input the
                           page needs to value the stock at the latest price (scenario growth, margins, exit multiples ...)
  site/rd-hist/hNN.js      per-stock report file (5-year tables, score components, governance events, peers, technicals,
                           risks, monitoring list), loaded when a report is opened

Nine sections follow the research brief: business quality, financial health, management & governance, growth,
valuation, competitive positioning, technical structure, risks and the verdict. Sections 1-4 and 6 are scored here;
valuation, the weighted total and the decision are worked out by the page from the latest price, so they stay
right during market hours. Candles come from the Momentum page's chart files (site/mo-hist).

Sources: NSE bhavcopy store (prices), TradingView's screener feed (financials, unofficial), NSE corporate-filings
lists (shareholding, announcements, credit ratings, result filings, surveillance). Every figure is tagged
R = reported by the source, C = calculated here, A = an assumption of this model.
Educational research, not investment advice.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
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
import build_momentum as bm  # noqa: E402  (same store loader, universe rule and chart files as the Momentum page)
import build_swinglab as sl  # noqa: E402
import fundamentals as fnd  # noqa: E402
import nse_data as nse  # noqa: E402
import nse_indices as ni  # noqa: E402
import nse_research as nr  # noqa: E402
import sl_industries as IND  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
IST = ZoneInfo("Asia/Kolkata")
VERSION = "1.0"
SHARDS = 128
WEIGHTS = {"biz": 20, "fin": 20, "gov": 15, "gro": 15, "val": 20, "comp": 10}     # the brief's weighting
ANCHOR_G = 10.0          # long-run nominal growth every scenario fades towards (% a year)  [assumption]
TERMINAL_G = 5.0         # growth after year 5 in the cash-flow model (%)                    [assumption]
GSEC_DEFAULT = 6.8       # India 10-year yield used if the live reading is missing (%)
PEER_FLOOR = 5e9         # Rs 500 cr market cap: industry medians and percentile ranks use companies above this

LENDERS = {"Major Banks", "Regional Banks", "Savings Banks", "Finance/Rental/Leasing", "Financial Conglomerates"}
INSURERS = {"Life/Health Insurance", "Multi-Line Insurance", "Property/Casualty Insurance", "Specialty Insurance"}
CYCLICAL = {"Energy Minerals", "Non-Energy Minerals", "Process Industries", "Industrial Services", "Transportation", "Producer Manufacturing"}
MIXED = {"Consumer Durables", "Distribution Services", "Finance", "Electronic Technology", "Miscellaneous"}

TV_COLS = [
    "name", "description", "type", "sector", "industry", "close", "market_cap_basic", "first_bar_time", "indexes",
    "Perf.Y", "Perf.3Y", "Perf.5Y", "beta_1_year",
    "price_earnings_ttm", "price_book_fq", "price_sales_current", "enterprise_value_current", "enterprise_value_ebitda_ttm",
    "dividends_yield_current", "book_value_per_share_fq", "book_value_per_share_fy",
    "total_revenue_ttm", "total_revenue_fy", "gross_profit_ttm", "ebitda_ttm", "ebitda_fy", "ebit_ttm", "oper_income_ttm",
    "net_income_ttm", "net_income_fy", "earnings_per_share_diluted_ttm", "earnings_per_share_diluted_fy",
    "gross_margin_ttm", "operating_margin_ttm", "ebitda_margin_ttm", "ebitda_margin_fy", "net_margin_ttm", "net_margin_fy",
    "return_on_equity_fy", "return_on_equity_fq", "return_on_assets_fy", "return_on_assets_fq", "return_on_invested_capital_fy",
    "return_on_capital_employed_fy", "return_on_capital_employed_fq",
    "total_revenue_yoy_growth_ttm", "total_revenue_yoy_growth_fy", "total_revenue_yoy_growth_fq", "net_income_yoy_growth_ttm",
    "net_income_yoy_growth_fy", "net_income_yoy_growth_fq", "ebitda_yoy_growth_ttm", "earnings_per_share_diluted_yoy_growth_ttm",
    "sustainable_growth_rate_fy", "capital_expenditures_yoy_growth_fy",
    "cash_f_operating_activities_fy", "cash_f_investing_activities_fy", "cash_f_financing_activities_fy", "free_cash_flow_fy",
    "capital_expenditures_fy", "total_cash_dividends_paid_fy", "dividend_payout_ratio_fy", "share_buyback_ratio_fy",
    "dps_common_stock_prim_issue_fy", "continuous_dividend_payout", "continuous_dividend_growth",
    "total_assets_fq", "total_assets_fy", "total_equity_fq", "total_equity_fy", "total_liabilities_fq", "total_debt_fq", "total_debt_fy",
    "net_debt_fq", "net_debt_fy", "cash_n_short_term_invest_fq", "total_current_assets_fq", "total_current_liabilities_fq",
    "working_capital_fq", "goodwill_fq", "debt_to_equity_fq", "debt_to_equity_fy", "net_debt_to_ebitda_fq", "net_debt_to_ebitda_fy",
    "current_ratio_fq", "quick_ratio_fq", "interst_cover_fy", "interst_cover_ttm", "ebitda_interst_cover_ttm",
    "effective_interest_rate_on_debt_fy", "total_assets_to_equity_fq",
    "asset_turnover_fy", "invent_turnover_fy", "invent_turnover_current", "receivables_turnover_fy", "receivables_turnover_fq",
    "fixed_assets_turnover_fy", "number_of_employees",
    "piotroski_f_score_fy", "altman_z_score_ttm", "altman_z_score_fy", "sloan_ratio_fy", "sloan_ratio_ttm", "zmijewski_score_fy",
    "total_shares_outstanding_fundamental", "float_shares_percent_current", "number_of_shareholders",
    "earnings_per_share_forecast_next_fy", "revenue_forecast_next_fy", "price_target_average", "price_target_median",
    "price_target_high", "price_target_low", "recommendation_buy", "recommendation_over", "recommendation_hold",
    "recommendation_under", "recommendation_sell", "recommendation_total", "net_income_estimate_fy",
    "fiscal_period_current", "fiscal_period_fy", "fiscal_period_end_fy", "fiscal_period_end_fq", "earnings_release_date",
    "earnings_release_next_date",
    "fiscal_period_fy_h", "total_revenue_fy_h", "net_income_fy_h", "ebitda_fy_h", "earnings_per_share_diluted_fy_h", "gross_profit_fy_h",
    "total_debt_fy_h", "total_assets_fy_h", "free_cash_flow_fy_h", "capital_expenditures_unchanged_fy_h", "dps_common_stock_prim_issue_fy_h",
    "total_revenue_fq_h", "net_income_fq_h", "ebitda_fq_h", "earnings_per_share_diluted_fq_h", "total_debt_fq_h",
    "earnings_fq_h",
]


def log(msg: str) -> None:
    print(f"[research] {msg}", flush=True)


# --------------------------------------------------------------------------- small helpers
def num(x):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def cr(x):
    f = num(x)
    return None if f is None else f / 1e7


def r1(x, nd=1):
    f = num(x)
    return None if f is None else round(f, nd)


def sig(x, n=4):
    f = num(x)
    if f is None:
        return None
    if f == 0:
        return 0.0
    d = n - 1 - int(math.floor(math.log10(abs(f))))
    return round(f, d) if d > 0 else float(int(round(f, d)))


def lin(v, lo, hi):
    """0-10 score, linear between lo (0) and hi (10); works with lo > hi for 'lower is better'."""
    v = num(v)
    if v is None:
        return None
    return round(min(10.0, max(0.0, (v - lo) / (hi - lo) * 10)), 2)


def clip(v, a, b):
    return max(a, min(b, v))


def hist(q, key, n=None):
    """A TradingView history array (newest first) -> oldest-first list of floats / None."""
    a = q.get(key)
    if not isinstance(a, list):
        return []
    a = [num(x) for x in (a[:n] if n else a)]
    return a[::-1]


def cagr(a, b, years):
    if a is None or b is None or a <= 0 or b <= 0 or years <= 0:
        return None
    return ((b / a) ** (1 / years) - 1) * 100


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def med(xs):
    xs = [x for x in xs if x is not None]
    return float(np.median(xs)) if xs else None


def pct_rank(v, pool, higher_better=True):
    """Percentile (0-100) of v within pool."""
    pool = [x for x in pool if x is not None]
    if v is None or len(pool) < 4:
        return None
    below = sum(1 for x in pool if x < v) + 0.5 * sum(1 for x in pool if x == v)
    p = below / len(pool) * 100
    return p if higher_better else 100 - p


def fmt_cr(x):
    x = num(x)
    if x is None:
        return "n/a"
    if abs(x) >= 1e5:
        return f"₹{x / 1e5:,.2f} lakh cr"
    return f"₹{x:,.0f} cr"


def pc(x, nd=1, sign=False):
    x = num(x)
    if x is None:
        return "n/a"
    return f"{x:+.{nd}f}%" if sign else f"{x:.{nd}f}%"


def comp(label, value, score, weight, basis, note=""):
    return {"k": label, "v": value, "s": score, "w": weight, "b": basis, "n": note}


def section(parts, min_cov=0.45):
    """Weighted mean of the components that have a score; None if too little of the weight is covered."""
    tot = sum(p["w"] for p in parts)
    have = [p for p in parts if p["s"] is not None]
    cov = sum(p["w"] for p in have)
    if not tot or cov / tot < min_cov:
        return None
    return round(sum(p["s"] * p["w"] for p in have) / cov, 1)


def month_end(d: pd.Timestamp, back: int) -> pd.Timestamp:
    """End of the month `back` months before d's month."""
    return (d + pd.offsets.MonthEnd(0)) - pd.offsets.MonthEnd(back) if back else d + pd.offsets.MonthEnd(0)


# --------------------------------------------------------------------------- TradingView
def fetch_tv(session) -> dict | None:
    payload = {"filter": [{"left": "exchange", "operation": "equal", "right": "NSE"}, {"left": "type", "operation": "equal", "right": "stock"}],
               "options": {"lang": "en"}, "markets": ["india"], "symbols": {"query": {"types": []}, "tickers": []},
               "columns": TV_COLS, "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"}, "range": [0, 10000]}
    for attempt in (1, 2):
        try:
            data = sl.tv_post(session, fnd.TV_SCAN_URL, payload)
            if data:
                return _tv_rows(TV_COLS, data)
        except Exception as exc:
            log(f"TradingView fundamentals attempt {attempt} failed ({exc})")
            time.sleep(5)
    return None


def _tv_rows(cols, data) -> dict:
    out = {}
    for it in data:
        d = it.get("d") or []
        out[str(it.get("s", "")).split(":", 1)[-1]] = {k: (d[i] if i < len(d) else None) for i, k in enumerate(cols)}
    return out


def load_tv_json(path: str) -> dict:
    p = Path(path)
    raw = gzip.decompress(p.read_bytes()) if p.suffix == ".gz" else p.read_bytes()
    j = json.loads(raw)
    if isinstance(j, dict) and "columns" in j and "data" in j:
        return _tv_rows(j["columns"], j["data"])
    return j


def fetch_gsec(session) -> float | None:
    url = fnd.TV_SCAN_URL.rsplit("/", 2)[0] + "/global/scan"
    try:
        data = sl.tv_post(session, url, {"symbols": {"tickers": ["TVC:IN10Y"], "query": {"types": []}}, "columns": ["close"]})
        v = num((data[0].get("d") or [None])[0]) if data else None
        return v if v and 3 < v < 12 else None
    except Exception as exc:
        log(f"10-year yield unavailable ({exc})")
        return None


# --------------------------------------------------------------------------- facts from one TradingView row
def facts(q: dict) -> dict:
    """Numbers used everywhere else. Money in Rs crore, ratios in % unless the name says otherwise."""
    F = {}
    sec, ind = q.get("sector") or "", q.get("industry") or ""
    F["sector"], F["industry"], F["name"] = sec, ind, (q.get("description") or q.get("name") or "")
    F["mcap"] = cr(q.get("market_cap_basic"))
    F["px"] = num(q.get("close"))
    F["ebitda_ttm"] = cr(q.get("ebitda_ttm"))
    F["fin"] = (ind in LENDERS or ind in INSURERS) or (sec == "Finance" and F["ebitda_ttm"] is None and "Real Estate" not in ind)
    F["bank"] = ind in LENDERS
    F["cyc"] = "cyclical" if sec in CYCLICAL else "mixed" if sec in MIXED else "structural"

    # ---- annual history (oldest first, up to 8 years)
    N = 8
    yrs = hist(q, "fiscal_period_fy_h", N)
    A = {k: hist(q, f, N) for k, f in (("rev", "total_revenue_fy_h"), ("pat", "net_income_fy_h"), ("ebitda", "ebitda_fy_h"),
                                       ("eps", "earnings_per_share_diluted_fy_h"), ("gp", "gross_profit_fy_h"), ("debt", "total_debt_fy_h"),
                                       ("assets", "total_assets_fy_h"), ("fcf", "free_cash_flow_fy_h"),
                                       ("capex", "capital_expenditures_unchanged_fy_h"), ("dps", "dps_common_stock_prim_issue_fy_h"))}
    n = len(yrs)
    for k in A:
        a = A[k][-n:] if n else []
        a = [None] * (n - len(a)) + a
        A[k] = a if k in ("eps", "dps") else [None if x is None else x / 1e7 for x in a]
    # drop leading years with no revenue and no profit
    first = next((i for i in range(n) if A["rev"][i] is not None or A["pat"][i] is not None), n)
    yrs = yrs[first:]
    for k in A:
        A[k] = A[k][first:]
    n = len(yrs)
    fye = num(q.get("fiscal_period_end_fy"))
    fy_last = num(q.get("fiscal_period_fy"))
    end = pd.Timestamp(int(fye), unit="s") if fye else None
    off = (end.year - int(fy_last)) if (end is not None and fy_last) else 1
    F["fy_end"] = end
    F["fy_month"] = end.month if end is not None else 3
    F["fy"] = [f"FY{(int(y) + off) % 100:02d}" if y is not None else "" for y in yrs]
    F["A"] = A
    F["ny"] = n
    A["cfo"] = [None if (A["fcf"][i] is None or A["capex"][i] is None) else A["fcf"][i] + abs(A["capex"][i]) for i in range(n)]
    A["em"] = [None if (A["ebitda"][i] is None or not A["rev"][i]) else A["ebitda"][i] / A["rev"][i] * 100 for i in range(n)]
    A["nm"] = [None if (A["pat"][i] is None or not A["rev"][i]) else A["pat"][i] / A["rev"][i] * 100 for i in range(n)]
    A["roa"] = []
    for i in range(n):
        a1, a0 = A["assets"][i], A["assets"][i - 1] if i else None
        avg = (a1 + a0) / 2 if (a1 and a0) else a1
        A["roa"].append(None if (A["pat"][i] is None or not avg) else A["pat"][i] / avg * 100)

    def last(k, back=0):
        a = A[k]
        return a[-1 - back] if len(a) > back else None

    for k, nm_ in (("rev", "rev"), ("pat", "pat"), ("ebitda", "ebitda"), ("eps", "eps")):
        F[f"{nm_}_c5"] = cagr(last(k, 5), last(k), 5) if n >= 6 else None
        F[f"{nm_}_c3"] = cagr(last(k, 3), last(k), 3) if n >= 4 else None
    l5 = lambda k: [x for x in A[k][-5:]]  # noqa: E731
    F["em_avg5"], F["nm_avg5"], F["roa_avg5"] = mean(l5("em")), mean(l5("nm")), mean(l5("roa"))
    ems = [x for x in l5("em") if x is not None]
    F["em_cv"] = (float(np.std(ems)) / abs(float(np.mean(ems)))) if len(ems) >= 4 and abs(float(np.mean(ems))) > 1e-9 else None
    nms = [x for x in l5("nm") if x is not None]
    F["nm_sd"] = float(np.std(nms)) if len(nms) >= 4 else None
    rv = A["rev"]
    gr = [None if (rv[i] is None or not rv[i - 1] or rv[i - 1] <= 0) else (rv[i] / rv[i - 1] - 1) * 100 for i in range(1, n)]
    F["rev_g"] = gr
    g5 = [x for x in gr[-5:] if x is not None]
    F["g_up"], F["g_n"] = sum(1 for x in g5 if x > 0), len(g5)
    F["g_worst"] = min(g5) if g5 else None
    p6 = [x for x in A["pat"][-6:] if x is not None]
    F["loss_years"] = sum(1 for x in p6 if x < 0)
    F["pat_up"] = sum(1 for i in range(max(1, n - 5), n) if A["pat"][i] is not None and A["pat"][i - 1] is not None and A["pat"][i] > A["pat"][i - 1])

    # ---- latest year / twelve months
    F["rev_ttm"], F["pat_ttm"] = cr(q.get("total_revenue_ttm")), cr(q.get("net_income_ttm"))
    F["rev_fy"], F["pat_fy"], F["ebitda_fy"] = cr(q.get("total_revenue_fy")), cr(q.get("net_income_fy")), cr(q.get("ebitda_fy"))
    F["eps_ttm"], F["eps_fy"] = num(q.get("earnings_per_share_diluted_ttm")), num(q.get("earnings_per_share_diluted_fy"))
    if F["rev_ttm"] is None:
        F["rev_ttm"] = F["rev_fy"]
    if F["pat_ttm"] is None:
        F["pat_ttm"] = F["pat_fy"]
    if F["eps_ttm"] is None:
        F["eps_ttm"] = F["eps_fy"]
    F["nm_ttm"] = (F["pat_ttm"] / F["rev_ttm"] * 100) if (F["pat_ttm"] is not None and F["rev_ttm"]) else num(q.get("net_margin_ttm"))
    F["em_ttm"] = num(q.get("ebitda_margin_ttm")) if num(q.get("ebitda_margin_ttm")) is not None else num(q.get("ebitda_margin_fy"))
    F["gm_ttm"], F["om_ttm"] = num(q.get("gross_margin_ttm")), num(q.get("operating_margin_ttm"))
    ebit = cr(q.get("ebit_ttm")) if cr(q.get("ebit_ttm")) is not None else cr(q.get("oper_income_ttm"))
    F["ebit_ttm"] = ebit
    # profit with an operating loss, or profit larger than EBITDA, comes from outside operations (one-off gains, write-backs)
    F["one_off"] = bool(not F["fin"] and F["pat_ttm"] is not None and F["pat_ttm"] > 0 and ((ebit is not None and ebit <= 0) or (F["ebitda_ttm"] is not None and F["pat_ttm"] > 0.9 * F["ebitda_ttm"])))
    for k, f in (("roe", "return_on_equity_fy"), ("roe_q", "return_on_equity_fq"), ("roa", "return_on_assets_fy"), ("roa_q", "return_on_assets_fq"),
                 ("roce", "return_on_capital_employed_fy"), ("roce_q", "return_on_capital_employed_fq"), ("roic", "return_on_invested_capital_fy"),
                 ("g_rev_ttm", "total_revenue_yoy_growth_ttm"), ("g_rev_q", "total_revenue_yoy_growth_fq"), ("g_pat_ttm", "net_income_yoy_growth_ttm"),
                 ("g_pat_q", "net_income_yoy_growth_fq"), ("g_ebitda_ttm", "ebitda_yoy_growth_ttm"), ("g_eps_ttm", "earnings_per_share_diluted_yoy_growth_ttm"),
                 ("sgr", "sustainable_growth_rate_fy"), ("g_capex", "capital_expenditures_yoy_growth_fy"),
                 ("de", "debt_to_equity_fq"), ("nd_ebitda", "net_debt_to_ebitda_fq"), ("cur", "current_ratio_fq"), ("icov", "interst_cover_ttm"),
                 ("icov_fy", "interst_cover_fy"), ("pio", "piotroski_f_score_fy"), ("sloan", "sloan_ratio_fy"), ("altman", "altman_z_score_ttm"),
                 ("zmij", "zmijewski_score_fy"), ("rt_fy", "receivables_turnover_fy"), ("rt_q", "receivables_turnover_fq"),
                 ("it_fy", "invent_turnover_fy"), ("it_q", "invent_turnover_current"), ("at", "asset_turnover_fy"), ("lev", "total_assets_to_equity_fq"),
                 ("payout", "dividend_payout_ratio_fy"), ("div_years", "continuous_dividend_payout"), ("div_growth_years", "continuous_dividend_growth"),
                 ("float", "float_shares_percent_current"), ("pe", "price_earnings_ttm"), ("pb", "price_book_fq"), ("ps", "price_sales_current"),
                 ("ev_ebitda", "enterprise_value_ebitda_ttm"), ("dy", "dividends_yield_current"), ("bv", "book_value_per_share_fq"),
                 ("beta", "beta_1_year"), ("int_rate", "effective_interest_rate_on_debt_fy"), ("buyback", "share_buyback_ratio_fy")):
        F[k] = num(q.get(f))
    if F["roe"] is None:
        F["roe"] = F["roe_q"]
    if F["icov"] is None:
        F["icov"] = F["icov_fy"]
    if F["altman"] is None:
        F["altman"] = num(q.get("altman_z_score_fy"))
    if F["nd_ebitda"] is None:
        F["nd_ebitda"] = num(q.get("net_debt_to_ebitda_fy"))
    for k, f in (("cfo", "cash_f_operating_activities_fy"), ("fcf", "free_cash_flow_fy"), ("capex", "capital_expenditures_fy"),
                 ("divs", "total_cash_dividends_paid_fy"), ("assets", "total_assets_fq"), ("equity", "total_equity_fq"), ("debt", "total_debt_fq"),
                 ("net_debt", "net_debt_fq"), ("cash", "cash_n_short_term_invest_fq"), ("goodwill", "goodwill_fq"), ("ev", "enterprise_value_current"),
                 ("wc", "working_capital_fq")):
        F[k] = cr(q.get(f))
    if F["assets"] is None:
        F["assets"] = cr(q.get("total_assets_fy"))
    if F["equity"] is None:
        F["equity"] = cr(q.get("total_equity_fy"))
    if F["debt"] is None:
        F["debt"] = cr(q.get("total_debt_fy"))
    if F["net_debt"] is None:
        F["net_debt"] = cr(q.get("net_debt_fy"))
    F["shares"] = num(q.get("total_shares_outstanding_fundamental"))
    if F["bv"] is None:
        F["bv"] = num(q.get("book_value_per_share_fy"))
    F["dd_fy"] = 365 / F["rt_fy"] if F["rt_fy"] and F["rt_fy"] > 0 else None        # debtor days
    F["dd_q"] = 365 / F["rt_q"] if F["rt_q"] and F["rt_q"] > 0 else None
    F["id_fy"] = 365 / F["it_fy"] if F["it_fy"] and F["it_fy"] > 0 else None        # inventory days (on cost of goods)
    F["id_q"] = 365 / F["it_q"] if F["it_q"] and F["it_q"] > 0 else None
    F["cfo_pat"] = F["cfo"] / F["pat_fy"] if (F["cfo"] is not None and F["pat_fy"] and F["pat_fy"] > 0) else None

    # ---- five-year sums: cash conversion, capital allocation
    k5 = min(5, n)
    s = lambda k: (sum(x for x in A[k][-k5:] if x is not None) if k5 and any(x is not None for x in A[k][-k5:]) else None)  # noqa: E731
    F["k5"] = k5
    F["pat5"], F["fcf5"], F["capex5"], F["cfo5"], F["ebitda5"] = s("pat"), s("fcf"), s("capex"), s("cfo"), s("ebitda")
    F["fcf_pat5"] = F["fcf5"] / F["pat5"] if (F["fcf5"] is not None and F["pat5"] and F["pat5"] > 0) else None
    F["cfo_ebitda5"] = F["cfo5"] / F["ebitda5"] if (F["cfo5"] is not None and F["ebitda5"] and F["ebitda5"] > 0) else None
    F["fcf_pos"] = sum(1 for x in A["fcf"][-5:] if x is not None and x > 0)
    F["fcf_n"] = sum(1 for x in A["fcf"][-5:] if x is not None)
    eps5 = [(A["eps"][i], A["dps"][i]) for i in range(max(0, n - 5), n)]
    se, sd = sum(e for e, d in eps5 if e is not None and e > 0), sum((d or 0) for e, d in eps5 if e is not None and e > 0)
    F["payout5"] = sd / se * 100 if se > 0 else None
    # share count change implied by profit vs earnings per share (5 years)
    F["dilution5"] = None
    if n >= 6 and all(x is not None and x > 0 for x in (last("pat", 5), last("pat"), last("eps", 5), last("eps"))):
        F["dilution5"] = ((last("pat") / last("pat", 5)) / (last("eps") / last("eps", 5)) - 1) * 100
    # return on retained earnings: extra profit earned per rupee kept back over the period
    F["rore"] = None
    if n >= 4:
        kk = min(5, n - 1)
        kept = 0.0
        ok = True
        for i in range(n - kk, n):
            p_, e_, d_ = A["pat"][i], A["eps"][i], A["dps"][i]
            if p_ is None:
                ok = False
                break
            pay = (d_ / e_) if (e_ and e_ > 0 and d_ is not None) else 0.0
            kept += p_ * (1 - clip(pay, 0, 1)) if p_ > 0 else p_
        if ok and kept > 0 and last("pat") is not None and last("pat", kk) is not None:
            F["rore"] = (last("pat") - last("pat", kk)) / kept * 100
            F["rore_years"] = kk
    F["inc_capex"] = None
    if not F["fin"] and n >= 4 and F["capex5"] and F["capex5"] > 0 and last("ebitda") is not None and last("ebitda", k5 - 1 if k5 > 1 else 0) is not None and k5 > 1:
        base_i = max(0, n - k5 - 1)
        if A["ebitda"][base_i] is not None:
            F["inc_capex"] = (last("ebitda") - A["ebitda"][base_i]) / F["capex5"] * 100
    F["debt_chg5"] = (last("debt") - A["debt"][max(0, n - 6)]) if (n >= 2 and last("debt") is not None and A["debt"][max(0, n - 6)] is not None) else None
    F["capex_rev"] = abs(F["capex"]) / F["rev_fy"] * 100 if (F["capex"] is not None and F["rev_fy"]) else None
    cr5 = [abs(A["capex"][i]) / A["rev"][i] * 100 for i in range(max(0, n - 5), n) if A["capex"][i] is not None and A["rev"][i]]
    F["capex_rev5"] = mean(cr5)

    # ---- quarters (oldest first, 12)
    NQ = 12
    Q = {k: hist(q, f, NQ) for k, f in (("rev", "total_revenue_fq_h"), ("pat", "net_income_fq_h"), ("ebitda", "ebitda_fq_h"), ("eps", "earnings_per_share_diluted_fq_h"))}
    nq = max((len(v) for v in Q.values()), default=0)
    for k in Q:
        a = [None] * (nq - len(Q[k])) + Q[k]
        Q[k] = a if k == "eps" else [None if x is None else x / 1e7 for x in a]
    fqe = num(q.get("fiscal_period_end_fq"))
    qend = pd.Timestamp(int(fqe), unit="s") if fqe else None
    F["q_end"] = qend
    F["q_lab"] = [month_end(qend, 3 * (nq - 1 - i)).strftime("%b %y") for i in range(nq)] if qend is not None else [""] * nq
    F["Q"] = Q
    F["half_yearly"] = "H" in str(q.get("fiscal_period_current") or "")
    # full EPS quarterly history for the P/E band (32 quarters, oldest first)
    F["eps_q_all"] = hist(q, "earnings_per_share_diluted_fq_h")

    # ---- analysts (where covered)
    F["eps_next"], F["rev_next"] = num(q.get("earnings_per_share_forecast_next_fy")), cr(q.get("revenue_forecast_next_fy"))
    F["g_eps_cons"] = (F["eps_next"] / F["eps_fy"] - 1) * 100 if (F["eps_next"] is not None and F["eps_fy"] and F["eps_fy"] > 0) else None
    F["g_rev_cons"] = (F["rev_next"] / F["rev_fy"] - 1) * 100 if (F["rev_next"] is not None and F["rev_fy"] and F["rev_fy"] > 0) else None
    if F["g_rev_cons"] is not None and (F["fin"] or abs(F["g_rev_cons"]) > 60):   # banks' "revenue" estimate is net of interest paid; a gap this size is a definition mismatch
        F["g_rev_cons"], F["rev_next"] = None, None
    if F["g_eps_cons"] is not None and abs(F["g_eps_cons"]) > 150:
        F["g_eps_cons"] = None
    F["tgt"] = {k: num(q.get(f)) for k, f in (("avg", "price_target_average"), ("med", "price_target_median"), ("hi", "price_target_high"), ("lo", "price_target_low"))}
    F["rec"] = {k: num(q.get(f"recommendation_{k}")) for k in ("buy", "over", "hold", "under", "sell", "total")}
    sur = []
    for it in (q.get("earnings_fq_h") or []):
        if isinstance(it, dict) and it.get("IsReported") and num(it.get("Actual")) is not None and num(it.get("Estimate")) is not None:
            sur.append((str(it.get("FiscalPeriod") or ""), num(it.get("Actual")), num(it.get("Estimate"))))
    F["surprise"] = sur[-8:]
    nxt, lastr = num(q.get("earnings_release_next_date")), num(q.get("earnings_release_date"))
    F["next_res"] = dt.datetime.fromtimestamp(nxt, IST).strftime("%Y-%m-%d") if nxt else None
    F["last_res"] = dt.datetime.fromtimestamp(lastr, IST).strftime("%Y-%m-%d") if lastr else None
    F["res_lag"] = None
    if lastr and fqe and 0 < (lastr - fqe) / 86400 < 200:
        F["res_lag"] = int(round((lastr - fqe) / 86400))
    F["emp"] = num(q.get("number_of_employees"))
    fb = num(q.get("first_bar_time"))
    F["listed"] = dt.datetime.fromtimestamp(fb, IST).year if fb else None
    F["idx"] = [str(x.get("name")) for x in (q.get("indexes") or []) if isinstance(x, dict) and x.get("name")][:8]
    return F


# --------------------------------------------------------------------------- industry context
def industry_context(FF: dict) -> dict:
    """Medians and pools per TradingView industry (companies above Rs 500 cr); thin industries fall back to the sector."""
    by_ind, by_sec = {}, {}
    for k, F in FF.items():
        by_ind.setdefault(F["industry"], []).append(k)
        by_sec.setdefault(F["sector"], []).append(k)
    keys = ("pe", "ev_ebitda", "pb", "em_ttm", "nm_ttm", "roe", "roce", "de", "g_rev_ttm", "rev_c3", "dd_fy", "id_fy", "lev", "roa")

    def stats(ks, label, kind):
        big = [k for k in ks if (FF[k]["mcap"] or 0) * 1e7 >= PEER_FLOOR]
        pool = {m: [FF[k][m] for k in big if FF[k][m] is not None] for m in keys}
        pool["pe"] = [x for x in pool["pe"] if 0 < x < 150]
        pool["ev_ebitda"] = [x for x in pool["ev_ebitda"] if 0 < x < 100]
        pool["pb"] = [x for x in pool["pb"] if 0 < x < 60]
        pool["g_rev_ttm"] = [x for x in pool["g_rev_ttm"] if -80 < x < 300]
        rev_all = sum((FF[k]["rev_ttm"] or 0) for k in ks if (FF[k]["rev_ttm"] or 0) > 0)
        # market share now and three years ago on the companies that have both years
        common = [k for k in ks if FF[k]["ny"] >= 4 and FF[k]["A"]["rev"][-1] and FF[k]["A"]["rev"][-4] and FF[k]["A"]["rev"][-1] > 0 and FF[k]["A"]["rev"][-4] > 0]
        return {"name": label, "kind": kind, "n": len(big), "n_all": len(ks), "keys": ks, "big": big, "pool": pool,
                "med": {m: med(pool[m]) for m in keys}, "rev_all": rev_all, "common": set(common),
                "rev_now": sum(FF[k]["A"]["rev"][-1] for k in common), "rev_then": sum(FF[k]["A"]["rev"][-4] for k in common),
                "rev_rank": {k: i + 1 for i, k in enumerate(sorted(ks, key=lambda k: -(FF[k]["rev_ttm"] or 0)))}}

    sec_stats = {s: stats(ks, s, "sector") for s, ks in by_sec.items()}
    out = {}
    for ind, ks in by_ind.items():
        st = stats(ks, ind, "industry")
        if st["n"] < 5 and ks:
            sec = FF[ks[0]]["sector"]
            ss = sec_stats.get(sec)
            if ss and ss["n"] >= 5:      # keep own revenue ranks / share, borrow the sector's medians and pools
                st = dict(st, med=ss["med"], pool=ss["pool"], n=ss["n"], kind="sector", name=f"{sec} (sector: too few companies in {ind})", big=ss["big"])
        out[ind] = st
    return out


# --------------------------------------------------------------------------- scenario inputs (defaults the page lets you change)
def scenario(F: dict, I: dict, biz: float | None, major_flags: int) -> dict:
    notes = []
    parts = [(F["rev_c3"], 0.4), (F["rev_c5"], 0.3), (F["g_rev_ttm"], 0.3)]
    parts = [(clip(v, -20, 60), w) for v, w in parts if v is not None]
    g_hist = sum(v * w for v, w in parts) / sum(w for _, w in parts) if parts else None
    if g_hist is not None and F["g_rev_ttm"] is not None and g_hist > F["g_rev_ttm"] + 8:
        g_hist = F["g_rev_ttm"] + 8          # multi-year growth lifted by a merger or a boom is not carried forward: at most 8 points above the current run-rate
        notes.append(f"Multi-year sales growth is well above the last twelve months ({F['g_rev_ttm']:+.0f}%), so the starting point is held to 8 points above the current rate.")
    near = F["g_eps_cons"] if F["fin"] else F["g_rev_cons"]    # lenders and insurers: analysts' EPS growth (their revenue estimate is not comparable)
    g_cons = clip(near, -10, 50 if not F["fin"] else 40) if near is not None else None
    if g_hist is None and g_cons is None:
        g1 = I["med"].get("g_rev_ttm")
        g1 = clip(g1, 0, 20) if g1 is not None else ANCHOR_G
        notes.append("No growth history in the feed: the industry's growth is used as the starting point.")
    else:
        g1 = g_hist if g_cons is None else g_cons if g_hist is None else 0.5 * g_hist + 0.5 * g_cons
    base = clip(0.6 * g1 + 0.4 * ANCHOR_G, 3, 25)
    bear = clip(min(base - 5, base * 0.5), -5, 15)
    bull = clip(max(base + 4, base * 1.3), 6, 32)
    m0, mavg = F["nm_ttm"], F["nm_avg5"]
    loss = F["eps_ttm"] is None or F["eps_ttm"] <= 0 or m0 is None or m0 <= 0 or F["one_off"]
    if loss:
        mb = mbe = mbu = None
        notes.append("The last twelve months' profit comes from outside operations (operating profit is negative or smaller than net profit): it is not treated as earning power and no earnings-based value is calculated."
                     if F["one_off"] else "Loss-making or no earnings over the last twelve months: no earnings-based value is calculated.")
    else:
        ma = mavg if (mavg is not None and mavg > 0) else m0
        mb = clip(0.5 * m0 + 0.5 * ma, 0.5 * m0, 1.8 * m0)
        mbe = clip(min(m0, ma) * 0.85, 0.4 * m0, m0)
        mbu = clip(max(m0, ma) * 1.10, m0, 1.9 * m0)
        if ma > 1.4 * m0:
            notes.append(f"Net margin is well below its five-year average ({m0:.1f}% vs {ma:.1f}%): the base case assumes only part of the gap closes.")
        if ma < 0.7 * m0:
            notes.append(f"Net margin is well above its five-year average ({m0:.1f}% vs {ma:.1f}%): the base case assumes it gives some back.")
    mc = F["mcap"] or 0
    r = 12.0 if mc >= 50000 else 13.0 if mc >= 15000 else 14.0 if mc >= 3000 else 15.0
    if not F["fin"] and F["de"] is not None and F["de"] > 1.5:
        r += 1
    if major_flags:
        r += 1
    r = min(r, 17.0)
    b = biz if biz is not None else 5.0
    cap = {"structural": 25.0, "mixed": 22.0, "cyclical": 18.0}[F["cyc"]] + 3 * max(0.0, b - 5)
    pe_ind = I["med"].get("pe")
    payout = clip((F["payout5"] if F["payout5"] is not None else (F["payout"] or 0)) / 100, 0, 0.9)
    roe_now = mean([F["roe"], F["roe_q"]])
    S = {"g": [r1(bear), r1(base), r1(bull)], "m0": r1(m0, 2), "m": [r1(mbe, 2), r1(mb, 2), r1(mbu, 2)], "r": r, "cap": r1(cap), "pe_ind": r1(pe_ind),
         "payout": r1(payout, 3), "loss": bool(loss), "g_hist": r1(g_hist), "g_cons": r1(g_cons), "g1": r1(g1), "notes": notes}
    if F["fin"] and roe_now is not None:
        lo_, hi_ = min(x for x in (F["roe"], F["roe_q"]) if x is not None), max(x for x in (F["roe"], F["roe_q"]) if x is not None)
        S["roe"] = [r1(lo_ - abs(lo_) * 0.15), r1(roe_now), r1(hi_ + abs(hi_) * 0.10)]
    return S


def eps_cagr(S: dict, k: int) -> float | None:
    """5-year earnings-per-share growth implied by scenario k (0 bear, 1 base, 2 bull): sales growth and the margin path."""
    if S["loss"] or S["m"][k] is None or not S["m0"]:
        return None
    g = S["g"][k] / 100
    return (((1 + g) ** 5 * S["m"][k] / S["m0"]) ** 0.2 - 1) * 100


# --------------------------------------------------------------------------- section scores
def score_business(F, I, key):
    P = []
    fin = F["fin"]
    if fin:
        P.append(comp("Return on equity (latest year)", pc(F["roe"]), lin(F["roe"], 6, 20), 2.5, "R", "banks, lenders and insurers are judged on ROE and ROA, not ROCE"))
        P.append(comp("Return on assets, 5-year average", pc(F["roa_avg5"], 2), lin(F["roa_avg5"], 0.3, 2.0), 1.5, "C", "profit ÷ average total assets"))
        d = None if (F["nm_ttm"] is None or I["med"]["nm_ttm"] is None) else F["nm_ttm"] - I["med"]["nm_ttm"]
        P.append(comp("Net margin vs industry median", f"{pc(F['nm_ttm'])} vs {pc(I['med']['nm_ttm'])}", lin(d, -8, 10), 1.5, "C"))
        P.append(comp("Stability of net margin (5 years)", "n/a" if F["nm_sd"] is None else f"moves ±{F['nm_sd']:.1f} pts", lin(F["nm_sd"], 8, 1), 1.0, "C", "steadier margins suggest pricing power and underwriting discipline"))
    else:
        P.append(comp("Return on capital employed (latest year)", pc(F["roce"]), lin(F["roce"], 5, 30), 2.5, "R"))
        P.append(comp("Return on assets, 5-year average", pc(F["roa_avg5"]), lin(F["roa_avg5"], 2, 14), 1.5, "C", "profit ÷ average total assets; shows whether high returns last"))
        d = None if (F["em_ttm"] is None or I["med"]["em_ttm"] is None) else F["em_ttm"] - I["med"]["em_ttm"]
        P.append(comp("EBITDA margin vs industry median", f"{pc(F['em_ttm'])} vs {pc(I['med']['em_ttm'])}", lin(d, -8, 10), 1.5, "C", "a lasting margin gap over rivals is the clearest sign of pricing power in the numbers"))
        P.append(comp("Stability of EBITDA margin (5 years)", "n/a" if F["em_cv"] is None else f"varies {F['em_cv'] * 100:.0f}% around its average", lin(F["em_cv"], 0.35, 0.05), 1.0, "C"))
    P.append(comp("Years of sales growth (last 5)", f"{F['g_up']} of {F['g_n']}" if F["g_n"] else "n/a",
                  None if not F["g_n"] else round(max(0.0, F["g_up"] / F["g_n"] * 10 - (2 if (F["g_worst"] is not None and F["g_worst"] < -10) else 0)), 1), 1.0, "C",
                  "a fall of more than 10% in any year costs 2 points"))
    rank, n_all = I["rev_rank"].get(key), I["n_all"]
    share = F["rev_ttm"] / I["rev_all"] * 100 if (F["rev_ttm"] and I["rev_all"]) else None
    rs = None if rank is None else (10 if rank == 1 else 8.5 if rank <= 3 else 7 if rank <= 5 else max(1.0, round(6 - 5 * (rank - 5) / max(1, n_all - 5), 1)))
    P.append(comp("Position among listed peers by sales", "n/a" if rank is None else f"#{rank} of {n_all}" + (f" · {share:.1f}% of listed industry sales" if share is not None else ""), rs, 1.5, "C",
                  "listed companies in the same TradingView industry only; unlisted and foreign rivals are not counted"))
    if not fin:
        P.append(comp("Free cash flow ÷ profit (5 years)", "n/a" if F["fcf_pat5"] is None else f"{F['fcf_pat5'] * 100:.0f}%", lin(F["fcf_pat5"], 0, 0.9), 1.0, "C", "how much of reported profit turned into cash after capex"))
    cyc_s = {"structural": 8.0, "mixed": 6.0, "cyclical": 4.0}[F["cyc"]]
    if F["loss_years"]:
        cyc_s = max(0.0, cyc_s - 1.5 * F["loss_years"])
    P.append(comp("Industry structure", F["cyc"] + (f" · {F['loss_years']} loss year(s) in the last 6" if F["loss_years"] else ""), cyc_s, 1.0, "A",
                  "sector class (structural 8, mixed 6, cyclical 4), less 1.5 per loss-making year"))
    P.append(comp("Size", fmt_cr(F["mcap"]), lin(math.log10(max(F["mcap"] or 1, 1)), 2.7, 5.0), 0.5, "R", "larger companies usually have deeper resources"))
    P.append(comp("Financial history available", f"{F['ny']} years", lin(F["ny"], 2, 8), 0.5, "R"))
    tests = {"High returns on capital": (F["roe"] is not None and F["roe"] >= 15) if fin else (F["roce"] is not None and F["roce"] >= 18),
             "Sales growing 10%+ a year (5 yrs)": F["rev_c5"] is not None and F["rev_c5"] >= 10,
             "Profit turns into cash": True if fin else (F["fcf_pos"] >= 4 and (F["fcf_pat5"] or 0) >= 0.5),
             "Low debt": (F["lev"] is not None and F["lev"] <= 12) if fin else ((F["de"] is not None and F["de"] <= 0.5) or (F["net_debt"] is not None and F["net_debt"] <= 0)),
             "Steady margins, no loss year": (F["loss_years"] == 0) and ((F["nm_sd"] is not None and F["nm_sd"] <= 4) if fin else (F["em_cv"] is not None and F["em_cv"] <= 0.2))}
    return section(P), P, tests, share, rank


def score_financial(F, I):
    P, strong, red = [], [], []
    fin = F["fin"]
    g = mean([lin(F["rev_c5"] if F["rev_c5"] is not None else F["rev_c3"], 0, 20), lin(F["pat_c5"] if F["pat_c5"] is not None else F["pat_c3"], 0, 22)])
    yrs = "5-yr" if F["rev_c5"] is not None else "3-yr"
    P.append(comp(f"Growth: sales and profit CAGR ({yrs})", f"{pc(F['rev_c5'] if F['rev_c5'] is not None else F['rev_c3'])} / {pc(F['pat_c5'] if F['pat_c5'] is not None else F['pat_c3'])}", None if g is None else round(g, 2), 2.0, "C"))
    if fin:
        P.append(comp("Return on equity", pc(F["roe"]), lin(F["roe"], 6, 20), 2.5, "R"))
        P.append(comp("Return on assets", pc(F["roa"], 2), lin(F["roa"], 0.3, 2.2), 2.5, "R"))
        P.append(comp("Leverage: total assets ÷ equity", "n/a" if F["lev"] is None else f"{F['lev']:.1f}x", lin(F["lev"], 14, 5) if F["bank"] else lin(F["lev"], 10, 2), 1.5, "R", "more assets per rupee of equity means less room for loan losses"))
        P.append(comp("Years profit grew (last 5)", f"{F['pat_up']} of {min(5, max(0, F['ny'] - 1))}", None if F["ny"] < 3 else round(F["pat_up"] / min(5, F["ny"] - 1) * 10, 1), 1.0, "C"))
        P.append(comp("Return on retained earnings", pc(F["rore"]), lin(F["rore"], 0, 22), 1.0, "C", "extra yearly profit earned per ₹100 of profit kept back"))
    else:
        d = None if (F["em_ttm"] is None or F["em_avg5"] is None) else F["em_ttm"] - F["em_avg5"]
        P.append(comp("EBITDA margin now vs 5-year average", f"{pc(F['em_ttm'])} vs {pc(F['em_avg5'])}", lin(d, -5, 4), 1.0, "C"))
        P.append(comp("Return on equity", pc(F["roe"]), lin(F["roe"], 5, 25), 1.5, "R"))
        P.append(comp("Return on capital employed", pc(F["roce"]), lin(F["roce"], 6, 28), 1.5, "R"))
        P.append(comp("Operating cash flow ÷ profit (latest year)", "n/a" if F["cfo_pat"] is None else f"{F['cfo_pat'] * 100:.0f}%", lin(F["cfo_pat"], 0.2, 1.1), 1.5, "R"))
        P.append(comp("Free cash flow ÷ profit (5 years)", "n/a" if F["fcf_pat5"] is None else f"{F['fcf_pat5'] * 100:.0f}%", lin(F["fcf_pat5"], -0.2, 0.8), 1.0, "C"))
        P.append(comp("Accruals (Sloan ratio)", pc(F["sloan"]), None if F["sloan"] is None else lin(abs(F["sloan"]), 25, 3), 1.0, "R", "profit not backed by cash, as % of assets; beyond ±10% deserves a look, beyond ±25% is a warning"))
        nde = F["nd_ebitda"]
        if nde is None and F["net_debt"] is not None and F["ebitda_ttm"] and F["ebitda_ttm"] > 0:
            nde = F["net_debt"] / F["ebitda_ttm"]
        F["nde"] = nde
        P.append(comp("Net debt ÷ EBITDA", "n/a" if nde is None else ("net cash" if nde <= 0 else f"{nde:.1f}x"), None if nde is None else (10.0 if nde <= 0 else lin(nde, 4, 0)), 1.5, "R"))
        ic = F["icov"]
        debt_free = F["debt"] is not None and F["debt"] <= 0.01 * (F["equity"] or 0)
        P.append(comp("Interest cover (EBIT ÷ interest)", "debt-free" if (ic is None and debt_free) else "n/a" if ic is None else f"{ic:.1f}x", 10.0 if (ic is None and debt_free) else lin(ic, 1.5, 10), 1.5, "R"))
        P.append(comp("Debt ÷ equity", "n/a" if F["de"] is None else f"{F['de']:.2f}x", lin(F["de"], 2, 0.1), 0.5, "R"))
        chg = None if (F["dd_fy"] is None or F["dd_q"] is None or F["dd_fy"] <= 0) else (F["dd_q"] / F["dd_fy"] - 1) * 100
        P.append(comp("Debtor days: latest vs last full year", "n/a" if F["dd_fy"] is None else f"{F['dd_q'] or F['dd_fy']:.0f} vs {F['dd_fy']:.0f} days", lin(chg, 30, -10), 0.75, "C", "sales waiting to be collected"))
        rel = None if (F["dd_fy"] is None or not I["med"]["dd_fy"]) else F["dd_fy"] / I["med"]["dd_fy"]
        P.append(comp("Debtor days vs industry median", "n/a" if rel is None else f"{F['dd_fy']:.0f} vs {I['med']['dd_fy']:.0f} days", lin(rel, 2.0, 0.6), 0.5, "C"))
        reli = None if (F["id_fy"] is None or not I["med"]["id_fy"] or I["med"]["id_fy"] < 5) else F["id_fy"] / I["med"]["id_fy"]
        P.append(comp("Inventory days vs industry median", "n/a" if reli is None else f"{F['id_fy']:.0f} vs {I['med']['id_fy']:.0f} days", lin(reli, 2.0, 0.6), 0.5, "C"))
        P.append(comp("Current ratio", "n/a" if F["cur"] is None else f"{F['cur']:.2f}x", lin(F["cur"], 0.8, 2.0), 0.5, "R"))
        P.append(comp("Return on retained earnings", pc(F["rore"]), lin(F["rore"], 0, 25), 1.0, "C", "extra yearly profit earned per ₹100 of profit kept back"))
        P.append(comp("Piotroski F-score", "n/a" if F["pio"] is None else f"{F['pio']:.0f} of 9", lin(F["pio"], 2, 8), 1.0, "R"))
    # ---- strengths / red flags, each tied to a number
    if F["rev_c5"] is not None and F["rev_c5"] >= 15: strong.append(f"Sales compounded {F['rev_c5']:.0f}% a year over five years.")
    if F["pat_c5"] is not None and F["pat_c5"] >= 18: strong.append(f"Profit compounded {F['pat_c5']:.0f}% a year over five years.")
    if F["roe"] is not None and F["roe"] >= (16 if fin else 20): strong.append(f"High return on equity ({F['roe']:.0f}%).")
    if not fin:
        if F["roce"] is not None and F["roce"] >= 22: strong.append(f"High return on capital employed ({F['roce']:.0f}%).")
        if F.get("nde") is not None and F["nde"] <= 0: strong.append("Net cash balance sheet: more cash and investments than debt.")
        if F["fcf_pat5"] is not None and F["fcf_pat5"] >= 0.8 and F["fcf_pos"] >= 4: strong.append(f"{F['fcf_pat5'] * 100:.0f}% of five-year profit came through as free cash flow.")
        if F["icov"] is not None and F["icov"] >= 12: strong.append(f"Interest is covered {F['icov']:.0f} times by operating profit.")
        if F["cfo_pat"] is not None and F["cfo_pat"] < 0.5 and F["pat_fy"] and F["pat_fy"] > 0: red.append(f"Only {max(F['cfo_pat'], 0) * 100:.0f}% of last year's profit arrived as operating cash.")
        if F["fcf_pat5"] is not None and F["fcf_pat5"] < 0.1 and F["pat5"] and F["pat5"] > 0: red.append("Five years of profit produced almost no free cash flow after capex.")
        if F["sloan"] is not None and abs(F["sloan"]) > 25: red.append(f"Very high accruals (Sloan ratio {F['sloan']:.0f}%): reported profit is far ahead of cash.")
        elif F["sloan"] is not None and abs(F["sloan"]) > 12: red.append(f"Elevated accruals (Sloan ratio {F['sloan']:.0f}%).")
        if F.get("nde") is not None and F["nde"] > 3.5: red.append(f"Heavy debt: net debt is {F['nde']:.1f}x EBITDA.")
        if F["icov"] is not None and F["icov"] < 2: red.append(f"Thin interest cover ({F['icov']:.1f}x).")
        if F["dd_fy"] and F["dd_q"] and F["dd_q"] > 1.25 * F["dd_fy"] and F["dd_q"] - F["dd_fy"] > 10: red.append(f"Debtor days have risen to {F['dd_q']:.0f} from {F['dd_fy']:.0f} at the last year-end.")
        if F["em_ttm"] is not None and F["em_avg5"] is not None and F["em_ttm"] < F["em_avg5"] - 4: red.append(f"EBITDA margin ({F['em_ttm']:.1f}%) is well below its five-year average ({F['em_avg5']:.1f}%).")
        if F["altman"] is not None and F["altman"] < 1.8: red.append(f"Altman Z-score {F['altman']:.1f}: in the distress zone.")
        if F["goodwill"] and F["equity"] and F["equity"] > 0 and F["goodwill"] / F["equity"] > 0.4: red.append(f"Goodwill is {F['goodwill'] / F['equity'] * 100:.0f}% of equity: acquisitions carry write-off risk.")
    else:
        if F["roa"] is not None and F["roa"] >= 1.8: strong.append(f"Return on assets of {F['roa']:.1f}% is high for a financial company.")
        if F["lev"] is not None and F["lev"] > (13 if F["bank"] else 9): red.append(f"High leverage: assets are {F['lev']:.1f}x equity.")
        if F["roa"] is not None and F["roa"] < 0.5: red.append(f"Low return on assets ({F['roa']:.2f}%).")
    if F["loss_years"]: red.append(f"Reported a loss in {F['loss_years']} of the last six years.")
    if F["dilution5"] is not None and F["dilution5"] > 25: red.append(f"Share count has grown about {F['dilution5']:.0f}% in five years (new shares for cash, mergers or conversions): profit grew much faster than EPS.")
    if F["rore"] is not None and F["rore"] >= 20: strong.append(f"Every ₹100 of profit kept back added about ₹{F['rore']:.0f} of yearly profit.")
    if F["rore"] is not None and F["rore"] < 5 and F["pat5"] and F["pat5"] > 0: red.append("Retained earnings have added little or no extra profit over the period.")
    if F["pio"] is not None and F["pio"] >= 8: strong.append(f"Piotroski F-score of {F['pio']:.0f}/9.")
    if F["pio"] is not None and F["pio"] <= 3: red.append(f"Weak Piotroski F-score ({F['pio']:.0f}/9).")
    return section(P), P, strong, red


RANKS = {"AAA": 1, "AA+": 2, "AA": 3, "AA-": 4, "A+": 5, "A": 6, "A-": 7, "BBB+": 8, "BBB": 9, "BBB-": 10, "BB+": 11, "BB": 12, "BB-": 13,
         "B+": 14, "B": 15, "B-": 16, "C+": 17, "C": 18, "C-": 19, "D": 20}
_LT = re.compile(r"(?<![A-Za-z0-9])(AAA|AA|A|BBB|BB|B|C|D)([+-])?(?![A-Za-z0-9+])")


def lt_grade(s: str):
    """Long-term grade in a rating string ('CARE BB+; Stable / CARE A4+' -> ('BB+', 11)); None for short-term-only strings."""
    s = re.sub(r"\((?:SO|CE|RPS)\)", " ", str(s or "").upper())
    best = None
    for m in _LT.finditer(s):
        g = m.group(1) + (m.group(2) or "")
        if g in RANKS and (best is None or RANKS[g] > RANKS[best]):
            best = g
    return (best, RANKS[best]) if best else None


def rating_view(rows: list) -> dict | None:
    """Latest long-term rating and the moves over the stored period, from the agencies' filings (direction recomputed from
    the grades, because the 'action' field of the filings is unreliable)."""
    if not rows:
        return None
    ev, latest = [], None
    for r in sorted(rows, key=lambda r: r["date"]):
        now, was = lt_grade(r["rating"]), lt_grade(r["prev_rating"])
        txt = f"{r['rating']} {r['other']} {r['outlook']}".upper()
        inc = "NOT COOPERATING" in txt or "NON-COOPERAT" in txt or "NON COOPERAT" in txt
        if now:
            latest = {"d": r["date"], "a": r["agency"], "g": now[0], "rank": now[1], "o": r["outlook"], "inc": inc}
        if now and was and now[1] != was[1]:
            ev.append({"d": r["date"], "a": r["agency"], "from": was[0], "to": now[0], "dir": -1 if now[1] > was[1] else 1})
        elif inc:
            ev.append({"d": r["date"], "a": r["agency"], "from": was[0] if was else "", "to": (now[0] if now else "") + " (issuer not cooperating)", "dir": -1})
    seen, moves = set(), []
    for e in ev:                                  # one line per agency / day / direction
        k = (e["d"], e["a"], e["dir"], e["to"])
        if k not in seen:
            seen.add(k)
            moves.append(e)
    if not latest and not moves:
        return None
    return {"latest": latest, "moves": moves[-8:]}


ROLE_RE = [("CFO", re.compile(r"chief financial officer|\bCFO\b", re.I)), ("CEO/MD", re.compile(r"managing director|chief executive|\bCEO\b|\bMD\b", re.I)),
           ("Company secretary", re.compile(r"company secretary|compliance officer", re.I)), ("Independent director", re.compile(r"independent director", re.I)),
           ("Auditor", re.compile(r"statutory auditor|\bauditors?\b", re.I))]
ANN_LABEL = {"AUD": "Change in auditors", "AUDR": "Statutory auditor resigned", "RES": "Resignation / cessation", "RESI": "Independent director resigned",
             "MGT": "Change in directors / management", "CLR": "Exchange sought clarification on results", "CLRR": "Reply to results clarification",
             "LATE": "Results delayed / not submitted", "IBC": "Insolvency process (IBC)", "CDR": "Debt restructuring", "OTS": "One-time settlement with lenders",
             "DEF": "Default on interest / principal", "DEFP": "Delay / default in paying dues to an authority", "FRD": "Fraud / default / arrest", "FRDE": "Fraud by employees",
             "FOR": "Forensic audit", "SUSP": "Suspension of trading", "ACT": "Regulatory / tax order or action", "LIT": "Litigation update",
             "GUA": "Guarantee given for another party", "DIS": "Disruption of operations", "RUM": "Rumour / news verification", "MAT": "Material issue disclosed",
             "QIP": "Share issue (QIP / preferential / rights)", "BUY": "Buyback", "BON": "Bonus issue", "MNA": "Acquisition / merger / restructuring",
             "ORD": "Order win", "CAP": "Capacity addition / start of production", "AGR": "Agreement / tie-up", "LIC": "Licence / regulatory approval",
             "RAT": "Credit rating revised", "PRS": "Investor presentation", "CON": "Analyst / investor meet or call", "PR": "Press release"}
DOC_CODES = {"PRS", "CON", "PR"}
EVENT_CODES = {"AUDR", "AUD", "LATE", "IBC", "CDR", "OTS", "DEF", "DEFP", "FRD", "FOR", "SUSP", "CLR", "QIP", "BUY", "MNA", "RESI"}   # shown on the Red flags tab
EVENTS_MAX = 3000   # safety bound only: the Red flags list is "the last 60 days" (600 used to cut its oldest days off)


def score_governance(F, G, today: dt.date):
    """G = {'shp': [(qe, promoter, public)], 'ann': [(ts, code, text, file)], 'cr': rating_view, 'sv': [...]}"""
    P, pos, warn, hard, major, unk = [], [], [], [], [], []
    d12, d24, d6 = (today - dt.timedelta(days=365)).isoformat(), (today - dt.timedelta(days=730)).isoformat(), (today - dt.timedelta(days=183)).isoformat()
    ann = G.get("ann") or []
    a12 = [a for a in ann if a[0][:10] >= d12]
    cnt = lambda code, rows=a12: sum(1 for a in rows if a[1] == code)  # noqa: E731
    have_ann = G.get("ann_cover") is not None
    per = G.get("ann_per") or "the last 12 months"        # how far back the stored announcements really go

    # ---- promoter holding
    shp = G.get("shp") or []
    if shp:
        now = shp[-1][1]
        base_i = max(0, len(shp) - 13)
        chg3 = now - shp[base_i][1]
        yrs = (len(shp) - 1 - base_i) / 4
        chg1 = now - shp[max(0, len(shp) - 5)][1]
        if now < 1:
            P.append(comp("Promoter holding trend", "no identified promoter", 6.5, 2.0, "R", "professionally managed / widely held: neither good nor bad by itself"))
            P.append(comp("Promoter stake", "0%", 6.0, 1.0, "R"))
        else:
            P.append(comp("Promoter holding trend", f"{now:.1f}% ({chg3:+.1f} pts over {yrs:.1f} yrs)", lin(chg3, -10, 2), 2.0, "R", "NSE shareholding-pattern filings"))
            P.append(comp("Promoter stake", f"{now:.1f}%", 9.0 if now >= 50 else 7.5 if now >= 35 else 6.0 if now >= 20 else 5.0, 1.0, "R"))
            if chg3 >= 1: pos.append((2, f"Promoters have raised their stake by {chg3:.1f} points to {now:.1f}% over {yrs:.1f} years."))
            elif chg3 <= -5: warn.append((3 if chg3 <= -10 else 2, f"Promoter stake has fallen {abs(chg3):.1f} points to {now:.1f}% over {yrs:.1f} years. Check whether it was a sale, dilution or reclassification."))
            elif now >= 50 and abs(chg3) < 1: pos.append((1, f"Promoters hold a steady majority ({now:.1f}%)."))
            if chg1 <= -3 and chg3 > -5: warn.append((2, f"Promoter stake fell {abs(chg1):.1f} points in the last year."))
    else:
        P.append(comp("Promoter holding trend", "no filing found", None, 2.0, "R"))
        P.append(comp("Promoter stake", "n/a", None, 1.0, "R"))
        unk.append("Promoter holding: no shareholding-pattern filing in the stored NSE list.")

    # ---- surveillance lists
    sv = G.get("sv") or []
    sv_s, sv_txt = 10.0, "not on any list"
    if sv:
        codes = " ".join(x["code"] for x in sv).upper()
        sv_txt = "; ".join(sorted({x["code"] for x in sv}))
        if "IBC" in codes:
            sv_s = 0.0
            hard.append("On NSE's surveillance list as a company in the insolvency process (IBC).")
        elif re.search(r"GSM\s*-\s*(I|II|III|IV|V|VI)\b", codes):
            sv_s = 0.0
            hard.append(f"On NSE's Graded Surveillance Measure list ({sv_txt}), used for weak fundamentals against price.")
        elif "ESM" in codes or "GSM" in codes:
            sv_s = 3.0
            major.append(f"Under enhanced exchange surveillance ({sv_txt}).")
        else:
            sv_s = 6.0
            warn.append((1, f"On NSE's additional surveillance list ({sv_txt}): a price/volatility measure, not a governance finding."))
    P.append(comp("Exchange surveillance", sv_txt if G.get("sv_asof") else "lists not downloaded yet", sv_s if G.get("sv_asof") else None, 2.0, "R", "GSM, ESM, ASM and IBC lists"))

    # ---- filings hygiene
    lag, late_days = F.get("res_lag"), None
    if lag is not None:
        year_end = F["q_end"] is not None and F["q_end"].month == F["fy_month"]
        late_days = max(0, lag - (60 if year_end else 45))
    n_clr, n_late = cnt("CLR"), cnt("LATE")
    hy = None
    if late_days is not None or have_ann:
        hy = 10.0
        if late_days: hy -= min(6, 2 + late_days / 5)
        hy -= min(5, 3 * n_clr)
        if n_late: hy = min(hy, 1.0)
        hy = max(0.0, hy)
    P.append(comp("Results on time, no exchange queries", "n/a" if hy is None else ((f"latest results {lag} days after the quarter" if lag is not None else "results date not in the feed") + (f" ({late_days} days late)" if late_days else "") + (f" · {n_clr} exchange query(ies)" if n_clr else "") + (" · delay notice filed" if n_late else "")), hy, 1.5, "R",
                  "latest results date against the 45-day limit (60 for the year-end quarter); exchange clarifications and delay notices in 12 months"))
    if n_late: major.append("Filed a notice of delayed / non-submitted financial results in the last 12 months.")
    elif late_days and late_days > 0: warn.append((2, f"The latest results came {lag} days after the quarter ended, {late_days} days past the regulatory limit."))
    if n_clr >= 2: warn.append((2, f"The exchange sought clarification on its financial results {n_clr} times in 12 months."))
    elif n_clr == 1: warn.append((1, "The exchange sought a clarification on its financial results in the last 12 months."))
    if hy is not None and hy >= 9.5 and lag is not None and have_ann: pos.append((1, f"Latest results out {lag} days after the quarter ended, with no exchange query in {per}."))

    # ---- auditor & key people
    a24 = [a for a in ann if a[0][:10] >= d24]
    audr, aud24 = cnt("AUDR"), cnt("AUD", a24)
    exits = {}
    for a in a12:
        if a[1] in ("RES", "RESI"):
            role = next((nm for nm, rx in ROLE_RE if rx.search(a[2])), None)
            if a[1] == "RESI" and role is None:
                role = "Independent director"
            if role:
                exits[role] = exits.get(role, 0) + 1
    st = None
    if have_ann:
        st = 10.0
        if audr: st = 2.5
        else:
            if aud24 >= 2: st -= 4
            st -= 3 * min(2, exits.get("CFO", 0)) + 2 * min(2, exits.get("CEO/MD", 0)) + 1.5 * max(0, exits.get("Independent director", 0) - 1) + 1 * max(0, exits.get("Company secretary", 0) - 1)
            st = max(0.0, st)
    ex_txt = ", ".join(f"{v} {k}" for k, v in exits.items() if k != "Auditor") or "no senior exits"
    G["exits"] = exits
    P.append(comp("Auditor and key-management stability", "n/a" if st is None else (("statutory auditor resigned · " if audr else "") + (f"{aud24} auditor changes in 2 yrs · " if aud24 >= 2 else "") + ex_txt), st, 2.0, "R",
                  "NSE announcements, last 12 months (auditor changes: 24 months)"))
    if audr:
        also = [t for ok_, t in ((n_late > 0, "a results delay"), (n_clr > 0, "an exchange query on results"), (exits.get("CFO", 0) > 0, "a CFO exit")) if ok_]
        if also:
            major.append("A statutory-auditor resignation was disclosed in the last 12 months alongside " + " and ".join(also) + ".")
        else:
            warn.append((3, "A statutory-auditor resignation was disclosed in the last 12 months (the company's or a material subsidiary's). Read the resignation letter for the stated reason."))
    if aud24 >= 2 and not audr: warn.append((2, f"{aud24} change-of-auditor announcements in two years (rotation is normal; repeated changes are not)."))
    if exits.get("CFO"): warn.append((3 if exits["CFO"] > 1 else 2, f"CFO resignation announced in the last 12 months ({exits['CFO']})."))
    if exits.get("CEO/MD"): warn.append((2, "A managing director / CEO level exit was announced in the last 12 months."))
    if exits.get("Independent director", 0) >= 2: warn.append((2, f"{exits['Independent director']} independent directors resigned in 12 months."))
    if st is not None and st >= 9.5: pos.append((1, f"No auditor resignation and no CFO / CEO exit announced in {per}."))

    # ---- credit rating
    rv = G.get("cr")
    cr_s, cr_txt = None, "no rating filing found"
    if rv:
        lt, mv = rv.get("latest"), [m for m in rv.get("moves") or [] if m["d"] >= d12]
        downs, ups = [m for m in mv if m["dir"] < 0], [m for m in mv if m["dir"] > 0]
        if lt:
            cr_txt = f"{lt['g']} ({lt['a'].split(' ')[0]}, {lt['d']})"
            cr_s = 9.0 if lt["rank"] <= 4 else 8.0 if lt["rank"] <= 7 else 6.5 if lt["rank"] <= 10 else 3.0 if lt["rank"] <= 16 else 0.0
            if lt["rank"] >= 20:
                hard.append(f"Rated D (default) by {lt['a']} on {lt['d']}.")
            elif lt["rank"] > 10:
                (major if downs else warn).append(f"Credit rating is below investment grade ({lt['g']})." if downs else (2, f"Credit rating is below investment grade ({lt['g']})."))
            if lt.get("inc"):
                major.append(f"{lt['a']} marks the company as 'issuer not cooperating'.")
                cr_s = min(cr_s, 2.0)
        if downs:
            cr_s = min(cr_s if cr_s is not None else 4.0, 4.0)
            cr_txt += f" · downgraded {downs[-1]['from']} → {downs[-1]['to']} on {downs[-1]['d']}"
            warn.append((3, f"Credit rating downgraded from {downs[-1]['from']} to {downs[-1]['to']} ({downs[-1]['a']}, {downs[-1]['d']})."))
        elif ups:
            cr_s = min(10.0, (cr_s if cr_s is not None else 7.0) + 1)
            cr_txt += f" · upgraded {ups[-1]['from']} → {ups[-1]['to']} on {ups[-1]['d']}"
            pos.append((2, f"Credit rating upgraded from {ups[-1]['from']} to {ups[-1]['to']} ({ups[-1]['a']}, {ups[-1]['d']})."))
        elif lt and lt["rank"] <= 4:
            pos.append((1, f"Top-tier credit rating ({lt['g']}) held through the last 12 months."))
    P.append(comp("Credit rating track (12 months)", cr_txt, cr_s, 1.5, "R", "grades compared across the agencies' filings; many companies with no debt have no rating"))

    # ---- dilution, payout, capital allocation, earnings quality
    dl = F["dilution5"]
    P.append(comp("Share count change (5 years)", "n/a" if dl is None else f"{dl:+.0f}%", None if dl is None else (9.5 if dl <= -2 else 9.0 if dl <= 2 else 7.0 if dl <= 10 else 5.0 if dl <= 25 else 3.0), 1.0, "C",
                  "implied by profit growth vs EPS growth; a falling count means buybacks"))
    P.append(comp("Years of unbroken dividends", "n/a" if F["div_years"] is None else f"{F['div_years']:.0f}", lin(F["div_years"], 0, 8), 0.5, "R"))
    P.append(comp("Return on retained earnings", pc(F["rore"]), lin(F["rore"], 0, 22), 1.5, "C", "what management earned on the profit it kept"))
    if not F["fin"]:
        eq = mean([None if F["sloan"] is None else lin(abs(F["sloan"]), 25, 3), lin(F["fcf_pat5"], -0.2, 0.8)])
        P.append(comp("Cash backing of reported profit", f"accruals {pc(F['sloan'])} · 5-yr FCF/profit " + ("n/a" if F["fcf_pat5"] is None else f"{F['fcf_pat5'] * 100:.0f}%"), None if eq is None else round(eq, 2), 1.0, "C"))
    n_act = cnt("ACT") + cnt("LIT")
    P.append(comp("Regulatory and legal load (12 months)", "n/a" if not have_ann else f"{n_act} order / litigation notices", None if not have_ann else (9.0 if n_act <= 3 else 7.0 if n_act <= 8 else 5.5 if n_act <= 15 else 4.0), 0.5, "R",
                  "most are routine tax orders; the count only flags an unusual load"))
    sur = F["surprise"]
    if len(sur) >= 4:
        beat = sum(1 for _, a, e in sur if a >= e - 0.02 * abs(e))
        P.append(comp("Earnings vs analyst estimates", f"met or beat in {beat} of {len(sur)} quarters", lin(beat / len(sur), 0.2, 0.75), 1.0, "R", "consensus estimates, not management guidance"))
        if beat / len(sur) >= 0.75: pos.append((1, f"Earnings met or beat analyst estimates in {beat} of the last {len(sur)} quarters."))
        if beat / len(sur) <= 0.25: warn.append((2, f"Earnings missed analyst estimates in {len(sur) - beat} of the last {len(sur)} quarters."))
    else:
        P.append(comp("Earnings vs analyst estimates", "not covered", None, 1.0, "R"))
    if F["rore"] is not None and F["rore"] >= 18: pos.append((2, f"Profit kept in the business earned about {F['rore']:.0f}% a year in extra profit."))
    if F["div_years"] is not None and F["div_years"] >= 10: pos.append((1, f"Dividend paid every year for {F['div_years']:.0f} years."))
    if dl is not None and dl <= -2: pos.append((1, f"Share count has shrunk about {abs(dl):.0f}% in five years (buybacks)."))
    if dl is not None and dl > 25: warn.append((2, f"About {dl:.0f}% more shares than five years ago (issues for cash, mergers or conversions): check what holders got for the dilution."))
    if F["rore"] is not None and F["rore"] < 5 and F["pat5"] and F["pat5"] > 0: warn.append((2, "Retained earnings have produced little extra profit: capital allocation needs scrutiny."))

    # ---- hard / major events from announcements
    def latest(code):
        xs = [a for a in a12 if a[1] == code]
        return xs[-1][0][:10] if xs else None
    if cnt("DEF"): hard.append(f"Disclosed a default on interest or principal ({latest('DEF')}).")
    if cnt("FOR"): major.append(f"A forensic audit was announced or reported ({latest('FOR')}). It may concern the company, a subsidiary or a borrower: read the filing.")
    if cnt("FRD") and not F["fin"]: warn.append((3, f"Fraud / default / arrest disclosure filed ({latest('FRD')}). It may concern the company or a third party: read it."))
    if cnt("IBC") >= 2 and not F["fin"] and "IBC" not in " ".join(x["code"] for x in sv).upper():
        warn.append((3, f"{cnt('IBC')} insolvency-process announcements in 12 months (latest {latest('IBC')}). Check whether the company itself is the debtor."))
    if cnt("SUSP", [a for a in a12 if a[0][:10] >= d6]): warn.append((3, f"Suspension-of-trading notice in the last six months ({latest('SUSP')}): check which security it covers."))
    if cnt("CDR") or cnt("OTS"): major.append("Debt restructuring / one-time settlement with lenders disclosed in the last 12 months.")
    if cnt("GUA") >= 3: warn.append((1, f"{cnt('GUA')} guarantees given for other parties in 12 months: check who they are for."))
    if cnt("QIP") >= 2: warn.append((1, f"{cnt('QIP')} share-issue announcements in 12 months: check dilution and use of funds."))
    # ---- solvency / accounting stress from the numbers
    if not F["fin"]:
        if F["equity"] is not None and F["equity"] <= 0:
            hard.append("Negative net worth: liabilities exceed assets.")
        nde, ic = F.get("nde"), F["icov"]
        if ic is not None and ic < 1 and ((nde is not None and nde > 5) or (F["ebitda_ttm"] is not None and F["ebitda_ttm"] <= 0 and (F["debt"] or 0) > 0)):
            major.append(f"Solvency stress: operating profit does not cover interest ({ic:.1f}x)" + (f" and net debt is {nde:.1f}x EBITDA." if nde is not None and nde > 0 else "."))
        if F["pat5"] and F["pat5"] > 0 and F["cfo5"] is not None and F["cfo5"] < 0 and F["sloan"] is not None and F["sloan"] > 20:
            major.append("Accounting stress: five years of reported profit with negative operating cash flow and very high accruals.")
    elif F["equity"] is not None and F["equity"] <= 0:
        hard.append("Negative net worth.")

    score = section(P, 0.4)
    if score is not None:
        if hard: score = min(score, 2.0)
        elif len(major) >= 2: score = min(score, 3.0)
        elif major: score = min(score, 5.0)
    unk += ["Promoter share pledges: NSE's pledge list returned no data when this was built, so pledges are not checked here. See the latest shareholding pattern.",
            "Related-party transactions, auditor's qualifications and emphasis-of-matter notes: in the annual report, not in any free feed.",
            "Management pay against profit, and promises made on earnings calls against delivery: need the annual report and call transcripts."]
    pos = [t for _, t in sorted(pos, key=lambda x: -x[0])][:3]
    warn_all = [t for t in major] + [t for _, t in sorted(warn, key=lambda x: -x[0])]
    return score, P, pos, (hard + warn_all)[:3] if hard else warn_all[:3], hard, major, unk, exits


def score_growth(F, I, S, key, G, today: dt.date):
    P, drivers = [], []
    ec = eps_cagr(S, 1)
    P.append(comp("Base-case EPS growth (5 years)", pc(ec), lin(ec, 2, 22), 2.5, "A", "from base-case sales growth and the margin path; see the scenario table"))
    P.append(comp("Sales growth, last 12 months", pc(F["g_rev_ttm"], sign=True), lin(F["g_rev_ttm"], -5, 25), 1.0, "R"))
    P.append(comp("Profit growth, last 12 months", pc(F["g_pat_ttm"], sign=True), lin(F["g_pat_ttm"], -15, 35), 1.0, "R"))
    acc = None if (F["g_rev_q"] is None or F["g_rev_ttm"] is None) else F["g_rev_q"] - F["g_rev_ttm"]
    P.append(comp("Latest quarter vs 12-month sales growth", "n/a" if acc is None else f"{acc:+.1f} pts", lin(acc, -8, 8), 0.5, "C", "positive = growth is speeding up"))
    P.append(comp("Analysts' EPS growth, next year", pc(F["g_eps_cons"], sign=True) if F["g_eps_cons"] is not None else "not covered", lin(F["g_eps_cons"], 0, 25), 1.5, "R", "consensus for the year in progress vs last reported year"))
    P.append(comp("Analysts' sales growth, next year", pc(F["g_rev_cons"], sign=True) if F["g_rev_cons"] is not None else "not covered", lin(F["g_rev_cons"], 0, 20), 0.5, "R"))
    ig = I["med"].get("g_rev_ttm")
    P.append(comp("Industry sales growth (median, 12 months)", pc(ig, sign=True), lin(ig, 0, 18), 1.0, "C", I["name"]))
    sh_now = sh_then = chg = None
    if key in I["common"] and I["rev_now"] and I["rev_then"]:
        sh_now, sh_then = F["A"]["rev"][-1] / I["rev_now"] * 100, F["A"]["rev"][-4] / I["rev_then"] * 100
        chg = (sh_now / sh_then - 1) * 100 if sh_then > 0 else None
    P.append(comp("Share of listed-industry sales, 3-year change", "n/a" if chg is None else f"{sh_then:.2f}% → {sh_now:.2f}% ({chg:+.0f}%)", lin(chg, -15, 15), 1.0, "C", "same set of listed companies in both years"))
    if not F["fin"]:
        rel = None if (F["capex_rev"] is None or not F["capex_rev5"]) else F["capex_rev"] / F["capex_rev5"]
        P.append(comp("Capex ÷ sales vs own 5-year average", "n/a" if rel is None else f"{F['capex_rev']:.1f}% vs {F['capex_rev5']:.1f}%", lin(rel, 0.6, 1.6), 0.5, "C", "above 1 = investing ahead of sales"))
        nde = F.get("nde")
        P.append(comp("Room to fund growth (net debt ÷ EBITDA)", "n/a" if nde is None else ("net cash" if nde <= 0 else f"{nde:.1f}x"), None if nde is None else (10.0 if nde <= 0 else lin(nde, 3.5, 0)), 0.5, "R"))
        ol = None if (F["ebitda_c3"] is None or F["rev_c3"] is None) else F["ebitda_c3"] - F["rev_c3"]
        P.append(comp("Operating leverage (EBITDA growth − sales growth, 3 yrs)", "n/a" if ol is None else f"{ol:+.1f} pts", lin(ol, -6, 6), 0.5, "C"))
    sg = None if (F["sgr"] is None or S["g"][1] is None) else F["sgr"] - S["g"][1]
    P.append(comp("Self-funded growth rate vs base growth", "n/a" if F["sgr"] is None else f"{F['sgr']:.0f}% vs {S['g'][1]:.0f}%", lin(sg, -10, 5), 0.5, "C", "ROE × share of profit retained; below base growth means outside capital is needed"))
    d6 = (today - dt.timedelta(days=183)).isoformat()
    a6 = [a for a in (G.get("ann") or []) if a[0][:10] >= d6]
    n_ord, n_cap = sum(1 for a in a6 if a[1] == "ORD"), sum(1 for a in a6 if a[1] == "CAP")
    k = n_ord + n_cap
    P.append(comp("Order wins / capacity additions announced (6 months)", f"{n_ord} order · {n_cap} capacity" if k else ("none" if G.get("ann_cover") else "n/a"), None if not k else (6.5 if k <= 2 else 8.0 if k <= 6 else 9.0), 0.5, "R", "counted only when there are any"))
    # ---- drivers in words
    if F["g_rev_cons"] is not None or F["g_eps_cons"] is not None:
        bits = [x for x in (f"sales of {fmt_cr(F['rev_next'])} ({F['g_rev_cons']:+.0f}%)" if F["g_rev_cons"] is not None else None,
                            f"EPS of ₹{F['eps_next']:.1f} ({F['g_eps_cons']:+.0f}%)" if F["g_eps_cons"] is not None else None) if x]
        drivers.append("Analysts expect " + " and ".join(bits) + " for the year in progress.")
    if ig is not None: drivers.append(f"Industry backdrop: the median listed company in {I['name']} grew sales {ig:+.0f}% over the last 12 months.")
    if chg is not None and abs(chg) >= 5: drivers.append(f"{'Gaining' if chg > 0 else 'Losing'} share: its slice of listed-industry sales moved from {sh_then:.2f}% to {sh_now:.2f}% in three years.")
    if n_ord: drivers.append(f"{n_ord} order-win announcement(s) in the last six months.")
    if n_cap: drivers.append(f"{n_cap} capacity-addition / start-of-production announcement(s) in the last six months.")
    if not F["fin"] and F["capex_rev"] is not None and F["capex_rev5"] and F["capex_rev"] > 1.3 * F["capex_rev5"]: drivers.append(f"Capex has stepped up to {F['capex_rev']:.1f}% of sales against a five-year average of {F['capex_rev5']:.1f}%.")
    if F["sgr"] is not None and sg is not None and sg < -5: drivers.append(f"Base growth ({S['g'][1]:.0f}%) is above what retained profit can fund ({F['sgr']:.0f}%): expect borrowing or new shares.")
    return section(P), P, drivers, {"now": r1(sh_now, 2), "then": r1(sh_then, 2), "chg": r1(chg)}


def score_competitive(F, I, key, share_chg):
    P = []
    pool = I["pool"]
    fin = F["fin"]
    p_g = pct_rank(F["rev_c3"], pool["rev_c3"])
    p_m = pct_rank(F["nm_ttm"], pool["nm_ttm"]) if fin else pct_rank(F["em_ttm"], pool["em_ttm"])
    p_r = pct_rank(F["roe"], pool["roe"]) if fin else pct_rank(F["roce"], pool["roce"])
    p_d = pct_rank(F["lev"], pool["lev"], False) if fin else pct_rank(F["de"], pool["de"], False)
    f = lambda p: None if p is None else round(p / 10, 2)  # noqa: E731
    t = lambda p: "n/a" if p is None else f"{p:.0f}th percentile"  # noqa: E731
    P.append(comp("Sales growth (3 yrs) vs peers", t(p_g), f(p_g), 1.5, "C"))
    P.append(comp(("Net margin" if fin else "EBITDA margin") + " vs peers", t(p_m), f(p_m), 2.0, "C"))
    P.append(comp(("Return on equity" if fin else "Return on capital employed") + " vs peers", t(p_r), f(p_r), 2.5, "C"))
    P.append(comp("Balance-sheet strength vs peers", t(p_d), f(p_d), 1.0, "C", "lower leverage ranks higher"))
    rank, n_all = I["rev_rank"].get(key), I["n_all"]
    rs = None if rank is None else (10 if rank == 1 else 8.5 if rank <= 3 else 7 if rank <= 5 else max(1.0, round(6 - 5 * (rank - 5) / max(1, n_all - 5), 1)))
    P.append(comp("Sales rank in the industry", "n/a" if rank is None else f"#{rank} of {n_all}", rs, 1.5, "C"))
    P.append(comp("Market-share direction (3 yrs)", "n/a" if share_chg is None else f"{share_chg:+.0f}%", lin(share_chg, -15, 15), 1.5, "C"))
    q = mean([p_m, p_r, p_g])
    return section(P), P, {"g": r1(p_g, 0), "m": r1(p_m, 0), "r": r1(p_r, 0), "d": r1(p_d, 0), "q": r1(q, 0)}


# --------------------------------------------------------------------------- risks and the monitoring list
def build_risks(F, I, S, G, hard, major, tech, drivers_ind, share_chg):
    R = []

    def add(sev, cat, title, what, impact, watch, inval):
        R.append({"sev": round(sev, 1), "cat": cat, "t": title, "what": what, "impact": impact, "watch": watch, "inval": inval})

    fin = F["fin"]
    if hard or major:
        add(10 if hard else 8, "Governance", "Serious governance or solvency finding",
            " ".join(hard + major), "Permanent loss of capital is possible; the score is capped and " + ("the veto applies." if (hard or len(major) >= 2) else "one more such finding triggers the veto."),
            "New exchange filings: auditor letters, rating actions, default or insolvency notices.", "Any of the findings turning out to be the company's own unresolved problem.")
    nde, ic = F.get("nde"), F["icov"]
    if not fin and nde is not None and nde > 2:
        add(4 + min(5, nde), "Balance sheet", "Debt burden",
            f"Net debt is {nde:.1f}x EBITDA" + (f" and interest is covered {ic:.1f}x" if ic is not None else "") + ". A weaker year would push leverage up quickly.",
            "A 20% fall in EBITDA would take net debt to " + f"{nde / 0.8:.1f}x EBITDA; refinancing would cost more and equity may be diluted.",
            "Net debt ÷ EBITDA each half-year, interest cover, credit-rating actions, short-term debt share.", "Interest cover below 2x or a rating downgrade.")
    if fin and F["lev"] is not None and F["lev"] > (11 if F["bank"] else 7):
        add(5 + min(3, (F["lev"] - (11 if F["bank"] else 7)) / 2), "Balance sheet", "Leverage and asset quality",
            f"Assets are {F['lev']:.1f}x equity. Bad-loan and capital-adequacy figures are not in the feed, so asset quality is unchecked here.",
            "A 1% loss on assets would wipe out " + f"{F['lev']:.0f}% of equity.", "Gross and net NPAs, credit cost, capital adequacy, deposit / borrowing costs in each result.",
            "A sharp rise in bad loans or a capital raise at a low price.")
    if not fin and ((F["cfo_pat"] is not None and F["cfo_pat"] < 0.6) or (F["sloan"] is not None and abs(F["sloan"]) > 12) or (F["fcf_pat5"] is not None and F["fcf_pat5"] < 0.2)):
        sv = 5 + (2 if (F["sloan"] is not None and abs(F["sloan"]) > 25) else 0) + (1.5 if (F["fcf_pat5"] is not None and F["fcf_pat5"] < 0) else 0)
        add(sv, "Earnings quality", "Profit not turning into cash",
            "Operating cash flow was " + ("n/a" if F["cfo_pat"] is None else f"{F['cfo_pat'] * 100:.0f}%") + " of profit last year and five-year free cash flow was " + ("n/a" if F["fcf_pat5"] is None else f"{F['fcf_pat5'] * 100:.0f}%") + " of profit" + (f"; accruals {F['sloan']:.0f}% of assets." if F["sloan"] is not None else "."),
            "Earnings that never become cash are eventually written off or funded with debt and new shares.",
            "Operating cash flow vs profit, debtor and inventory days, unbilled revenue, capitalised costs.", "A second year of cash flow well below profit with rising receivables.")
    if S["loss"]:
        add(8, "Business", "No current earnings",
            "The company made no profit over the last twelve months, so its value rests on a turnaround that has not happened yet.",
            "Without profit there is no earnings-based floor to the price.", "Quarterly operating margin, cash burn, debt and equity raises.", "Losses continuing for two more quarters.")
    if F["cyc"] == "cyclical" or F["loss_years"] or (F["em_cv"] is not None and F["em_cv"] > 0.3):
        peak = F["em_ttm"] is not None and F["em_avg5"] is not None and F["em_ttm"] > F["em_avg5"] + 3
        add(5.5 + (1.5 if peak else 0) + (1 if F["loss_years"] else 0), "Business", "Cyclical earnings",
            f"{F['industry']} earnings move with the cycle" + (f"; EBITDA margin ({F['em_ttm']:.1f}%) is above its five-year average ({F['em_avg5']:.1f}%), so today's profit may be near a peak." if peak else "."),
            "In a downturn profit can halve; a low P/E on peak earnings is not cheap.", "Product prices and spreads, industry capacity additions, order inflow, quarterly margin direction.",
            "Margins falling below the five-year average with demand weakening.")
    for fac, eff, why in drivers_ind:
        if fac == "reg":
            add(5, "Regulatory", "Regulation and government decisions", f"The industry depends on rules and approvals ({why}).",
                "A change in tariffs, pricing rules or approvals can reset earnings in one step.", "Draft rules, tariff orders, licence renewals, regulator commentary.", "An adverse order that cuts returns structurally.")
        if fac == "china":
            add(5, "Competition", "Cheap imports", f"Cheap Chinese imports can cut selling prices ({why}).",
                "Margins compress when import prices fall or duties are removed.", "Import prices, anti-dumping duty reviews, realisations per unit.", "Duties removed while imports rise.")
        if fac in ("oil", "metals") and eff < 0:
            add(4.5, "Macro", "Input-cost swings", f"{IND.FACTOR_NAMES.get(fac, fac)} is a key cost ({why}).",
                "A sharp rise in input prices squeezes margins until prices are passed on.", f"{IND.FACTOR_NAMES.get(fac, fac)}, gross margin each quarter.", "Gross margin falling two quarters in a row without price increases.")
        if fac == "inr" and eff != 0:
            add(3.5, "Macro", "Currency", f"Earnings are sensitive to the rupee ({why}).", "A sharp currency move changes realisations or import costs.", "USD/INR, hedging disclosures.", "Unhedged exposure revealed in a volatile quarter.")
    if share_chg is not None and share_chg < -8:
        add(5.5, "Competition", "Losing market share", f"Its share of listed-industry sales has fallen {abs(share_chg):.0f}% in three years.",
            "Share loss usually shows up later as lower margins and returns.", "Sales growth against the industry each quarter, pricing actions, new entrants.", "Growth below the industry for four more quarters.")
    shp = G.get("shp") or []
    if shp and shp[-1][1] >= 1 and len(shp) >= 5 and shp[-1][1] - shp[max(0, len(shp) - 13)][1] <= -5:
        add(5, "Governance", "Promoter selling", f"Promoter stake has fallen {abs(shp[-1][1] - shp[max(0, len(shp) - 13)][1]):.1f} points in three years to {shp[-1][1]:.1f}%.",
            "Continued selling adds supply and may signal the owners' view of value.", "Quarterly shareholding pattern, bulk and block deals, pledge disclosures.", "Stake sales continuing alongside weaker results.")
    if (F["mcap"] or 0) < 3000 or (F["float"] is not None and F["float"] < 20):
        add(4 if (F["mcap"] or 0) >= 1000 else 5.5, "Liquidity", "Small size / thin free float",
            f"Market value {fmt_cr(F['mcap'])}" + (f", free float {F['float']:.0f}%" if F["float"] is not None else "") + ": prices can gap on small volumes and information is thinner.",
            "Exit in a bad market can cost several percent; governance is harder to check.", "Daily traded value, delivery share, surveillance-list changes.", "Liquidity drying up or a move onto a surveillance list.")
    if tech and tech.get("stage") == 4:
        add(4.5, "Market", "Price in a downtrend", f"The share is in a markdown phase ({tech.get('fh', 0):.0f}% from its 52-week high, below its 200-day average).",
            "The market may know something the numbers do not show yet; averaging down can be costly.", "200-day average, relative strength vs Nifty 500, delivery volumes.", "New lows on rising volume after results.")
    ec, eb = eps_cagr(S, 1), eps_cagr(S, 0)
    if ec is not None and eb is not None:
        add(4.5 if ec < 15 else 6, "Execution", "Growth falls short of the base case",
            f"The base case needs EPS to grow about {ec:.0f}% a year for five years; the bear case is {eb:.0f}%.",
            "See the bear-case value in the valuation table for the price impact.", "Quarterly sales and margin against the base-case path.", "Two results in a row tracking the bear case.")
    if fin and not any(x["t"] == "Leverage and asset quality" for x in R):
        add(5.0, "Balance sheet", "Asset quality is not visible here", "Bad loans, credit cost and capital adequacy are not in the data feed, so the quality of the loan or policy book is unchecked.",
            "A credit cycle can erase several years of profit for a lender.", "Gross and net NPAs, slippages, credit cost, capital adequacy in each result.", "Slippages rising two quarters in a row.")
    if not fin and F["em_ttm"] is not None and I["med"]["em_ttm"] is not None and F["em_ttm"] > I["med"]["em_ttm"] + 5:
        add(4.5, "Competition", "Margins well above the industry", f"EBITDA margin of {F['em_ttm']:.0f}% is {F['em_ttm'] - I['med']['em_ttm']:.0f} points above the industry median: high margins invite competition and customer pushback.",
            f"A move halfway to the industry median would cut EBITDA by about {(F['em_ttm'] - I['med']['em_ttm']) / 2 / F['em_ttm'] * 100:.0f}%.", "Gross margin, pricing and discounts, new capacity from rivals.", "Margin falling towards the industry level without a matching rise in volumes.")
    if F["g_eps_cons"] is not None and F["g_eps_cons"] > 20:
        add(4.5, "Execution", "High expectations for this year", f"Analysts expect EPS to grow {F['g_eps_cons']:.0f}% this year.", "A miss against a high bar usually brings both lower estimates and a lower multiple.",
            "Quarterly EPS against estimates, estimate revisions after each result.", "Two misses in a row.")
    if not fin and F["goodwill"] and F["equity"] and F["equity"] > 0 and F["goodwill"] / F["equity"] > 0.3:
        add(4.5, "Balance sheet", "Acquisition write-offs", f"Goodwill is {F['goodwill'] / F['equity'] * 100:.0f}% of equity.", "An impairment would cut reported net worth and signal that an acquisition has not paid.",
            "Performance of acquired businesses, impairment tests in the annual report.", "A large impairment charge.")
    if F["beta"] is not None:
        add(3.5 + (0.8 if F["beta"] > 1.2 else 0), "Market", "A market-wide fall", f"Over the past year the share has moved about {F['beta']:.2f}x as much as the market.",
            f"A 20% fall in the market has typically meant about {20 * F['beta']:.0f}% for this share, whatever the business does.", "Nifty 500 trend and breadth, foreign and domestic flows.", "Not a thesis-breaker by itself: it changes the entry price, not the business.")
    add(3.0, "Information", "What the numbers cannot show", "The scores rest on reported figures and exchange filings. Related-party dealings, the auditor's remarks, contingent liabilities and segment economics sit in the annual report and are unchecked here.",
        "A clean score can hide a problem that is disclosed only in the notes.", "Auditor's report, related-party note, contingent liabilities and segment note in each annual report.", "A qualification, or related-party exposure that is large against profit.")
    R.sort(key=lambda r: -r["sev"])
    out, seen = [], set()
    for r in R:                               # at most two risks from one category, five in all (the page adds valuation risk)
        if sum(1 for x in out if x["cat"] == r["cat"]) >= 2 or r["t"] in seen:
            continue
        seen.add(r["t"])
        out.append(r)
        if len(out) == 7:
            break
    return out


def build_monitor(F, S, G, exits):
    M = []
    fin = F["fin"]
    g, m = S["g"][1], S["m"][1]
    M.append({"m": "Sales growth (year on year)", "now": pc(F["g_rev_ttm"], sign=True), "good": f"at or above {g:.0f}% (base case)", "bad": f"below {S['g'][0]:.0f}% (bear case) for two quarters"})
    if m is not None:
        M.append({"m": "Net profit margin", "now": pc(F["nm_ttm"]), "good": f"holding {m:.1f}% or better", "bad": f"below {S['m'][0]:.1f}%"})
    if fin:
        M.append({"m": "Return on equity", "now": pc(F["roe_q"] if F["roe_q"] is not None else F["roe"]), "good": "stable or rising", "bad": "down more than 3 points on a year ago"})
        M.append({"m": "Asset quality (gross / net NPA, credit cost)", "now": "not in the feed: read each result", "good": "stable or improving", "bad": "slippages rising two quarters in a row"})
    else:
        M.append({"m": "Operating cash flow ÷ profit", "now": "n/a" if F["cfo_pat"] is None else f"{F['cfo_pat'] * 100:.0f}% (last year)", "good": "80% or more over the year", "bad": "below 50% with debtor days rising"})
        nde = F.get("nde")
        if nde is not None and nde > 1:
            M.append({"m": "Net debt ÷ EBITDA", "now": f"{nde:.1f}x", "good": "falling", "bad": f"above {max(3.5, nde + 1):.1f}x"})
        else:
            M.append({"m": "Debtor days", "now": "n/a" if F["dd_q"] is None and F["dd_fy"] is None else f"{(F['dd_q'] or F['dd_fy']):.0f} days", "good": "flat or lower", "bad": "up more than 20% on a year ago"})
    shp = G.get("shp") or []
    if shp and shp[-1][1] >= 1:
        M.append({"m": "Promoter holding and pledges", "now": f"{shp[-1][1]:.1f}% ({dt.date.fromisoformat(shp[-1][0]).strftime('%b %Y')})", "good": "steady or rising, no pledge", "bad": "a fall of more than 2 points in a quarter, or new pledges"})
    else:
        M.append({"m": "Board and key-management changes", "now": ", ".join(f"{v} {k}" for k, v in exits.items()) or "none in 12 months", "good": "stable team", "bad": "CFO or auditor exit"})
    return M[:5]


# --------------------------------------------------------------------------- technical structure (from the NSE store)
def swing_levels(H, L, C, dates, k=5, look=260, tol=0.025):
    """Support / resistance zones: swing highs and lows (k bars each side) of the last `look` sessions, merged within tol."""
    n = len(C)
    a = max(k, n - look)
    piv = []
    for i in range(a, n - k):
        if not np.isfinite(H[i]) or not np.isfinite(L[i]):
            continue
        hs, ls = H[i - k:i + k + 1], L[i - k:i + k + 1]
        if np.nanmax(hs) == H[i]:
            piv.append((H[i], i))
        if np.nanmin(ls) == L[i]:
            piv.append((L[i], i))
    piv.sort()
    zones = []
    for p, i in piv:
        if zones and p <= zones[-1]["hi"] * (1 + tol):
            z = zones[-1]
            z["ps"].append(p); z["hi"] = max(z["hi"], p); z["last"] = max(z["last"], i)
        else:
            zones.append({"ps": [p], "hi": p, "last": i})
    px = C[-1]
    out = [{"p": float(np.mean(z["ps"])), "n": len(z["ps"]), "d": str(dates[z["last"]].date())} for z in zones]
    sup = sorted([z for z in out if z["p"] < px * 0.995], key=lambda z: -z["p"])[:3]
    res = sorted([z for z in out if z["p"] > px * 1.005], key=lambda z: z["p"])[:3]
    return [[sig(z["p"], 5), z["n"], z["d"]] for z in sup], [[sig(z["p"], 5), z["n"], z["d"]] for z in res]


def adx14(H, L, C):
    n = 14
    H, L, C = H[-120:], L[-120:], C[-120:]
    ok = np.isfinite(H) & np.isfinite(L) & np.isfinite(C)
    H, L, C = H[ok], L[ok], C[ok]
    if len(C) < 3 * n:
        return None
    up, dn = H[1:] - H[:-1], L[:-1] - L[1:]
    pdm, ndm = np.where((up > dn) & (up > 0), up, 0.0), np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = np.maximum(H[1:] - L[1:], np.maximum(abs(H[1:] - C[:-1]), abs(L[1:] - C[:-1])))

    def wilder(x):
        o = np.empty(len(x)); o[:] = np.nan
        o[n - 1] = x[:n].sum()
        for i in range(n, len(x)):
            o[i] = o[i - 1] - o[i - 1] / n + x[i]
        return o
    atr, p, m = wilder(tr), wilder(pdm), wilder(ndm)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi, mdi = 100 * p / atr, 100 * m / atr
        dx = 100 * abs(pdi - mdi) / (pdi + mdi)
    dx = dx[np.isfinite(dx)]
    if len(dx) < n:
        return None
    adx = dx[:n].mean()
    for x in dx[n:]:
        adx = (adx * (n - 1) + x) / n
    return float(adx)


# --------------------------------------------------------------------------- output helpers
def dumps(o):
    return sl.dumps(o)


def shard_of(sym: str) -> int:
    return zlib.crc32(sym.encode("utf-8")) % SHARDS


def rnd_list(a, nd=1):
    return [None if x is None else round(x, nd) for x in a]


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--site", default=str(ROOT / "site"))
    ap.add_argument("--now", help="pretend current IST time, e.g. 2026-12-27T14:00 (testing)")
    ap.add_argument("--no-download", action="store_true", help="do not refresh the NSE filings lists")
    ap.add_argument("--tv-json", help="testing: TradingView answer saved as JSON(.gz) instead of the live feed")
    ap.add_argument("--only", help="testing: comma-separated symbols to write report files for (the table still has every stock)")
    args = ap.parse_args()

    t0 = time.time()
    now = dt.datetime.fromisoformat(args.now).replace(tzinfo=IST) if args.now else dt.datetime.now(IST)
    today = now.date()
    data_dir, site = Path(args.data), Path(args.site)
    session = nse.make_session()

    # ---- TradingView fundamentals first: without them there is no page to build
    tv = load_tv_json(args.tv_json) if args.tv_json else fetch_tv(session)
    if not tv:
        log("ERROR: TradingView fundamentals unavailable; research page not rebuilt this run")
        return 1
    log(f"TradingView fundamentals: {len(tv)} NSE stocks ({time.time() - t0:.0f}s)")
    gsec = None if args.tv_json else fetch_gsec(session)

    # ---- NSE filings lists (best effort)
    rstore = nr.ResearchStore(data_dir)
    if not args.no_download:
        try:
            nr.update_all(rstore, session, now.replace(tzinfo=None))
        except Exception as exc:
            log(f"filings refresh failed ({exc}); using stored lists")

    # ---- NSE price store (Momentum's loader) and today's universe (Momentum's rule, stocks only)
    store, istore = nse.EodStore(data_dir), ni.IndexStore(data_dir)
    start = nse.store_start(today)
    ref = bd.load_reference(session, store.meta, offline=True)
    loaded = bm.load_store(store, ref, start)
    if loaded is None:
        log("ERROR: no NSE stock data in the store")
        return 1
    df, _events, nse_date = loaded
    cls_p = store.meta / "tv_classification.csv"
    tv_cls = pd.read_csv(cls_p, keep_default_na=False, na_values={"float_pct": [""]}) if cls_p.exists() else None
    nse_sec, tv_by, _ind_map, _sec_map = bm.sector_maps(ref, store.meta, tv_cls)
    lists = bm.index_bits(ref, store.meta)
    last_isin = df.groupby("symbol")["isin"].agg(lambda s: next((x for x in s[::-1] if x), ""))
    keep = [s for s, isin in last_isin.items() if not re.search(r"-RE\d*$", s) and not str(isin).startswith("INF") and (tv_by.get(fnd.tv_key(s)) or (0, 0, 0, None))[3] != "fund"]
    df = df[df["symbol"].isin(set(keep)) & df["series"].isin({"EQ", "BE", "BZ"})]
    syms = sorted(df["symbol"].unique())
    dates = pd.DatetimeIndex(sorted(df["date"].unique()))
    T, N = len(dates), len(syms)

    def wide(col, dtype=float):
        return df.pivot(index="date", columns="symbol", values=col).reindex(index=dates, columns=syms).to_numpy(dtype=dtype)

    O, H, L, C, V, VAL, MCR, DLV = (wide(k) for k in ("open", "high", "low", "close", "volume", "value", "mcr", "deliv_pct"))
    SER = wide("series", object)
    isin_of = {s: str(last_isin.get(s, "")) for s in syms}
    df = None
    traded = np.isfinite(C) & (np.nan_to_num(V) > 0) & np.isfinite(O) & np.isfinite(H) & np.isfinite(L) & (np.nan_to_num(C) > 0)
    Ct = np.where(traded, C, np.nan)
    Ht, Lt, Vt, VALt = (np.where(traded, x, np.nan) for x in (H, L, V, VAL))
    Cf = pd.DataFrame(Ct).ffill().to_numpy()
    nbars = np.cumsum(traded, axis=0)
    idx = np.where(traded, np.arange(T)[:, None], np.nan)
    last_tr = pd.DataFrame(idx).ffill().to_numpy()
    last = T - 1
    alive = np.isfinite(last_tr[last]) & (last - np.nan_to_num(last_tr[last], nan=-99) <= 5)
    SERf = pd.DataFrame(np.where(traded, SER, None)).ffill().to_numpy(dtype=object)
    main_now = np.isin(SERf[last], list(bm.MAIN_SERIES))
    LIQ = bm.roll(VALt, 20, "mean", 10)[last] / 1e7
    in_any = set().union(*[lists.get(k, set()) for k, _ in bm.INDEX_BITS if k != "FO"])
    pick = [j for j, s in enumerate(syms) if alive[j] and nbars[last, j] >= bm.MIN_BARS and main_now[j] and (np.nan_to_num(LIQ[j]) >= bm.LIQ_FLOOR or s in in_any)]
    log(f"universe: {len(pick)} stocks, {T} sessions {dates[0].date()} .. {dates[-1].date()} ({time.time() - t0:.0f}s)")

    # ---- technical panels at the last session
    S20, S50, S100, S200 = (bm.sma(Cf, k) for k in (20, 50, 100, 200))
    h52, l52 = bm.roll(Ht, 252, "max", 20)[last], bm.roll(Lt, 252, "min", 20)[last]
    V20, V50 = bm.roll(Vt, 20, "mean", 10)[last], bm.roll(Vt, 50, "mean", 25)[last]
    RET = {}
    for k in (21, 63, 126, 252):
        with np.errstate(divide="ignore", invalid="ignore"):
            RET[k] = np.where(nbars[last] > k, Cf[last] / bm.shift_rows(Cf, k)[last] - 1, np.nan) * 100
    num_, den_ = np.zeros(N), np.zeros(N)
    for k, w in [(63, 0.4), (126, 0.2), (189, 0.2), (252, 0.2)]:
        with np.errstate(divide="ignore", invalid="ignore"):
            leg = Cf[last] / bm.shift_rows(Cf, k)[last]
        ok = np.isfinite(leg) & (nbars[last] > k)
        num_ += np.where(ok, w * leg, 0); den_ += np.where(ok, w, 0)
    with np.errstate(divide="ignore", invalid="ignore"):
        rsraw = np.where(den_ >= 0.4 - 1e-9, num_ / np.where(den_ > 0, den_, 1), np.nan)
    rsraw[~alive] = np.nan
    RSR = bm.pct_vs(rsraw, rsraw[main_now & alive])
    ix = istore.load(start)
    IXC = {}
    if len(ix):
        piv = ix.drop_duplicates(["date", "code"]).pivot(index="date", columns="code", values="close").reindex(dates).ffill()
        IXC = {c: piv[c].to_numpy(dtype=float) for c in piv.columns if piv[c].notna().sum() > 260}
    n500 = IXC.get("NIFTY500")
    ix_ret = lambda a, k: (a[last] / a[last - k] - 1) * 100 if (a is not None and last >= k and np.isfinite(a[last]) and np.isfinite(a[last - k]) and a[last - k] > 0) else None  # noqa: E731
    members = {}
    p = store.meta / "sector_members.json"
    if p.exists():
        try:
            members = json.loads(p.read_text()).get("members") or {}
        except (ValueError, OSError):
            members = {}
    sector_ix = {}
    for code in ni.CORE_SECTORS:
        if code in IXC:
            for s in members.get(code, []):
                sector_ix.setdefault(s, code)
    wk_id = bm.weekly_rows(dates)
    wk_last = np.flatnonzero(np.r_[wk_id[1:] != wk_id[:-1], True])
    Cw = Cf[wk_last]
    ma30 = bm.sma(Cw, 30)
    ym = dates.year * 12 + dates.month
    me_idx = np.flatnonzero(np.r_[ym[1:] != ym[:-1], True])[-61:]

    def tech_of(j):
        c = Cf[last, j]
        tr_idx = np.flatnonzero(traded[:, j])
        t_ = {"d": str(dates[int(last_tr[last, j])].date()), "c": sig(c, 6)}
        ma = {k: a[last, j] for k, a in (("20", S20), ("50", S50), ("100", S100), ("200", S200))}
        t_["ma"] = {k: sig(v, 6) if np.isfinite(v) else None for k, v in ma.items()}
        t_["vs"] = {k: r1((c / v - 1) * 100) if np.isfinite(v) and v > 0 else None for k, v in ma.items()}
        s200_21 = S200[last - 21, j] if last >= 21 else np.nan
        t_["slope200"] = r1((ma["200"] / s200_21 - 1) * 100, 2) if np.isfinite(ma["200"]) and np.isfinite(s200_21) and s200_21 > 0 else None
        s50_10 = S50[last - 10, j] if last >= 10 else np.nan
        t_["slope50"] = r1((ma["50"] / s50_10 - 1) * 100, 2) if np.isfinite(ma["50"]) and np.isfinite(s50_10) and s50_10 > 0 else None
        t_["h52"], t_["l52"] = sig(h52[j], 6), sig(l52[j], 6)
        t_["fh"] = r1((c / h52[j] - 1) * 100) if np.isfinite(h52[j]) and h52[j] > 0 else None
        t_["fl"] = r1((c / l52[j] - 1) * 100) if np.isfinite(l52[j]) and l52[j] > 0 else None
        hh = Ht[max(0, T - 252):, j]
        t_["h52_ago"] = int(len(hh) - 1 - np.nanargmax(hh)) if np.isfinite(hh).any() else None
        t_["ret"] = {str(k): r1(RET[k][j]) if np.isfinite(RET[k][j]) else None for k in (21, 63, 126, 252)}
        t_["rel"] = {str(k): (r1(RET[k][j] - ix_ret(n500, k)) if (np.isfinite(RET[k][j]) and ix_ret(n500, k) is not None) else None) for k in (63, 126, 252)}
        sx = sector_ix.get(syms[j])
        t_["sec_ix"] = ni.index_label(sx) if sx and hasattr(ni, "index_label") else sx
        t_["rel_sec"] = {str(k): (r1(RET[k][j] - ix_ret(IXC.get(sx), k)) if (sx and np.isfinite(RET[k][j]) and ix_ret(IXC.get(sx), k) is not None) else None) for k in (63, 126)}
        t_["rs"] = int(RSR[j]) if np.isfinite(RSR[j]) else None
        # Weinstein stage from the 30-week average
        st = None
        if len(wk_last) >= 35 and np.isfinite(ma30[-1, j]) and np.isfinite(ma30[-5, j]) and ma30[-5, j] > 0:
            slope = ma30[-1, j] / ma30[-5, j] - 1
            m20 = ma30[-21, j] if len(wk_last) > 21 else np.nan
            prior = ma30[-1, j] / m20 - 1 if np.isfinite(m20) and m20 > 0 else np.nan
            pxw = Cw[-1, j]
            st = (2 if pxw >= ma30[-1, j] else 3) if slope > 0.01 else (4 if pxw < ma30[-1, j] else 1) if slope < -0.01 else (3 if (np.isfinite(prior) and prior > 0.03) else 1)
        t_["stage"] = st
        t_["vr"] = r1(V20[j] / V50[j], 2) if np.isfinite(V20[j]) and np.isfinite(V50[j]) and V50[j] > 0 else None
        seg = tr_idx[-51:]
        if len(seg) >= 30:
            cc, vv = Ct[seg, j], Vt[seg, j]
            up, dn = vv[1:][cc[1:] > cc[:-1]].sum(), vv[1:][cc[1:] < cc[:-1]].sum()
            t_["udv"] = r1(up / dn, 2) if dn > 0 else None
        d20, d60 = DLV[tr_idx[-20:], j], DLV[tr_idx[-60:], j]
        t_["dlv20"] = r1(np.nanmean(d20)) if np.isfinite(d20).sum() >= 8 else None
        t_["dlv60"] = r1(np.nanmean(d60)) if np.isfinite(d60).sum() >= 25 else None
        hh_, ll_, cc_ = Ht[tr_idx[-130:], j], Lt[tr_idx[-130:], j], Ct[tr_idx[-130:], j]
        t_["adx"] = r1(adx14(hh_, ll_, cc_))
        if len(cc_) >= 16:
            trr = np.maximum(hh_[1:] - ll_[1:], np.maximum(abs(hh_[1:] - cc_[:-1]), abs(ll_[1:] - cc_[:-1])))
            t_["atr"] = r1(np.mean(trr[-14:]) / c * 100, 2)
        # last 50/200-day cross
        a50, a200 = S50[max(0, T - 260):, j], S200[max(0, T - 260):, j]
        okx = np.isfinite(a50) & np.isfinite(a200)
        if okx.sum() > 5:
            above = (a50 > a200)
            ch = np.flatnonzero(okx[1:] & okx[:-1] & (above[1:] != above[:-1]))
            if len(ch):
                k = ch[-1] + 1
                t_["cross"] = ["golden" if above[k] else "death", str(dates[max(0, T - 260) + k].date())]
            t_["above50_200"] = bool(above[-1]) if okx[-1] else None
        sup, res = swing_levels(Ht[tr_idx, j], Lt[tr_idx, j], Ct[tr_idx, j], dates[tr_idx])
        t_["sup"], t_["res"] = sup, res
        # breakout / breakdown in the last five sessions against the zones as they stood before
        ev = None
        if len(tr_idx) > 60:
            prev_c = Ct[tr_idx[-6], j]
            sup0, res0 = swing_levels(Ht[tr_idx[:-5], j], Lt[tr_idx[:-5], j], Ct[tr_idx[:-5], j], dates[tr_idx[:-5]])
            vmax = np.nanmax(Vt[tr_idx[-5:], j]) / V50[j] if np.isfinite(V50[j]) and V50[j] > 0 else None
            if res0 and c > res0[0][0] and prev_c <= res0[0][0]:
                ev = ["breakout", res0[0][0], r1(vmax, 1)]
            elif sup0 and c < sup0[0][0] and prev_c >= sup0[0][0]:
                ev = ["breakdown", sup0[0][0], r1(vmax, 1)]
        t_["event"] = ev
        sc_ = sum(1 for k in ("20", "50", "100", "200") if (t_["vs"][k] or -1) > 0)
        sc_ += (1 if t_.get("above50_200") else 0) + (1 if (t_["slope200"] or -1) > 0 else 0) + (t_["rs"] or 0) / 50 + (1 if (t_["fh"] is not None and t_["fh"] > -15) else 0) + (1 if st == 2 else 0)
        t_["score"] = round(min(10.0, sc_), 1)
        return t_

    # ---- P/E history: month-end price ÷ trailing-twelve-month EPS as it was known then (quarter end + 45 days, year end + 60)
    def pe_history(j, F):
        e = F["eps_q_all"]
        qend = F["q_end"]
        if qend is None or len(e) < 5 or F["half_yearly"]:
            return [], []
        nq = len(e)
        ttm = []                                              # (known-from date, ttm eps)
        for i in range(3, nq):
            w = e[i - 3:i + 1]
            if any(x is None for x in w):
                continue
            qe = month_end(qend, 3 * (nq - 1 - i))
            lag = 60 if qe.month == F["fy_month"] else 45
            ttm.append((qe + pd.Timedelta(days=lag), sum(w)))
        if not ttm:
            return [], []
        labs, vals = [], []
        k = 0
        for t in me_idx:
            d = dates[t]
            while k + 1 < len(ttm) and ttm[k + 1][0] <= d:
                k += 1
            if ttm[k][0] > d or not np.isfinite(Cf[t, j]) or nbars[t, j] < 1:
                continue
            ev = ttm[k][1]
            labs.append(d.strftime("%Y-%m"))
            vals.append(round(Cf[t, j] / ev, 1) if ev > 0 and Cf[t, j] / ev < 400 else None)
        return labs, vals

    # ---- facts for every TradingView stock, industry context
    FF = {}
    for k, q in tv.items():
        try:
            FF[k] = facts(q)
        except Exception as exc:
            log(f"facts {k}: {exc}")
    IC = industry_context(FF)
    log(f"facts for {len(FF)} companies, {len(IC)} industries ({time.time() - t0:.0f}s)")

    # ---- filings lists -> per-symbol dictionaries
    shp_f = rstore.load_shp()
    SHP = {s: [(r.qe, float(r.promoter), None if pd.isna(r.public) else float(r.public)) for r in g.sort_values("qe").itertuples(index=False)][-22:]
           for s, g in shp_f.groupby("symbol")} if len(shp_f) else {}
    ann_from = (today - dt.timedelta(days=nr.ANN_DAYS)).isoformat()
    ann_f = rstore.load_ann(ann_from)
    ANN = {s: [(r.ts, r.cat, r.text, r.file) for r in g.sort_values("ts").itertuples(index=False)] for s, g in ann_f.groupby("symbol")} if len(ann_f) else {}
    ann_cover = (rstore.state.get("ann_from"), rstore.state.get("ann_to")) if len(ann_f) else None
    ann_per = "the last 12 months"
    if ann_cover and ann_cover[0]:
        try:
            span = (today - dt.date.fromisoformat(ann_cover[0])).days
            if span < 330:
                ann_per = f"the {max(1, round(span / 30.4))} month(s) of filings stored so far"
        except ValueError:
            pass
    cr_f = rstore.load_cr()
    CRR = {}
    if len(cr_f):
        issuer_sym = {v[:7]: k for k, v in isin_of.items() if len(v) == 12 and v.startswith("INE")}   # the first 7 characters name the issuer
        for r in cr_f.to_dict("records"):
            s_ = r["symbol"] if r["symbol"] in isin_of else issuer_sym.get(str(r["isin"])[:7])
            if s_:
                CRR.setdefault(s_, []).append(r)
    surv = rstore.load_surveillance()
    SV, sv_asof = surv.get("stocks") or {}, surv.get("asof")
    log(f"filings: {len(SHP)} shareholding, {len(ANN)} with announcements, {len(CRR)} rated, {len(SV)} on surveillance lists")

    # ---- every stock
    only = set(x.strip().upper() for x in args.only.split(",")) if args.only else None
    COLS = ["sym", "name", "sector", "ind", "mcap", "px", "fin", "cyc", "biz", "fq", "gov", "gro", "cmp", "veto", "maj", "eps", "bv", "sh", "nd", "fcf0", "ebitda",
            "g0", "g1", "g2", "m0", "m1", "m2", "m3", "r", "cap", "pei", "evi", "pay", "roe0", "roe1", "roe2", "pq", "fcfy", "ts", "stg", "rs", "fh", "r12", "loss",
            "qual", "comp5", "pe", "pb", "roe", "roce", "de", "g5", "pr", "prc", "nx", "idx", "evx", "hq", "oneoff"]
    rows, shards, n_done, n_err = [], {k: {} for k in range(SHARDS)}, 0, 0
    ix_bits = [(k, lab) for k, lab in bm.INDEX_BITS]
    FLAGS, EVENTS = {}, []
    ev_from = (today - dt.timedelta(days=60)).isoformat()
    for j in pick:
        sym = syms[j]
        key = fnd.tv_key(sym)
        F = FF.get(key)
        if F is None or F["mcap"] is None:
            continue
        try:
            I = IC[F["industry"]]
            G = {"shp": SHP.get(sym, []), "ann": ANN.get(sym, []), "ann_cover": ann_cover, "ann_per": ann_per, "cr": rating_view(CRR.get(sym, [])), "sv": SV.get(sym, []),
                 "sv_asof": sv_asof}
            tech = tech_of(j)
            b_s, b_p, tests, share, rank = score_business(F, I, key)
            f_s, f_p, strong, red = score_financial(F, I)
            g_s, g_p, pos, warn, hard, major, unk, exits = score_governance(F, G, today)
            S = scenario(F, I, b_s, len(major) + 2 * len(hard))
            gr_s, gr_p, drivers, shr = score_growth(F, I, S, key, G, today)
            c_s, c_p, pcts = score_competitive(F, I, key, shr["chg"])
            what, ind_drivers = IND.lookup(F["industry"], F["sector"])
            risks = build_risks(F, I, S, G, hard, major, tech, ind_drivers, shr["chg"])
            monitor = build_monitor(F, S, G, exits)
            veto = 2 if (hard or len(major) >= 2) else 1 if major else 0
            pe_l, pe_v = pe_history(j, F)
            pv = sorted(x for x in pe_v if x is not None and x > 0)
            pq = [round(float(np.percentile(pv, p_)), 1) for p_ in (0, 10, 25, 50, 75, 90, 100)] + [len(pv)] if len(pv) >= 24 else None
            # exit multiples: own 5-year median and the industry median, capped by business quality
            hq = bool(pq and pq[2] > 0 and pq[4] / pq[2] <= 2.5)       # 75th ÷ 25th percentile: wider than 2.5x means earnings swing too much for the range to mean anything
            pe_own = pq[3] if hq else None
            src = [x for x in (pe_own, S["pe_ind"]) if x is not None and x > 0]
            exit_base = clip(sum(src) / len(src), 8, S["cap"]) if src else clip(15.0, 8, S["cap"])
            S["exit"] = [r1(exit_base * 0.75), r1(exit_base), r1(min(exit_base * 1.2, S["cap"] * 1.15))]
            S["pe_own"] = pe_own
            fc = [x for x in F["A"]["fcf"][-3:] if x is not None]
            fcf0 = mean(fc) if (not F["fin"] and len(fc) >= 2 and fc[-1] > 0 and mean(fc) > 0 and F["fcf_pos"] >= 3) else None
            quals = [x for x in (b_s, f_s, g_s) if x is not None]
            qual = round(sum(quals) / len(quals), 1) if quals else None
            compounder = sum(1 for v in tests.values() if v)
            shp_now = G["shp"][-1][1] if G["shp"] else None
            shp_chg = (G["shp"][-1][1] - G["shp"][max(0, len(G["shp"]) - 13)][1]) if G["shp"] else None
            bits = sum(1 << b for b, (k, _) in enumerate(ix_bits) if sym in lists.get(k, set()))
            px = Cf[last, j]
            rows.append([sym, F["name"][:48], F["sector"], F["industry"], round(F["mcap"]), sig(px, 6), int(F["fin"]), F["cyc"][0], b_s, f_s, g_s, gr_s, c_s, veto,
                         len(major) + len(hard), sig(F["eps_ttm"], 5), sig(F["bv"], 5), sig(F["shares"], 6), r1(F["net_debt"], 0), r1(fcf0, 1), r1(F["ebitda_ttm"], 1),
                         S["g"][0], S["g"][1], S["g"][2], S["m0"], S["m"][0], S["m"][1], S["m"][2], S["r"], S["cap"], S["pe_ind"], r1(I["med"].get("ev_ebitda")), S["payout"],
                         (S.get("roe") or [None] * 3)[0], (S.get("roe") or [None] * 3)[1], (S.get("roe") or [None] * 3)[2], pq, r1(F["fcf"], 1), tech["score"], tech["stage"],
                         tech["rs"], tech["fh"], tech["ret"]["252"], int(S["loss"]), qual, compounder, r1(F["pe"]), r1(F["pb"], 2), r1(F["roe"]), r1(F["roce"]), r1(F["de"], 2),
                         r1(F["rev_c5"] if F["rev_c5"] is not None else F["rev_c3"]), r1(shp_now), r1(shp_chg), F["next_res"], bits, S["exit"], int(hq), int(F["one_off"])])
            if hard or major:
                FLAGS[sym] = [("H", t) for t in hard] + [("M", t) for t in major]
            for a in G["ann"]:
                if a[0][:10] >= ev_from and a[1] in EVENT_CODES:
                    EVENTS.append([a[0][:10], sym, a[1], a[2][:170], a[3]])
            if G["cr"]:
                for m_ in G["cr"]["moves"]:
                    if m_["d"] >= ev_from:
                        EVENTS.append([m_["d"], sym, "RDN" if m_["dir"] < 0 else "RUP", f"{m_['a']}: {m_['from']} → {m_['to']}", ""])
            if only is not None and sym not in only:
                continue
            # ---- peers: the two largest in the industry and the three nearest in sales
            cand = [k for k in I["keys"] if k != key and FF[k]["mcap"]]
            big2 = sorted(cand, key=lambda k: -(FF[k]["mcap"] or 0))[:2]
            lr = math.log(max(F["rev_ttm"] or 1, 1))
            near = sorted([k for k in cand if k not in big2 and (FF[k]["rev_ttm"] or 0) > 0], key=lambda k: abs(math.log(FF[k]["rev_ttm"]) - lr))[:3]
            in_uni = {fnd.tv_key(syms[x]) for x in pick}

            def prow(k, me=False):
                X = FF[k]
                return {"s": k, "n": X["name"][:36], "me": me, "in": k in in_uni, "mc": round(X["mcap"] or 0), "rev": r1(X["rev_ttm"], 0), "g3": r1(X["rev_c3"]),
                        "g1": r1(X["g_rev_ttm"]), "mar": r1(X["nm_ttm"] if F["fin"] else X["em_ttm"]), "roe": r1(X["roe"]), "roce": r1(X["roce"]), "de": r1(X["lev"] if F["fin"] else X["de"], 2),
                        "pe": r1(X["pe"]), "ev": r1(X["ev_ebitda"]), "pb": r1(X["pb"], 2), "eps": sig(X["eps_ttm"], 5), "px": sig(X["px"], 6)}
            peers = [prow(key, True)] + [prow(k) for k in big2 + near]
            A, Q = F["A"], F["Q"]
            a12 = [a for a in G["ann"] if a[1] not in DOC_CODES][-45:]
            docs = []
            for code in ("PRS", "CON", "PR"):
                docs += [a for a in G["ann"] if a[1] == code and a[3]][-3:]
            detail = {
                "id": {"sym": sym, "name": F["name"], "sector": F["sector"], "industry": F["industry"], "nse_sector": nse_sec.get(sym), "what": what,
                       "drivers": [{"f": f_, "name": IND.FACTOR_NAMES.get(f_, f_), "eff": e_, "why": w_} for f_, e_, w_ in ind_drivers], "idx": F["idx"],
                       "emp": F["emp"], "listed": F["listed"], "fy_month": F["fy_month"], "last_q": F["q_end"].strftime("%b %Y") if F["q_end"] is not None else None,
                       "last_res": F["last_res"], "next_res": F["next_res"], "half_yearly": F["half_yearly"], "isin": isin_of.get(sym), "tv": key},
                "an": {"fy": F["fy"], **{k: rnd_list(A[k], 2 if k in ("eps", "dps", "em", "nm", "roa") else 1) for k in ("rev", "ebitda", "pat", "eps", "gp", "debt", "assets", "fcf", "capex", "dps", "cfo", "em", "nm", "roa")}},
                "qt": {"q": F["q_lab"], **{k: rnd_list(Q[k], 2 if k == "eps" else 1) for k in ("rev", "ebitda", "pat", "eps")}},
                "k": {k: r1(F[k], 2) for k in ("rev_ttm", "pat_ttm", "ebitda_ttm", "eps_ttm", "rev_c3", "rev_c5", "pat_c3", "pat_c5", "ebitda_c3", "ebitda_c5", "eps_c3", "eps_c5",
                                               "em_ttm", "em_avg5", "nm_ttm", "nm_avg5", "gm_ttm", "om_ttm", "roe", "roe_q", "roce", "roce_q", "roa", "roa_avg5", "roic", "de", "nd_ebitda",
                                               "icov", "cur", "dd_fy", "dd_q", "id_fy", "id_q", "cfo", "fcf", "capex", "cfo_pat", "fcf_pat5", "cfo_ebitda5", "pat5", "fcf5", "capex5", "cfo5",
                                               "payout5", "payout", "dilution5", "rore", "inc_capex", "debt_chg5", "capex_rev", "capex_rev5", "sloan", "pio", "altman", "zmij", "assets", "equity",
                                               "debt", "net_debt", "cash", "goodwill", "ev", "lev", "sgr", "g_rev_ttm", "g_pat_ttm", "g_rev_q", "g_pat_q", "g_ebitda_ttm", "g_eps_ttm",
                                               "pe", "pb", "ps", "ev_ebitda", "dy", "bv", "float", "div_years", "beta", "int_rate", "g_rev_cons", "g_eps_cons", "eps_next", "rev_next")},
                "kk": {"fcf_pos": F["fcf_pos"], "fcf_n": F["fcf_n"], "k5": F["k5"], "loss_years": F["loss_years"], "g_up": F["g_up"], "g_n": F["g_n"], "rore_years": F.get("rore_years")},
                "sc": {"biz": {"s": b_s, "c": b_p}, "fin": {"s": f_s, "c": f_p}, "gov": {"s": g_s, "c": g_p}, "gro": {"s": gr_s, "c": gr_p}, "comp": {"s": c_s, "c": c_p}},
                "tests": tests, "strong": strong[:6], "red": red[:8], "pos": pos, "warn": warn, "hard": hard, "major": major, "unk": unk,
                "shp": {"q": [x[0] for x in G["shp"]], "pr": [x[1] for x in G["shp"]], "pub": [x[2] for x in G["shp"]]},
                "ev": [[a[0][:10], a[1], a[2], a[3]] for a in a12], "docs": [[a[0][:10], a[1], a[2], a[3]] for a in sorted(docs, key=lambda a: a[0], reverse=True)],
                "rat": G["cr"], "sv": G["sv"], "res_lag": F["res_lag"],
                "gs": dict(S, drivers=drivers, eps_cagr=[r1(eps_cagr(S, k_)) for k_ in range(3)], share=shr),
                "pe": {"ym": pe_l, "v": pe_v},
                "peers": peers, "ind": {"name": I["name"], "kind": I["kind"], "n": I["n"], "n_all": I["n_all"], "med": {k: r1(v, 2) for k, v in I["med"].items()},
                                        "share": r1(share, 2), "rank": rank, "pct": pcts},
                "tech": tech, "risks": risks, "mon": monitor,
                "est": {"tgt": F["tgt"], "rec": F["rec"], "sur": [[p_, r1(a_, 2), r1(e_, 2)] for p_, a_, e_ in F["surprise"]]},
            }
            shards[shard_of(sym)][sym] = detail
            n_done += 1
        except Exception as exc:   # one odd company must not stop the build
            n_err += 1
            if n_err <= 12:
                import traceback
                tb = traceback.extract_tb(exc.__traceback__)[-1]
                log(f"{sym}: {exc.__class__.__name__}: {exc} (line {tb.lineno})")
    log(f"scored {len(rows)} stocks, {n_done} report files, {n_err} skipped on errors ({time.time() - t0:.0f}s)")
    if len(rows) < 200 and not args.tv_json:
        log("ERROR: too few stocks matched TradingView's feed; research page not rebuilt this run")
        return 1

    # ---- write
    site.mkdir(parents=True, exist_ok=True)
    hdir = site / "rd-hist"
    hdir.mkdir(parents=True, exist_ok=True)
    for old in hdir.glob("h*.js"):
        old.unlink()
    for k, obj in shards.items():
        (hdir / f"h{k:03d}.js").write_text(f"window.RD_HIST_CB({k},{dumps({'s': obj})});\n", encoding="utf-8")
    size = sum((hdir / f"h{k:03d}.js").stat().st_size for k in range(SHARDS)) / 1e6
    n500_pe = None
    if len(ix):
        r_ = ix[(ix["code"] == "NIFTY500")].sort_values("date")
        if len(r_) and "pe" in r_:
            n500_pe = num(r_["pe"].iloc[-1])
    out = {"meta": {"generated": now.strftime("%Y-%m-%d %H:%M IST"), "nse_date": str(nse_date.date()), "version": VERSION, "shards": SHARDS, "weights": WEIGHTS,
                    "gsec": gsec or GSEC_DEFAULT, "gsec_live": gsec is not None, "anchor_g": ANCHOR_G, "terminal_g": TERMINAL_G, "n_tv": len(tv),
                    "filings": {"shp": rstore.state["last"].get("shp"), "ann": rstore.state["last"].get("ann"), "cr": rstore.state["last"].get("cr"),
                                "surv": sv_asof, "ann_from": rstore.state.get("ann_from"), "ann_to": rstore.state.get("ann_to"),
                                "shp_n": len(SHP), "ann_n": int(len(ann_f)), "cr_n": int(len(cr_f)), "ann_per": ann_per,
                                "backfill": [k for k in ("shp", "ann", "cr") if rstore.backlog(k, today)]},
                    "index_bits": [lab for _, lab in ix_bits], "n500_pe": n500_pe, "ann_labels": ANN_LABEL,
                    "flags": FLAGS, "events": sorted(EVENTS, key=lambda e: (e[0], e[1]), reverse=True)[:EVENTS_MAX],
                    "dates": [d.strftime("%Y-%m-%d") for d in dates]},
           "cols": COLS, "rows": rows}
    (site / "research-data.js").write_text("window.RD_DATA=" + dumps(out) + ";\n", encoding="utf-8")
    log(f"wrote research-data.js ({(site / 'research-data.js').stat().st_size / 1e6:.2f} MB) and {SHARDS} report shards in rd-hist/ ({size:.1f} MB) in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
