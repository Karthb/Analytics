"""
Catalyst store for the Episodic Pivot page (data/ep/).

An episodic pivot needs an "episode": most of the time quarterly results. This module keeps what NSE publishes about
when results came out, plus each stock's price band (upper-circuit limit):

  calendar.csv.gz   board-meeting calendar (www.nseindia.com event-calendar): symbol, date, purpose codes. Covers past
                    years (results dates back to the start of the price store) and the weeks ahead (upcoming results).
  results.csv.gz    the minute results were broadcast (integrated-filing-results, published from April 2025): symbol,
                    timestamp, quarter end. Tells a post-market result (next session gaps) from an in-market one.
  bands.csv         price band per stock from NSE's daily "complete list of price bands" file (nsearchives)
  state.json        what has been fetched, so every run only asks for what is new

Same rules as the Research Desk's filings store: NSE's lists need a cookie handshake and are used best effort. If NSE
refuses, the build goes on with whatever is stored and the page says how old each list is. History is back-filled a few
windows per run (newest first), so a new repository fills in over several runs.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import re
from pathlib import Path

import pandas as pd
import requests

import nse_data as nse
import nse_research as nr

CAL_COLS = ["symbol", "date", "purpose"]
RES_COLS = ["symbol", "ts", "qe"]
BAND_COLS = ["symbol", "band"]

CAL_REFRESH_H = 6            # the window around today (reschedules, newly announced meetings)
CAL_BACK_DAYS = 10
CAL_AHEAD_DAYS = 75
CAL_YEARS_PER_RUN = 2        # whole past years fetched per run until history is complete
CAL_YEAR_TRIES = 3           # a past year NSE keeps refusing is given up after this many runs (its EP days read "not checked")
RES_FIRST = dt.date(2025, 4, 1)   # NSE's integrated filing starts with the March 2025 quarter
RES_WINDOW = 15              # days per back-fill call (about 3,000 filings at the peak of a results season)
RES_BACKFILL = 6             # back-fill calls per run
RES_RECENT_DAYS = 4          # re-read on every refresh
RES_REFRESH_MIN = 25         # results arrive all evening: refresh on (nearly) every run
BANDS_REFRESH_H = 20
RES_PAGE = 5000

# board-meeting purposes -> one letter each (a meeting can have several)
PURPOSE_CODES = [("financial result", "R"), ("dividend", "D"), ("fund rais", "F"), ("buyback", "B"), ("buy back", "B"), ("bonus", "N"),
                 ("stock split", "S"), ("split", "S"), ("reschedul", "X"), ("other business", "O")]
_MON = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}


def log(msg: str) -> None:
    print(f"[ep-store] {msg}", flush=True)


def purpose_code(text) -> str:
    t = str(text or "").lower()
    out = []
    for key, code in PURPOSE_CODES:
        if key in t and code not in out:
            out.append(code)
    return "".join(out) or "O"


def _date(s) -> str | None:
    """'12-Oct-2026' / '30-SEP-2026' -> '2026-10-12'."""
    m = re.match(r"^\s*(\d{1,2})[-/ ]([A-Za-z]{3})[A-Za-z]*[-/ ](\d{4})", str(s or ""))
    if not m or m.group(2).upper() not in _MON:
        return None
    try:
        return dt.date(int(m.group(3)), _MON[m.group(2).upper()], int(m.group(1))).isoformat()
    except ValueError:
        return None


def _stamp(s) -> str | None:
    """'11-Nov-2026 22:33:26' -> '2026-11-11 22:33'."""
    d = _date(s)
    m = re.search(r"(\d{1,2}):(\d{2})", str(s or ""))
    if not d or not m:
        return None
    return f"{d} {int(m.group(1)):02d}:{m.group(2)}"


def parse_calendar(rows) -> pd.DataFrame:
    """NSE event-calendar rows -> symbol, date (YYYY-MM-DD), purpose codes. One row per symbol and date."""
    out = {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        sym, d = str(r.get("symbol") or "").strip().upper(), _date(r.get("date"))
        if not sym or not d:
            continue
        code = purpose_code(r.get("purpose"))
        if "R" not in code and re.search(r"financial result|quarterly result|audited result|un-?audited", str(r.get("bm_desc") or ""), re.I):
            code = "R" + code                      # purpose says "Other business matters" but the text is about results
        prev = out.get((sym, d), "")
        out[(sym, d)] = "".join(dict.fromkeys(prev + code))
    return pd.DataFrame([{"symbol": s, "date": d, "purpose": c} for (s, d), c in sorted(out.items())], columns=CAL_COLS)


def parse_results(rows) -> pd.DataFrame:
    """Integrated-filing rows -> the first original broadcast per symbol and quarter end."""
    best = {}
    for r in rows or []:
        if not isinstance(r, dict) or str(r.get("type_Sub") or "Original").strip().lower().startswith("revis"):
            continue
        sym = str(r.get("symbol") or "").strip().upper()
        ts = _stamp(r.get("broadcast_Date")) or _stamp(r.get("creation_Date"))
        qe = _date(r.get("qe_Date"))
        if not sym or not ts or not qe:
            continue
        if (sym, qe) not in best or ts < best[(sym, qe)]:
            best[(sym, qe)] = ts
    return pd.DataFrame([{"symbol": s, "ts": t, "qe": q} for (s, q), t in sorted(best.items())], columns=RES_COLS)


def parse_bands(raw: bytes) -> pd.DataFrame:
    """NSE's price-band list (csv) -> symbol, band ('2', '5', '10', '20' or 'none'). Main-board series win over others."""
    try:
        f = pd.read_csv(io.BytesIO(raw), dtype=str, keep_default_na=False)
    except Exception:
        return pd.DataFrame(columns=BAND_COLS)
    cols = {re.sub(r"[^a-z]", "", c.lower()): c for c in f.columns}
    c_sym = next((v for k, v in cols.items() if k == "symbol"), None)
    c_band = next((v for k, v in cols.items() if "band" in k), None)
    c_ser = next((v for k, v in cols.items() if k == "series"), None)
    if not c_sym or not c_band:
        return pd.DataFrame(columns=BAND_COLS)
    out = {}
    for row in f.itertuples(index=False):
        rec = dict(zip(f.columns, row))
        sym, ser = str(rec[c_sym]).strip().upper(), str(rec.get(c_ser, "EQ")).strip().upper() if c_ser else "EQ"
        if not sym or ser not in ("EQ", "BE", "BZ"):
            continue
        m = re.search(r"\d+(\.\d+)?", str(rec[c_band]))
        band = str(int(float(m.group(0)))) if m else "none"
        if sym not in out or ser == "EQ":
            out[sym] = band
    return pd.DataFrame([{"symbol": s, "band": b} for s, b in sorted(out.items())], columns=BAND_COLS)


