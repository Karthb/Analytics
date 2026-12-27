"""
Filings store for the Research Desk page (data/research/).

Everything here comes from www.nseindia.com's public JSON lists (the same calls its own "Corporate filings"
pages make). They need a cookie handshake and are used best effort: if NSE refuses, the build goes on with
whatever is already stored and the page says how old each list is.

  shp.csv.gz            promoter / public holding per company and quarter   (corporate-share-holdings-master)
  ratings.csv.gz        credit-rating actions                               (corporate-credit-rating)
  ann/YYYY-MM.csv.gz    governance, capital and business announcements      (corporate-announcements, filtered)
  surveillance.json     GSM / ASM / ESM / IBC lists with the day each stock was first seen on them
  state.json            what has been fetched, so every run only asks for what is new

Each list is refreshed at most every REFRESH_HOURS once complete. Until then it is back-filled a few windows per run
(newest first), so the first full history takes about eight runs.
"""
from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd
import requests

WWW = os.environ.get("NSE_WWW", "https://www.nseindia.com").rstrip("/")
HANDSHAKE = "/companies-listing/corporate-filings-announcements"

REFRESH_HOURS = {"shp": 12, "ann": 4, "cr": 12, "surv": 6}
SHP_QUARTERS = 22            # ~5.5 years of promoter-holding history
SHP_BACKFILL = 4             # 3-month windows per run
ANN_DAYS = 400               # announcements kept
ANN_BACKFILL = 8             # 7-day windows per run
CR_MONTHS = 14
CR_BACKFILL = 3

SHP_COLS = ["symbol", "qe", "promoter", "public", "emp", "filed"]
CR_COLS = ["symbol", "isin", "company", "date", "agency", "rating", "action", "outlook", "prev_rating", "prev_outlook", "other"]
ANN_COLS = ["symbol", "ts", "cat", "text", "file"]

# NSE announcement subject -> our short code. Anything not listed is dropped (trading window, newspaper ads ...).
ANN_CATS = {
    "Change in Auditors": "AUD", "Resignation of Statutory Auditor": "AUDR",
    "Resignation of Director/KMP/SMP": "RES", "Resignation": "RES", "Cessation": "RES", "Resignation of Independent director": "RESI",
    "Change in Management": "MGT", "Change in Director(s)": "MGT", "Change in Company Secretary/Compliance Officer": "MGT",
    "Clarification - Financial Results": "CLR", "Reply to Clarification- Financial results": "CLRR",
    "Reasons for Delayed/Non-submission of Financial Results": "LATE",
    "Corporate Insolvency Resolution Process": "IBC", "Corporate Debt Restructuring": "CDR", "One time settlement": "OTS",
    "Defaults on Payment of Interest/Principal": "DEF", "Delay/default in the payment of fines/penalties/dues etc. to authority": "DEFP",
    "Fraud/Default/Arrest": "FRD", "Frauds/Default by employees": "FRDE", "Initiation of Forensic Audit": "FOR", "Final  forensic  audit  report": "FOR",
    "Suspension of Trading": "SUSP",
    "Action(s) taken or orders passed": "ACT", "Action(s) initiated or orders passed": "ACT",
    "Pendency of Litigation(s)/dispute(s) or the outcome impacting the Company": "LIT",
    "Giving guarantees/indemnity/ becoming a surety for third party": "GUA",
    "Disruption of Operations": "DIS", "Strikes/Lockouts/Disturbances": "DIS",
    "Rumour Verification - Regulation 30(11)": "RUM", "News Verification": "RUM", "Disclosure of material issue": "MAT",
    "Qualified Institutional Placement": "QIP", "Preferential issue": "QIP", "Rights Issue": "QIP", "Issue of Securities": "QIP",
    "Buyback": "BUY", "Public Announcement - Buyback of Shares": "BUY", "Post Buyback Public Announcement": "BUY", "Bonus": "BON",
    "Acquisition": "MNA", "Amalgamation/Merger": "MNA", "Scheme of Arrangement": "MNA", "Sale or disposal": "MNA",
    "Diversification/Disinvestment": "MNA", "Other Restructuring": "MNA",
    "Bagging/Receiving of orders/contracts": "ORD", "Awarding of order(s)/contract(s)": "ORD",
    "Capacity addition": "CAP", "Commencement of commercial production/operations": "CAP",
    "Agreements": "AGR", "Memorandum of Understanding/Agreements": "AGR",
    "Arrangements for strategic, technical, manufacturing, or marketing tie up": "AGR",
    "Granting/withdrawal/surrender/cancellation/suspension of key licenses/ regulatory approvals": "LIC",
    "Credit Rating- Revision": "RAT",
    "Investor Presentation": "PRS", "Analysts/Institutional Investor Meet/Con. Call Updates": "CON",
    "Press Release": "PR", "Press Release (Revised)": "PR",
}
_ANN_NORM = {re.sub(r"\s+", " ", k).strip().lower(): v for k, v in ANN_CATS.items()}


