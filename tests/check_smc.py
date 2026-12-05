"""
Check the Swing Lab page's SMC engine (JavaScript, in site/swinglab.html) against this Python reference,
which follows Market Lab's sx/structure.py + sx/smc.py (swings, BOS/CHoCH, order blocks, fair-value gaps)
plus the page's liquidity sweeps. Needs node and a built site/sl-hist/.

    python tests/check_smc.py [SYMBOL ...]
"""
import json
import re
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def swings(B, n):
    H, L = B["h"], B["l"]
    out = []
    for i in range(n, len(H) - n):
        if H[i] == max(H[i - n:i + n + 1]):
            out.append({"i": i, "kind": "H", "price": H[i], "conf": i + n})
        if L[i] == min(L[i - n:i + n + 1]):
            out.append({"i": i, "kind": "L", "price": L[i], "conf": i + n})
    last = {"H": None, "L": None}
    for s in out:
        p = last[s["kind"]]
        s["label"] = s["kind"] if p is None else ("HH" if s["price"] > p else "LH") if s["kind"] == "H" else ("HL" if s["price"] > p else "LL")
        last[s["kind"]] = s["price"]
    return out


def events(B, sw):
    by = [s for _, s in sorted(enumerate(sw), key=lambda x: (x[1]["conf"], x[0]))]
    ev, sweeps = [], []
    trend, hi, lo, used_hi, used_lo, sw_h, sw_l, j = 0, None, None, -1, -1, -1, -1, 0
    for i, c in enumerate(B["c"]):
        while j < len(by) and by[j]["conf"] <= i:
            if by[j]["kind"] == "H":
                hi = by[j]
            else:
                lo = by[j]
            j += 1
        if hi and c > hi["price"] and used_hi != hi["i"]:
            ev.append({"i": i, "type": "CHoCH" if trend < 0 else "BOS", "dir": "bull", "level": hi["price"], "from": hi["i"]})
            trend, used_hi = 1, hi["i"]
        elif lo and c < lo["price"] and used_lo != lo["i"]:
            ev.append({"i": i, "type": "CHoCH" if trend > 0 else "BOS", "dir": "bear", "level": lo["price"], "from": lo["i"]})
            trend, used_lo = -1, lo["i"]
        if hi and used_hi != hi["i"] and sw_h != hi["i"] and B["h"][i] > hi["price"] and c < hi["price"]:
            sweeps.append({"i": i, "dir": "bear", "level": hi["price"], "from": hi["i"]})
            sw_h = hi["i"]
        if lo and used_lo != lo["i"] and sw_l != lo["i"] and B["l"][i] < lo["price"] and c > lo["price"]:
            sweeps.append({"i": i, "dir": "bull", "level": lo["price"], "from": lo["i"]})
            sw_l = lo["i"]
    return ev, sweeps, trend


def order_blocks(B, ev):
    o, h, l, c = B["o"], B["h"], B["l"], B["c"]
    out = []
    for e in ev:
        k, s = e["i"], 1 if e["dir"] == "bull" else -1
        j = next((m for m in range(k - 1, max(k - 15, 0), -1) if (c[m] < o[m] if s > 0 else c[m] > o[m])), None)
        if j is None:
            continue
        ob = {"dir": s, "lo": l[j], "hi": h[j], "i": j, "formed": k, "type": e["type"], "tested": False, "broken": -1}
        for m in range(k + 1, len(c)):
            if not ob["tested"] and (l[m] <= ob["hi"] if s > 0 else h[m] >= ob["lo"]):
                ob["tested"] = True
            if c[m] < ob["lo"] if s > 0 else c[m] > ob["hi"]:
                ob["broken"] = m
                break
        out.append(ob)
    return out


def fvgs(B):
    h, l = B["h"], B["l"]
    out = []
    for i in range(2, len(h)):
        g = None
        if l[i] > h[i - 2]:
            g = {"dir": 1, "lo": h[i - 2], "hi": l[i], "i": i}
        elif h[i] < l[i - 2]:
            g = {"dir": -1, "lo": h[i], "hi": l[i - 2], "i": i}
        if not g:
            continue
        g["touched"], g["filled"] = -1, -1
        for m in range(i + 1, len(h)):
            if g["touched"] < 0 and (l[m] <= g["hi"] if g["dir"] > 0 else h[m] >= g["lo"]):
                g["touched"] = m
            if l[m] <= g["lo"] if g["dir"] > 0 else h[m] >= g["hi"]:
                g["filled"] = m
                break
        out.append(g)
    return out


def read(B, n):
    sw = swings(B, n)
    ev, sweeps, trend = events(B, sw)
    return {"swings": sw, "events": ev, "sweeps": sweeps, "trend": trend, "obs": order_blocks(B, ev), "fvgs": fvgs(B)}


def canon(o):
    """JSON-comparable form: JavaScript prints 5452 where Python prints 5452.0."""
    if isinstance(o, dict):
        return {k: canon(v) for k, v in o.items()}
    if isinstance(o, list):
        return [canon(v) for v in o]
    if isinstance(o, bool) or o is None or isinstance(o, str):
        return o
    return round(float(o), 6)


def bars(sym):
    k = zlib.crc32(sym.encode()) % 128
    s = (ROOT / "site" / "sl-hist" / f"h{k:02d}.js").read_text()
    rec = json.loads(s[s.index(",") + 1:s.rindex(")")])["s"][sym]
    B = {"o": [], "h": [], "l": [], "c": []}
    for j, c in enumerate(rec["c"]):
        if c is None:
            continue
        B["c"].append(c / 100)
        B["o"].append((c + rec["o"][j]) / 100)
        B["h"].append((c + rec["h"][j]) / 100)
        B["l"].append((c + rec["l"][j]) / 100)
    return B


def main():
    syms = sys.argv[1:] or ["HAL", "RELIANCE", "TIPSMUSIC", "ICICIBANK", "BAJFINANCE", "WELSPUNLIV", "SAREGAMA"]
    page = (ROOT / "site" / "swinglab.html").read_text()
    js = page[page.index("const SMC = {"):page.index("/* ============================================================ end SMC engine */")]
    data = {s: bars(s) for s in syms}
    with tempfile.TemporaryDirectory() as td:
        Path(td, "in.json").write_text(json.dumps(data))
        Path(td, "run.js").write_text(js + "\nconst fs=require('fs');const D=JSON.parse(fs.readFileSync(process.argv[2]));const o={};"
                                      "for(const k in D){o[k]={d:SMC.read(D[k],3),w:SMC.read(D[k],2)};}console.log(JSON.stringify(o));")
        out = json.loads(subprocess.check_output(["node", str(Path(td, "run.js")), str(Path(td, "in.json"))]))
    bad = 0
    for s in syms:
        for tag, n in (("d", 3), ("w", 2)):
            ref, got = read(data[s], n), out[s][tag]
            for part in ("swings", "events", "sweeps", "obs", "fvgs", "trend"):
                if json.dumps(canon(ref[part]), sort_keys=True) != json.dumps(canon(got[part]), sort_keys=True):
                    bad += 1
                    print(f"MISMATCH {s} n={n} {part}")
        r = read(data[s], 3)
        print(f"{s:12} {len(data[s]['c'])} bars: {len(r['swings'])} swings, {len(r['events'])} BOS/CHoCH, {len(r['obs'])} order blocks, "
              f"{len(r['fvgs'])} FVGs, {len(r['sweeps'])} sweeps, trend {r['trend']:+d}")
    print("ALL MATCH" if not bad else f"{bad} mismatches")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