class EpStore:
    def __init__(self, data_root: Path):
        self.root = Path(data_root) / "ep"
        self.state_p = self.root / "state.json"
        self.state = {}
        if self.state_p.exists():
            try:
                self.state = json.loads(self.state_p.read_text())
            except (ValueError, OSError):
                self.state = {}
        self.state.setdefault("last", {})
        self.state.setdefault("cal_years", [])

    _read = staticmethod(nr.ResearchStore._read)
    _write = staticmethod(nr.ResearchStore._write)

    def save_state(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_p.write_text(json.dumps(self.state, indent=1, sort_keys=True))

    # ---- board-meeting calendar
    def load_calendar(self) -> pd.DataFrame:
        return self._read(self.root / "calendar.csv.gz", CAL_COLS)

    def put_calendar(self, frame: pd.DataFrame, lo: str, hi: str) -> int:
        """Replace the stored rows between lo and hi (inclusive) with `frame`: meetings get rescheduled."""
        old = self.load_calendar()
        keep = old[(old["date"] < lo) | (old["date"] > hi)] if len(old) else old
        new = frame[(frame["date"] >= lo) & (frame["date"] <= hi)] if frame is not None and len(frame) else pd.DataFrame(columns=CAL_COLS)
        allr = pd.concat([keep, new.astype(str)], ignore_index=True).drop_duplicates(["symbol", "date"], keep="last").sort_values(["date", "symbol"])
        self._write(self.root / "calendar.csv.gz", allr[CAL_COLS])
        return len(allr) - len(old)

    # ---- results broadcast times
    def load_results(self) -> pd.DataFrame:
        return self._read(self.root / "results.csv.gz", RES_COLS)

    def add_results(self, frame: pd.DataFrame) -> int:
        if frame is None or frame.empty:
            return 0
        old = self.load_results()
        allr = pd.concat([old, frame.astype(str)], ignore_index=True).sort_values(["symbol", "qe", "ts"]).drop_duplicates(["symbol", "qe"], keep="first")
        self._write(self.root / "results.csv.gz", allr[RES_COLS])
        return len(allr) - len(old)

    # ---- price bands
    def load_bands(self) -> dict:
        p = self.root / "bands.csv"
        if not p.exists():
            return {}
        try:
            f = pd.read_csv(p, dtype=str, keep_default_na=False)
            return dict(zip(f["symbol"], f["band"]))
        except Exception as exc:
            log(f"could not read bands.csv: {exc}")
            return {}

    def set_bands(self, frame: pd.DataFrame) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        txt = frame[BAND_COLS].to_csv(index=False, lineterminator="\n")
        p = self.root / "bands.csv"
        if not p.exists() or p.read_text() != txt:
            p.write_text(txt)

    def due(self, key: str, now: dt.datetime, seconds: float) -> bool:
        last = self.state["last"].get(key)
        if not last:
            return True
        try:
            return (now - dt.datetime.fromisoformat(last)).total_seconds() >= seconds
        except ValueError:
            return True


# --------------------------------------------------------------------------- downloading
def _dmy(d: dt.date) -> str:
    return d.strftime("%d-%m-%Y")


def fetch_calendar(www, lo: dt.date, hi: dt.date) -> pd.DataFrame:
    rows = www.get(f"/api/event-calendar?index=equities&from_date={_dmy(lo)}&to_date={_dmy(hi)}")
    if not isinstance(rows, list):
        raise RuntimeError("unexpected event-calendar answer")
    return parse_calendar(rows)


def fetch_results(www, lo: dt.date, hi: dt.date) -> pd.DataFrame:
    rows, page = [], 1
    while page <= 6:
        j = www.get(f"/api/integrated-filing-results?index=equities&from_date={_dmy(lo)}&to_date={_dmy(hi)}"
                    f"&type=Integrated%20Filing-%20Financials&page={page}&size={RES_PAGE}")
        part = (j or {}).get("data") if isinstance(j, dict) else j
        if not isinstance(part, list):
            raise RuntimeError("unexpected integrated-filing answer")
        rows += part
        total = (j or {}).get("totalCount") if isinstance(j, dict) else None
        if not part or not isinstance(total, int) or len(rows) >= total:
            break
        page += 1
    return parse_results(rows)


def fetch_bands(session: requests.Session, today: dt.date) -> pd.DataFrame | None:
    """NSE publishes the complete list as sec_list_DDMMYYYY.csv on trading days (and an undated copy)."""
    names = []
    d = today
    while len(names) < 6:
        if d.weekday() < 5:
            names.append(f"sec_list_{d.strftime('%d%m%Y')}.csv")
        d -= dt.timedelta(days=1)
    names.append("sec_list.csv")
    for name in names:
        try:
            raw = nse.http_get(session, f"{nse.NSE_ARCHIVES}/content/equities/{name}")
        except Exception:
            raw = None
        if raw:
            f = parse_bands(raw)
            if len(f) >= 500:
                return f
    return None


def update_all(store: EpStore, session: requests.Session, now: dt.datetime, first_year: int) -> dict:
    """Refresh what is due. Never raises: a failed list keeps its stored copy. Returns a small status dict."""
    status = {"cal": "kept", "res": "kept", "bands": "kept"}
    today = now.date()
    stamp = now.replace(tzinfo=None).isoformat(timespec="seconds")
    now_naive = now.replace(tzinfo=None)

    # ---- price bands (nsearchives: no cookie needed)
    if store.due("bands", now_naive, BANDS_REFRESH_H * 3600):
        f = fetch_bands(session, today)
        if f is not None:
            store.set_bands(f)
            store.state["last"]["bands"] = stamp
            status["bands"] = f"{len(f)} stocks"
        else:
            status["bands"] = "not available"

    # Past years still to fetch, newest first. The price store's first year moves (it now keeps five to six years), and
    # NSE's calendar may not reach that far back: a year that fails is retried on a few runs only, so one refused year
    # can neither repeat the whole calendar refresh on every run nor hold up the years after it.
    fails = store.state.setdefault("cal_fail", {})
    years_todo = [y for y in range(today.year - 1, first_year - 1, -1)
                  if y not in store.state["cal_years"] and int(fails.get(str(y), 0)) < CAL_YEAR_TRIES]
    res_lo = store.state.get("res_from")
    res_backlog = not res_lo or res_lo > RES_FIRST.isoformat()
    need_cal = bool(years_todo) or store.due("cal", now_naive, CAL_REFRESH_H * 3600)
    need_res = store.due("res", now_naive, RES_REFRESH_MIN * 60)
    if not (need_cal or need_res):
        store.save_state()
        return status
    www = nr.Www(session)
    if not www.open():
        store.save_state()
        return status

    # ---- calendar: the window around today, then whole past years (newest first)
    if need_cal:
        try:
            lo, hi = today - dt.timedelta(days=CAL_BACK_DAYS), today + dt.timedelta(days=CAL_AHEAD_DAYS)
            f = fetch_calendar(www, lo, hi)
            store.put_calendar(f, lo.isoformat(), hi.isoformat())
            n = len(f)
            if today.year not in store.state["cal_years"]:          # the year in progress, once
                lo_y = dt.date(today.year, 1, 1)
                if lo_y < lo:
                    fy = fetch_calendar(www, lo_y, lo - dt.timedelta(days=1))
                    store.put_calendar(fy, lo_y.isoformat(), (lo - dt.timedelta(days=1)).isoformat())
                    n += len(fy)
                store.state["cal_years"] = sorted(set(store.state["cal_years"]) | {today.year})
            skipped = []
            for y in years_todo[:CAL_YEARS_PER_RUN]:
                if www.blocked >= 3:                 # NSE is refusing everything in this run: not this year's fault
                    break
                try:
                    fy = fetch_calendar(www, dt.date(y, 1, 1), dt.date(y, 12, 31))
                except Exception as exc:
                    fails[str(y)] = int(fails.get(str(y), 0)) + 1
                    skipped.append(y)
                    log(f"board-meeting calendar for {y} not read ({exc}); try {fails[str(y)]} of {CAL_YEAR_TRIES}")
                    continue
                store.put_calendar(fy, f"{y}-01-01", f"{y}-12-31")
                store.state["cal_years"] = sorted(set(store.state["cal_years"]) | {y})
                fails.pop(str(y), None)
                n += len(fy)
            store.state["last"]["cal"] = stamp
            status["cal"] = f"{n} rows read" + (f", {', '.join(map(str, skipped))} not available" if skipped else "")
        except Exception as exc:
            status["cal"] = f"failed ({exc})"
            log(f"board-meeting calendar not refreshed: {exc}")

    # ---- results broadcast times: the last few days, then older windows
    if need_res and www.blocked < 3:
        try:
            lo = max(RES_FIRST, today - dt.timedelta(days=RES_RECENT_DAYS))
            n = store.add_results(fetch_results(www, lo, today))
            store.state["res_to"] = today.isoformat()
            edge = dt.date.fromisoformat(res_lo) if res_lo else lo
            edge = min(edge, lo)
            calls = 0
            while res_backlog and edge > RES_FIRST and calls < RES_BACKFILL and www.blocked < 3:
                w_hi = edge - dt.timedelta(days=1)
                w_lo = max(RES_FIRST, w_hi - dt.timedelta(days=RES_WINDOW - 1))
                n += store.add_results(fetch_results(www, w_lo, w_hi))
                edge = w_lo
                calls += 1
            store.state["res_from"] = edge.isoformat()
            store.state["last"]["res"] = stamp
            status["res"] = f"{n} new, stored from {edge.isoformat()}"
        except Exception as exc:
            status["res"] = f"failed ({exc})"
            log(f"results filings not refreshed: {exc}")
    store.save_state()
    return status