def log(msg: str) -> None:
    print(f"[research-store] {msg}", flush=True)


def ann_code(desc) -> str | None:
    return _ANN_NORM.get(re.sub(r"\s+", " ", str(desc or "")).strip().lower())


# --------------------------------------------------------------------------- parsing (pure functions, tested on saved answers)
_MON = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}


def nse_date(s) -> str | None:
    """'30-SEP-2026', '30-Sep-2026 17:18:42', '24-12-2026', '2026-12-26 23:46:21' -> 'YYYY-MM-DD' (None if unreadable)."""
    s = str(s or "").strip()
    m = re.match(r"^(\d{1,2})-([A-Za-z]{3})-(\d{4})", s)
    if m and m.group(2).upper() in _MON:
        return f"{int(m.group(3)):04d}-{_MON[m.group(2).upper()]:02d}-{int(m.group(1)):02d}"
    m = re.match(r"^(\d{1,2})-(\d{1,2})-(\d{4})", s)
    if m:
        return f"{int(m.group(3)):04d}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return m.group(0)
    return None


def _num(x):
    try:
        f = float(str(x).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def parse_shp(rows) -> pd.DataFrame:
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        sym, qe, pr = str(r.get("symbol") or "").strip().upper(), nse_date(r.get("date")), _num(r.get("pr_and_prgrp"))
        if not sym or not qe or pr is None or not (0 <= pr <= 100):
            continue
        if qe[5:] not in ("03-31", "06-30", "09-30", "12-31"):   # pre/post-issue patterns filed on other dates are not quarter-ends
            continue
        out.append((sym, qe, pr, _num(r.get("public_val")), _num(r.get("employeeTrusts")), nse_date(r.get("broadcastDate")) or ""))
    return pd.DataFrame(out, columns=SHP_COLS)


def parse_cr(rows) -> pd.DataFrame:
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        d = nse_date(r.get("DateofCR")) or nse_date(r.get("BroadcastDateTime"))
        rating = str(r.get("CreditRating") or "").strip()
        if not d or not rating:
            continue
        sym = str(r.get("Symbol") or "").strip().upper()
        out.append(("" if sym == "NOTLISTED" else sym, str(r.get("ISIN") or "").strip().upper(), str(r.get("CompanyName") or "").strip()[:80], d,
                    str(r.get("NameOfCRAgency") or "").strip()[:60], rating[:80], str(r.get("RatingAction") or "").strip()[:20],
                    str(r.get("Outlook") or "").strip()[:30], str(r.get("CreditRatingEarlier") or "").strip()[:80],
                    str(r.get("OutlookEarlier") or "").strip()[:30], str(r.get("SpecifyOthRatingActn") or "").strip()[:100]))
    return pd.DataFrame(out, columns=CR_COLS)


def _clean_text(s) -> str:
    s = str(s or "")
    s = s.replace("&#8377;", "Rs ").replace("&amp;", "&").replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", s).strip()[:240]


def parse_ann(rows) -> pd.DataFrame:
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        code = ann_code(r.get("desc"))
        sym = str(r.get("symbol") or "").strip().upper()
        ts = str(r.get("sort_date") or "").strip()[:16]
        if not code or not sym or not re.match(r"^\d{4}-\d{2}-\d{2}", ts):
            continue
        f = str(r.get("attchmntFile") or "").strip()
        out.append((sym, ts, code, _clean_text(r.get("attchmntText")), f if f.startswith("http") else ""))
    return pd.DataFrame(out, columns=ANN_COLS)


def parse_surveillance(asm, gsm) -> dict:
    """-> {symbol: [{"list": "GSM"|"LTASM"|"STASM", "code": ..., "desc": ..., "since": 'YYYY-MM-DD' or ''}]}"""
    out: dict = {}

    def add(sym, lst, code, desc, since):
        sym = str(sym or "").strip().upper()
        if sym:
            out.setdefault(sym, []).append({"list": lst, "code": str(code or "").strip(), "desc": str(desc or "").strip()[:140], "since": nse_date(since) or ""})

    if isinstance(asm, dict):
        for key, lst in (("longterm", "LTASM"), ("shortterm", "STASM")):
            for r in ((asm.get(key) or {}).get("data") or []):
                if isinstance(r, dict):
                    add(r.get("symbol"), lst, r.get("survCode"), r.get("survDesc"), r.get("asmTime"))
    for r in gsm if isinstance(gsm, list) else []:
        if isinstance(r, dict):
            add(r.get("symbol"), "GSM", r.get("survCode"), r.get("survDesc"), r.get("gsmTime"))
    return out


# --------------------------------------------------------------------------- store
class ResearchStore:
    def __init__(self, data_root: Path):
        self.root = Path(data_root) / "research"
        self.ann_dir = self.root / "ann"
        self.state_p = self.root / "state.json"
        self.state = {}
        if self.state_p.exists():
            try:
                self.state = json.loads(self.state_p.read_text())
            except (ValueError, OSError):
                self.state = {}
        self.state.setdefault("last", {})

    # ---- generic csv.gz helpers (written with a fixed mtime so unchanged data gives identical bytes -> no git churn)
    @staticmethod
    def _read(p: Path, cols) -> pd.DataFrame:
        if not p.exists():
            return pd.DataFrame(columns=cols)
        try:
            return pd.read_csv(p, dtype=str, keep_default_na=False)
        except Exception as exc:  # a damaged file must not stop the build
            log(f"could not read {p.name}: {exc}")
            return pd.DataFrame(columns=cols)

    @staticmethod
    def _write(p: Path, frame: pd.DataFrame) -> None:
        p.parent.mkdir(parents=True, exist_ok=True)
        raw = frame.to_csv(index=False, lineterminator="\n").encode("utf-8")
        buf = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as g:
            g.write(raw)
        data = buf.getvalue()
        if not p.exists() or p.read_bytes() != data:
            p.write_bytes(data)

    def save_state(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_p.write_text(json.dumps(self.state, indent=1, sort_keys=True))

    # ---- shareholding
    def load_shp(self) -> pd.DataFrame:
        f = self._read(self.root / "shp.csv.gz", SHP_COLS)
        for c in ("promoter", "public", "emp"):
            f[c] = pd.to_numeric(f[c], errors="coerce")
        return f

    def add_shp(self, frame: pd.DataFrame) -> int:
        if frame is None or frame.empty:
            return 0
        old = self.load_shp()
        allr = pd.concat([old, frame], ignore_index=True)
        allr["filed"] = allr["filed"].fillna("").astype(str)
        allr = allr.sort_values(["symbol", "qe", "filed"]).drop_duplicates(["symbol", "qe"], keep="last")
        self._write(self.root / "shp.csv.gz", allr[SHP_COLS])
        return len(allr) - len(old)

    # ---- ratings
    def load_cr(self) -> pd.DataFrame:
        return self._read(self.root / "ratings.csv.gz", CR_COLS)

    def add_cr(self, frame: pd.DataFrame, keep_from: str) -> int:
        if frame is None or frame.empty:
            return 0
        old = self.load_cr()
        allr = pd.concat([old, frame.astype(str)], ignore_index=True).drop_duplicates()
        allr = allr[allr["date"] >= keep_from].sort_values(["date", "isin", "symbol", "agency", "rating"])
        self._write(self.root / "ratings.csv.gz", allr[CR_COLS])
        return len(allr) - len(old)

    # ---- announcements (one file per month)
    def load_ann(self, since: str | None = None) -> pd.DataFrame:
        parts = []
        for p in sorted(self.ann_dir.glob("*.csv.gz")) if self.ann_dir.exists() else []:
            if since and p.name[:7] < since[:7]:
                continue
            parts.append(self._read(p, ANN_COLS))
        f = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=ANN_COLS)
        return f[f["ts"] >= since] if since and len(f) else f

    def add_ann(self, frame: pd.DataFrame) -> int:
        if frame is None or frame.empty:
            return 0
        n = 0
        for ym, part in frame.groupby(frame["ts"].str[:7]):
            p = self.ann_dir / f"{ym}.csv.gz"
            old = self._read(p, ANN_COLS)
            allr = pd.concat([old, part.astype(str)], ignore_index=True).drop_duplicates(["symbol", "ts", "cat", "text"])
            allr = allr.sort_values(["ts", "symbol", "cat"])
            self._write(p, allr[ANN_COLS])
            n += len(allr) - len(old)
        return n

    def prune_ann(self, keep_from: str) -> None:
        for p in self.ann_dir.glob("*.csv.gz") if self.ann_dir.exists() else []:
            if p.name[:7] < keep_from[:7]:
                p.unlink()

    # ---- surveillance lists
    def load_surveillance(self) -> dict:
        p = self.root / "surveillance.json"
        if not p.exists():
            return {}
        try:
            return json.loads(p.read_text())
        except (ValueError, OSError):
            return {}

    def set_surveillance(self, cur: dict, today: str) -> None:
        old = self.load_surveillance().get("stocks") or {}
        for sym, items in cur.items():
            was = {(x.get("list"), x.get("code")): x for x in old.get(sym, [])}
            for it in items:
                prev = was.get((it["list"], it["code"]))
                it["seen"] = (prev or {}).get("seen") or today      # first day this build saw the stock on that list/stage
        (self.root).mkdir(parents=True, exist_ok=True)
        (self.root / "surveillance.json").write_text(json.dumps({"asof": today, "stocks": cur}, sort_keys=True, separators=(",", ":")))

    def backlog(self, key: str, today: dt.date) -> bool:
        """True while older history is still being back-filled (then the list is fetched on every run, not every few hours)."""
        st = self.state
        if key == "shp":
            return len(st.get("shp_windows") or []) < SHP_QUARTERS - 1
        if key == "cr":
            return len(st.get("cr_months") or []) < CR_MONTHS - 1
        if key == "ann":
            lo = st.get("ann_from")
            return not lo or lo > (today - dt.timedelta(days=ANN_DAYS - 7)).isoformat()
        return False

    def due(self, key: str, now: dt.datetime) -> bool:
        last = self.state["last"].get(key)
        if not last:
            return True
        try:
            age = (now - dt.datetime.fromisoformat(last)).total_seconds()
        except ValueError:
            return True
        return age >= (20 * 60 if self.backlog(key, now.date()) else REFRESH_HOURS[key] * 3600)


# --------------------------------------------------------------------------- downloading
class Www:
    """One cookie session on www.nseindia.com (follows NSE's own redirect to whichever host it serves from today)."""

    def __init__(self, session: requests.Session):
        self.s = session
        self.base = WWW
        self.ok = False
        self.blocked = 0

    def open(self) -> bool:
        try:
            r = self.s.get(f"{WWW}{HANDSHAKE}", timeout=25)
            if r.status_code == 200:
                u = urlsplit(r.url)
                self.base = f"{u.scheme}://{u.netloc}"
                self.ok = True
        except Exception as exc:
            log(f"www.nseindia.com unreachable ({exc.__class__.__name__}) - filings lists not refreshed this run")
        return self.ok

    def get(self, path: str):
        if not self.ok or self.blocked >= 3:
            raise RuntimeError("no session")
        time.sleep(0.9)
        try:
            r = self.s.get(f"{self.base}{path}", timeout=60, headers={"Accept": "application/json, text/plain, */*",
                                                                     "X-Requested-With": "XMLHttpRequest",
                                                                     "Referer": f"{self.base}{HANDSHAKE}"})
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}")
            return r.json()
        except ValueError:
            self.blocked += 1
            raise RuntimeError("non-JSON answer (blocked)")
        except RuntimeError:
            self.blocked += 1
            raise
        except Exception as exc:
            self.blocked += 1
            raise RuntimeError(exc.__class__.__name__)


def _dmy(d: dt.date) -> str:
    return d.strftime("%d-%m-%Y")


def _q_windows(today: dt.date, n: int):
    """3-month filing windows, newest first: (from, to)."""
    y, m = today.year, (today.month - 1) // 3 * 3 + 1
    out = []
    for _ in range(n):
        a = dt.date(y, m, 1)
        b = (dt.date(y + (m + 3 > 12), (m + 3 - 1) % 12 + 1, 1) - dt.timedelta(days=1))
        out.append((a, min(b, today)))
        m -= 3
        if m < 1:
            m, y = m + 12, y - 1
    return out


def update_all(store: ResearchStore, session: requests.Session, now: dt.datetime) -> dict:
    """Refresh whatever is due. Never raises: every list is independent and best effort."""
    done = {}
    today = now.date()
    st = store.state
    need = [k for k in REFRESH_HOURS if store.due(k, now)]
    if not need:
        log("filings lists are fresh; nothing to download")
        return done
    www = Www(session)
    if not www.open():
        return done
    stamp = now.replace(microsecond=0).isoformat()

    # ---- shareholding patterns: the current filing window every time, older windows a few per run
    if "shp" in need:
        try:
            got = set(st.get("shp_windows") or [])
            wins = _q_windows(today, SHP_QUARTERS)
            todo = [wins[0]] + [w for w in wins[1:] if w[0].isoformat() not in got][:SHP_BACKFILL]
            n = 0
            for a, b in todo:
                rows = www.get(f"/api/corporate-share-holdings-master?index=equities&from_date={_dmy(a)}&to_date={_dmy(b)}")
                n += store.add_shp(parse_shp(rows if isinstance(rows, list) else []))
                if (a, b) != wins[0] or b < today:
                    got.add(a.isoformat())
            st["shp_windows"] = sorted(got)
            st["last"]["shp"] = stamp
            done["shp"] = n
            log(f"shareholding patterns: {len(todo)} window(s), {n} new row(s)")
        except Exception as exc:
            log(f"shareholding patterns skipped ({exc})")

    # ---- surveillance lists
    if "surv" in need:
        try:
            asm = www.get("/api/reportASM")
            gsm = www.get("/api/reportGSM")
            cur = parse_surveillance(asm, gsm)
            if cur or (isinstance(gsm, list) and isinstance(asm, dict)):
                store.set_surveillance(cur, today.isoformat())
                st["last"]["surv"] = stamp
                done["surv"] = len(cur)
                log(f"surveillance lists: {len(cur)} stock(s)")
        except Exception as exc:
            log(f"surveillance lists skipped ({exc})")

    # ---- credit ratings: this month every time, older months a few per run
    if "cr" in need:
        try:
            got = set(st.get("cr_months") or [])
            months, y, m = [], today.year, today.month
            for _ in range(CR_MONTHS):
                months.append((y, m))
                m -= 1
                if m < 1:
                    m, y = 12, y - 1
            todo = [months[0]] + [x for x in months[1:] if f"{x[0]}-{x[1]:02d}" not in got][:CR_BACKFILL]
            keep_from = dt.date(months[-1][0], months[-1][1], 1).isoformat()
            n = 0
            for (yy, mm) in todo:
                a = dt.date(yy, mm, 1)
                b = min(dt.date(yy + (mm == 12), mm % 12 + 1, 1) - dt.timedelta(days=1), today)
                rows = www.get(f"/api/corporate-credit-rating?index=equities&from_date={_dmy(a)}&to_date={_dmy(b)}")
                n += store.add_cr(parse_cr(rows if isinstance(rows, list) else []), keep_from)
                if (yy, mm) != months[0]:
                    got.add(f"{yy}-{mm:02d}")
            st["cr_months"] = sorted(got)
            st["last"]["cr"] = stamp
            done["cr"] = n
            log(f"credit ratings: {len(todo)} month(s), {n} new row(s)")
        except Exception as exc:
            log(f"credit ratings skipped ({exc})")

    # ---- announcements: from the last covered day to today, then older 7-day windows a few per run
    if "ann" in need:
        try:
            floor = today - dt.timedelta(days=ANN_DAYS)
            hi = dt.date.fromisoformat(st["ann_to"]) if st.get("ann_to") else None
            lo = dt.date.fromisoformat(st["ann_from"]) if st.get("ann_from") else None
            n = 0
            a = max(floor, (hi - dt.timedelta(days=2)) if hi else today - dt.timedelta(days=6))
            while a <= today:                                   # forward: never more than 7 days per call
                b = min(a + dt.timedelta(days=6), today)
                rows = www.get(f"/api/corporate-announcements?index=equities&from_date={_dmy(a)}&to_date={_dmy(b)}")
                n += store.add_ann(parse_ann(rows if isinstance(rows, list) else []))
                lo = a if lo is None else min(lo, a)
                st["ann_to"] = b.isoformat()
                st["ann_from"] = lo.isoformat()
                a = b + dt.timedelta(days=1)
            k = 0
            while lo and lo > floor and k < ANN_BACKFILL:       # backward
                b = lo - dt.timedelta(days=1)
                a = max(floor, b - dt.timedelta(days=6))
                rows = www.get(f"/api/corporate-announcements?index=equities&from_date={_dmy(a)}&to_date={_dmy(b)}")
                n += store.add_ann(parse_ann(rows if isinstance(rows, list) else []))
                lo = a
                st["ann_from"] = lo.isoformat()
                k += 1
            store.prune_ann(floor.isoformat())
            st["last"]["ann"] = stamp
            done["ann"] = n
            log(f"announcements: {n} new row(s), covered {st.get('ann_from')} .. {st.get('ann_to')}")
        except Exception as exc:
            log(f"announcements skipped ({exc})")

    store.save_state()
    return done
