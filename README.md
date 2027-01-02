# NSE Camarilla Screener

A free web screener for **all NSE stocks**. It refreshes itself from NSE every day. You can filter by
**Camarilla pivot levels** (R2 / R3 / R4 / R5, S-levels, any period) together with **Screener.in-style
fundamentals** (P/E, ROCE, ROE, growth, debt, Piotroski …).

It runs on GitHub's free services. No server, no subscription, nothing to install. Open the link on
any laptop or phone with internet and the newest data loads.

```
NSE official files ──► GitHub Action (daily after close + every 30 min in market hours)
                         • downloads new bhavcopy days, adjusts splits/bonuses
                         • pulls fundamentals for every NSE stock in one request
                         • writes site/data.js
                                   │
                                   ▼
                     GitHub Pages website  ──►  you open the link → latest data loads
```

---

## 1. One-time setup (about 10 minutes)

1. **Create a free GitHub account** at <https://github.com/signup> (skip this if you already have one).
2. **Create a repository:** click **+ → New repository**.
   - Name: `nse-screener` (any name works).
   - Visibility: **Public**. GitHub Pages and Actions are free for public repos. The repo only holds public market data.
   - Tick **Add a README file** → **Create repository**.
3. **Turn on Pages:** repo **Settings → Pages → Build and deployment → Source: _GitHub Actions_**.
4. **Allow the robot to save data:** **Settings → Actions → General → Workflow permissions →
   _Read and write permissions_ → Save**.
5. **Upload this project:** on the repo's **Code** tab click **Add file → Upload files**. Drag in
   *everything inside* this folder (`.github`, `scripts`, `site`, `tests`, `requirements.txt`, `run_local.bat`,
   `README.md` …), then click **Commit changes**.
   > **The workflow file must sit at `.github/workflows/update.yml`.** If the `.github` folder didn't
   > upload (or you're working from the unzipped copy in your Analytics project folder, which doesn't have
   > it), click **Add file → Create new file**. Type the name `.github/workflows/update.yml`, paste in the
   > contents of **`workflow-update.yml`** (an identical copy), and commit.
6. **First run:** the upload starts the workflow automatically. To start it by hand, open
   **Actions → Update screener data → Run workflow**. The first run back-fills about 2 years of NSE
   history and takes **10–15 minutes**. Later runs take 1–2 minutes.
7. **Open your screener:** `https://<your-github-username>.github.io/nse-screener/`. The link is also
   under **Settings → Pages**. Bookmark it on your laptop and phone.

After setup it maintains itself. The schedule (IST, Mon–Fri):

| Time | What happens |
|---|---|
| 09:45 – 15:15, every 30 min | Live prices refreshed (TradingView, ≈15-min delayed) |
| 15:35 | Closing prices |
| 18:15, 20:00, 22:00 | Official NSE bhavcopy for the day (retries if NSE publishes late) |
| 08:00 daily | Safety run, also picks up special weekend sessions (Budget day, Muhurat) |

To refresh by hand at any time, use **Actions → Update screener data → Run workflow**. The page's
**↻ Reload data** button picks up the newest file without leaving the page.

---

## 2. Using the screener

**Quick screens** (one click): Above R4 (breakout) · Between R3 & R4 · Between R2 & R3 · Near R3/R4 (±2%) ·
Crossed above R4/R3 in last 5 days · Touched R4 this period · Above R5 · Between S3 & S4 · Below S3/S4 ·
Above last year's R4 · Between last year's R3 & R4.

**Pivot levels panel**
- **Type:** Camarilla (default), Traditional, Classic, Fibonacci, Woodie, DM. These are the same formulas as
  TradingView's *Pivot Points Standard*.
- **Period:** Yearly (default), Quarterly, Monthly, Weekly, Daily.
  *Your TradingView chart is on 1W with pivots on "Auto". On a weekly chart, Auto means **Yearly** levels,
  which is why the default here is Yearly.*
- **Levels for:** *This period* is exactly what the chart shows (TradingView's current segment). Levels roll
  over when a new period starts: on 1 January every stock's yearly levels switch to the new year's values, built
  from last year's H/L/C, just like TradingView starts a new segment. *Last period* shows the levels that applied
  during the previous period (TradingView's previous segment, e.g. the 2026 levels during 2027), so last year's
  R4/R3 setups stay searchable. *Next period* builds developing levels from the period in progress, for example
  tomorrow's daily levels after today's close.
- **Round levels to tick size** (on by default): levels are shown rounded to the stock's NSE tick (₹0.01 below
  ₹250, ₹0.05 up to ₹1,000, ₹0.10 up to ₹5,000 …), exactly as TradingView prints them (704.875 → 704.90).
- **Yearly R4 breakout tracker** (*Columns* and the *Yearly R4 breakout* filters, plus a card in each stock's
  detail panel): for this year's and last year's yearly Camarilla levels, the first session that closed above R4
  and R3, days since, and the maximum run-up since (highest high ÷ level, like TradingView's ruler from the R4 line).
- **Conditions:** build any rule you like, and combine several with *Match all / Any*.
  `[Price | Period high | Period low | Period open] [above | below | between | within ±% of | crossed above | crossed below] [R1…R5, S1…S5, P, prev-period High/Low/Close]`

**Universe:** search, Nifty index (50 / Next 50 / 100 / 200 / 500 / Midcap 150 / Smallcap 250 /
Microcap 250 / outside Nifty 500), sector, F&O only, SME on/off, BE/BZ series on/off.

**Fundamentals & technicals:** each metric has a min/max box. Leave a box blank to ignore it.

**Table:** click a header to sort. Use the level chips (R5 … PL) to choose which levels appear as columns.
*Δ% vs* shows the distance from any level. **Columns** adds or removes any of the ~60 metrics, and
**Export CSV** opens the list in Excel.

**Can't find a stock?** Type its symbol or name in *Find a missing stock* above the table. It searches every
stock whatever filters are on, says whether the stock is in your list, and opens its panel with a checklist of
your filters: a ✗ marks the filter that hides it, with the stock's own numbers (for example "CMP 1,335.10 is below
R2 1,480.30"). The Universe search box does the same for its matches: stocks that match the text but are hidden by
another filter are listed above the table. The **Zones** row shows how many of the stocks that pass your other
filters sit in each zone (> R5, R4–R5 … < S5); click a zone to list its stocks. At the start of a year, quarter or
month nearly every stock is between S1 and R1, because Camarilla levels are built around the previous close. Use
*Last* under "Levels for" to keep working with the previous period's levels.

**Stock detail:** click any row. You get a Screener.in-style ratio card (including EPS growth over 3 and 5 years),
the full level table for all 5 periods (nearest level highlighted), links to Screener.in, the TradingView chart and NSE,
and one-click links to the same stock on the Swing Lab, Momentum, Research Desk and Episodic Pivot pages. Every page's
stock panel has these cross links.

**Saving screens:** the page address holds all your filters, so bookmark it to keep a screen. Your
last-used screen also comes back automatically.

---

## 2b. Sector Rotation & Relative Strength page

The same site has a second page: **`https://<your-github-username>.github.io/<repo>/rotation.html`**
(also linked from the screener's header). It is built in the same workflow run and uses the same
NSE history, plus NSE's daily file of **all ~190 NSE indices** and the index constituent lists.

| Tab | What it shows |
|---|---|
| **Overview** | Market regime (Nifty 50/500, midcaps vs large caps, VIX), where every sectoral index sits in the rotation, quadrant-change alerts, breadth, RS leaders and "RS new high before price" setups |
| **Relative Rotation Graph** | Animated RRG with tails. Universes: core sectors, all sectoral / thematic / broad / strategy indices, the **stocks of any index** (e.g. Nifty Bank stocks vs Nifty Bank), a custom pick or a watchlist. Any index can be the benchmark. Daily or weekly, adjustable tail and lookback, ▶ play through history |
| **Sector Rotation** | Leadership table (1D…1Y relative returns, rotation score, rank change 1W/4W, daily + weekly quadrant, % of constituents above 50/200 DMA, average RS of members), 13-week rank-history heatmap, Dorsey-Wright-style relative-strength matrix |
| **Sector Leaders** | Pick a sector/theme → its constituents ranked by RS Rating, Mansfield RS and RRG quadrant **vs the sector index**, RS-line new highs, stage, trend template |
| **Relative Strength** | Every NSE stock with institutional RS metrics: **RS Rating 1–99** (IBD method), Mansfield RS, RS-line 52-week high / new-high-before-price, RRG quadrant vs Nifty 500 and vs its sector, Weinstein stage, Minervini trend template, up/down volume, delivery %. Quick screens, filters, CSV export, click a stock for price + RS line + Mansfield charts |
| **Ratio Charts** | Any stock/index ÷ any stock/index (or up to 8 numerators rebased to 100), 50/200-day SMA and RSI of the ratio, 52-week range position, one-click popular ratios (Midcap/Nifty, Equal-weight/Nifty 500, High Beta/Low Vol …) |
| **Market Breadth** | Strike-style diffusion indicators for Nifty 50/100/200/500, Midcap 150, Smallcap 250, Microcap 250, F&O, all NSE and every sector: % above 20/50/100/200 SMA, % RSI ≥ 50, % MACD buy, % ADX ≥ 25, % RMI > 50, new 1M/3M/52W highs & lows, A/D line, McClellan Oscillator & Summation Index, Zweig breadth thrust, 4% movers, sector participation table |
| **Heatmap** | Treemap of any universe sized by market cap, coloured by 1D…6M return, RS Rating or Mansfield RS (colour-blind-safe option) |
| **Methodology** | Every formula and data source |

**Watchlists** (★ in the header) are saved in your browser and can be used as a universe in the RRG,
Relative Strength, Heatmap and Ratio tabs.

Notes
- The RRG uses a public smoothed approximation of the proprietary JdK RS-Ratio / RS-Momentum; the
  quadrants and rotation behave the same, exact values can differ a little from Strike/StockCharts.
- Strike's "RMI" diffusion uses its proprietary Rohit Momentum Indicator. This page uses Roger
  Altman's published Relative Momentum Index (RMI 20, 5) instead.
- During market hours, indices that TradingView doesn't carry are **estimated** from their
  constituents until NSE's official close arrives (the header shows how many).
- Breadth history uses today's index constituents (survivorship bias).
- This page always reads the **last 760 NSE sessions** (about three years). It shows the last 500 and uses the
  260 before them only to warm up the 200-day averages, 52-week highs / lows and the smoothed indicators, so the
  charts are complete from their first point on every day of the year. (It used to read "from 1 Jan two years
  back", and the breadth charts lost their first 200 sessions of 200-DMA and 52-week readings on every 1 January.)
- Breadth universes also include Nifty Total Market, Nifty LargeMidcap 250 and Nifty MidSmallcap 400.

## 2c. Smart Money & Institutional page

The third page, **`https://<your-github-username>.github.io/<repo>/smartmoney.html`** (linked from both other
headers), shows where large, delivery-backed money is active. It is built in the same workflow run from NSE's
own files: delivery (`sec_bhavdata_full`), the F&O bhavcopy, participant-wise open interest, bulk/block deals
and FII/DII figures.

| Tab | What it shows |
|---|---|
| **Dashboard** | Smart-money breadth (buy-side vs sell-side footprints under the Nifty), spikes, accumulation vs distribution, FII long %, FII/DII cash, top footprints, gradual-inflow streaks, strongest accumulation, setups that fired, live heavy-volume movers, sector smart-money map |
| **SMF Sheet** | The SMF-style grid: every stock × the last 10–60 sessions, coloured like the demo sheet (red < 3 < green, ≥ 8 bold) with ▲/▼ buy/sell-bias marks, sortable by any day, CSV export in the same layout |
| **SMF Screener** | Presets (SMF ≥ 3.5, gradual inflow, spike ≥ 8, buy/sell-side footprints, retest of SMF zone, quiet delivery accumulation, long build-up, institutional deals, live RVOL …) plus min/max filters on ~18 metrics |
| **Institutional Accumulation** | Institutional Score 0–100 (delivery, footprint balance, money flow, trend/RS, F&O OI + deals) with components, Wyckoff phase map now vs 20 sessions ago, score jumps |
| **Market Setups** | 18 rule-based setups (SMF inflow/spike/footprints, absorption, SMF-zone retest, pocket pivot, delivery breakout, quiet accumulation, Wyckoff spring/upthrust, VCP, episodic pivot, NR7, F&O build-ups, institutional deal buying) with today's signals and their historical hit rates |
| **Post-move Analysis** | For every setup and SMF bucket: average return after 1/3/5/10/20 sessions, win rate, MFE/MAE, "+10% before −5%", edge vs the all-stock baseline; recent signals and what happened since |
| **F&O & Deals** | Long/short build-up, short covering, long unwinding (expiry-adjusted OI), PCR; bulk & block deals classified by client type with intraday round-trips removed, net institutional value by stock |
| **FII / DII** | FII index-futures long %, net index futures by participant, participant OI table, FII/DII cash, Nifty/Bank Nifty PCR |
| **Methodology** | Every formula and source |

Click any stock for a chart with candles, SMF bars, delivery %, volume and futures OI, its SMF zones, setup
history with outcomes, deals, and a **Copy SMF zones (Pine)** button that draws the zones on your TradingView chart.

**SMF score.** `SMF = 3.13 × (DPT ÷ 20-day average DPT)^0.571`, with DPT = deliverable quantity ÷ number of
trades. Fitted to the public SMF demo sheet (Mar–Apr 2025) against NSE's delivery files: R² = 0.945 on 5,366
stock-days. Same scale: ≈3 normal, ≥ 3.5 favourable, rising 3.5 → 4 → 4.5 = gradual inflow, ≥ 8 sharp move.

Notes
- NSE publishes delivery only after the close, so SMF scores update with the 18:15 run. During market hours the
  page shows live price, time-of-day-adjusted relative volume and provisional price/volume setups.
- The first run back-fills about two years of delivery files and the last ~260 sessions of F&O and participant
  files (a few extra minutes; F&O completes over two runs). Deal history back-fill uses NSE's report API and
  fills a little each run where NSE allows it; FII/DII cash history starts on the day the page is installed.
- The page's window starts on **1 Jan of last year** (delivery and F&O files older than that are deleted on the
  first run of each January, so the SMF sheet, the signals and the statistics then reach back one year and grow to
  two by December). Prices are read from at least 13 months earlier (never fewer than 760 sessions in all, the
  same as the rotation page) as look-back only: the 52-week high, the 200-day average, the RS Rating and the
  price-and-volume setups of the window's first months are therefore complete, and nothing before the window is
  published. Setups that need delivery figures still start about three weeks into the window.

## 2d. Swing Lab page

The fourth page, **`https://<your-github-username>.github.io/<repo>/swinglab.html`** (linked from every header),
backtests swing rules on about five years of NSE data and shows which stocks are setting up today. It re-creates
the Swing Lab of [Market Lab](https://github.com/heysanjeevv/market-lab) (MIT) on this repository's own NSE store and
adds the systems from the project handbooks.

| Tab | What it shows |
|---|---|
| **Radar** | Market filter (Nifty vs its 200-DMA) and breadth regime; stocks whose setup is ready (buy-above price, distance, stop, risk, target, volume needed), rules that fired at the last close, open positions and recent exits of the model portfolios. Live prices mark setups that are above their trigger during the day (provisional). |
| **Your systems** | +10% swing, Trend (20-day-low exit), Leader breakout (200-SMA exit), Pocket Pivot R4 playbook, and Market Lab's VCP system: model portfolios vs Nifty 50 and the equal-weight universe, year by year, results by market condition, and the same trades with other market gates or the next-day entry |
| **Strategy leaderboard** | 25 rules (23 from Market Lab + your R4/52-week breakout and Pocket Pivot R4) × 11 exits (Market Lab's 7 + your 4): trades, win %, net per trade, R, excess over the universe per trade and per 20 days held, in- and out-of-sample, model-portfolio CAGR / drawdown, "working" flag |
| **Which stocks it works in** | For each rule or system: results by market condition, Nifty trend, RS Rating, liquidity rank, turnover, daily swing and sector, plus the stocks where it worked best |
| **Methodology** | Data, universe, costs, how rules are judged, every rule and exit |

Click any stock (or search for it) for its **chart**: daily or weekly candles with smart-money layers (structure
BOS/CHoCH with HH/HL/LH/LL, order blocks, fair-value gaps, liquidity levels and sweeps), yearly Camarilla
R3/R4/R5/S3/S4, EMAs and the selected rule's past trades with stop/target boxes; a side panel with the setup now
(buy above / stop / target / risk : reward), the rule's record on that stock and every trade. Below it, a
**research note in plain words**: what the company does, the last 8 quarters of results, valuation against its
industry, peers, which parts of the economy move it (with 3-month moves of crude, the rupee, copper, the S&P 500,
bond yields and gold), a score out of 100 and a strengths / weaknesses / opportunities / threats list.

Notes
- Universe: each day the 800 most liquid main-board stocks (60-day median turnover, close ≥ ₹20, ≥ 252 sessions),
  point in time and survivorship-free (delisted stocks stay in until their last session). Costs 0.341% a round
  trip (0.541% outside the 400 most liquid). Signals at the close; entry at the next open, and for your systems also
  at the signal day's close.
- The NSE store keeps **five to six years** (from 1 Jan five years back; the first year only warms up the
  indicators, so the backtest covers four to five years of signals). On 1 January the oldest year is dropped: once a
  year the test window shortens by a year and the numbers move. The first runs after installing (or after this
  window was lengthened) back-fill the older years from NSE's older bhavcopy files, ~420 calendar days per run
  (newest first). For 2022–23, when NSE published no share counts, splits and bonuses also use the
  ratios NSE announced in its corporate-action file.
- Research notes use TradingView's screener feed (one request per run); company summaries come from Wikipedia,
  fetched by your browser. If TradingView does not answer, charts and the backtest still publish.
- Checks: `python tests/check_swinglab.py` (the Market Lab port reproduces HAL's two VCP trades from Market Lab's
  README) and `python tests/check_smc.py` (the page's smart-money engine against a Python reference).

## 2e. Intraday Pulse page

The fifth page, **`https://<your-github-username>.github.io/<repo>/intraday.html`** (linked from every header), is a
board for the trading day: how every F&O stock has moved **since the open**, which sectors are beating Nifty, which
stocks are past their daily Camarilla levels, and a tape of events as they happen. It started from Market Lab's
"F&O since the open" view and adds this site's levels, sectors and Swing Lab setups.

| Tab | What it shows |
|---|---|
| **Since the open** | Index tiles; a line for every stock (% since the open, or vs the previous close, or in ATRs) with the top and bottom names labelled and Nifty in bold; breadth through the day (stocks up vs down, % above VWAP); strongest / weakest lists; a heat map of tiles with sparklines. Choose F&O stocks, Nifty 50, Nifty 500, all tracked stocks, any sector or your watchlist. |
| **Sectors vs Nifty** | 33 sector, theme and size groups built from their NSE members (free-float weighted) next to the actual index where TradingView carries it: move since the open vs Nifty, breadth, leaders and laggards. Click a sector to open its stocks. |
| **Levels & events** | Index Camarilla table; one-click lists (above daily R4, R3–R4, S4–S3, below S4, rejected at R3, bounced at S3, above / below the previous day's high / low, above the previous week's high, gap up holding / fading, gap down, opening drive, heavy volume, opening-range breakout, at a 52-week high, above yearly R4, near a Swing Lab trigger, watchlist) with the nearest level for each stock; the live event tape with filters; CSV export. |
| **Methodology** | Data, delay, recorded vs sketched lines, every measure and event. |

Click a stock for its day chart (recorded line, sketched gaps, VWAP, previous close, PDH / PDL, daily R3–R5 / S3–S5,
yearly R4, 52-week high, opening range and Swing Lab trigger lines), its numbers and its events, with links to the
Swing Lab chart, TradingView and NSE. Star stocks (★) for a watchlist; *Notify me* shows browser notifications for
watchlist events while the page is open.

Notes
- Prices come from TradingView's free screener feed, **about 15 minutes delayed**. The page reads it once a minute
  from 09:15 to 16:15 IST, also in a background tab. The time shown is the time of the data, not of the fetch.
- No free source gives a website the day's minute history, so the page **records the day in your browser**
  (localStorage; it survives a reload). Before you opened it, or while the computer slept, lines are **sketched**
  from the opening prices of TradingView's current 4-hour … 5-minute bars and shaded grey. Keep the tab open in market
  hours for a full recording. Each browser keeps its own record; nothing is sent anywhere.
- The workflow writes a small helper, `site/intraday-data.js`, after each NSE close (stock lists, the last 10
  sessions, ATR, 20-day volume, 52-week / yearly levels, free-float weights, Swing Lab setups ready at the close).
- **Yearly levels** (R4, R3 and last year's R4) come from whole calendar years, rounded to the stock's NSE tick
  like the screener. They switch for every stock on the first session of January; the page does that by itself
  that morning. Presets: *Above yearly R4*, *Yearly R3–R4*, *Above last year's R4*.
- The Stocks menu's size indices: Nifty 100, Next 50, Midcap 100, Smallcap 100, Nifty 200, Midcap 150, Smallcap 250.
- Educational research, not a trading terminal: check your broker's live price before acting.

## 2f. Momentum page

The sixth page, **`https://<your-github-username>.github.io/<repo>/momentum.html`** (linked from every header), rebuilds
the *Momentum ranking* screener from Market Strength's video "How to find momentum stocks before they break out?" on
this repository's NSE store, and goes further: other ways to score, a near-breakout screen tied to the ranking, a
month-end history and a backtest after Indian tax against NSE's own momentum indices.

| Tab | What it shows |
|---|---|
| **Momentum ranking** | Pick how much the 1-year, 6-month, 3-month and 1-month returns count (sliders, or presets 50/20/30/0, Equal 25, Long-term 60/30/10/0, Short-term 0/20/40/40, plus NSE's momentum-index recipe, classic 12-1 and balanced ranks). Score as weighted returns (the video's method), weighted percentile ranks or risk-adjusted z-scores; optionally skip the latest month. Universe (Nifty Total Market, Nifty 50 … Microcap 250, F&O, all liquid stocks, ★ watchlist), sector, top N, liquid only, above 200 DMA, trend checks, max per sector; stocks or ETFs. Rank change vs a week ago, *New* entries, momentum rating, RS, trend template dots, distance from the 52-week high and from the nearest pivot. **As of** any past month-end, with what each stock did the next month. CSV and share link. |
| **Near breakout** | Stocks closing just below a pivot (a high near the 52-week high, followed by 5 lower highs, not yet cleared by a close) with a tight 10-week range, above the 50 DMA and passing most trend checks; *Only momentum leaders* keeps those your ranking also likes. New / dropped / broke out since the last session. |
| **Sectors** | Where the momentum leaders are (share of the top N vs share of the universe), median 1M–1Y returns, breadth and the leaders of each NSE sector. |
| **Backtest** | Monthly (or 2- / 3-monthly) rebalance of your top N with a holding buffer, point-in-time stock filters (market cap, traded value, price, BE), optional market filter, sector cap, costs and STCG / LTCG. Equity curve vs Nifty 50 / 500 / Nifty500 Momentum 50 / Nifty200 Momentum 30, drawdown, years, monthly heat map, the swap list at every rebalance, holdings now and a preview of the next rebalance, every preset × method compared, a decile / IC check of the score, all trades. Saved setups and share links. |
| **Watchlist & alerts** | The ★ watchlist (shared with the Intraday Pulse page) with momentum, RS, trend and pivot status; alerts for price ≥ / ≤, a close above the pivot, a 52-week high, an RS-line high or entering the top N, with browser notifications while the page is open. |
| **Methodology** | Every formula, the checks against the video, and the backtest's assumptions and limits. |

Click a stock for its chart (daily / weekly, 3M–5Y, EMA 21 / 50, SMA 200, Darvas boxes, the pivot line, 52-week high,
volume as a multiple of its average, RS line vs Nifty 500), performance, trend template, how its score is built, a
position-size calculator and alerts; ‹ Prev / Next › steps through the list.

Notes
- Checked against the video: on 16 Oct 2026 the 1M / 3M / 6M returns, distance from the 52-week high and the scores
  (CUPID +90.4, STLTECH +76.5, SKYGOLD +71.2 …) match Market Strength's table, and the near-breakout pivots and 10-week
  ranges match its list for all six stocks; its "End of Aug 2026" table (month-end returns and next-month results) is
  reproduced exactly. `python tests/check_momentum.py` repeats these checks.
- The workflow writes `site/momentum-data.js` (~0.8 MB), `site/momentum-hist.js` (month-end snapshots, ~5 MB, loaded
  when needed) and `site/mo-hist/` (chart files, loaded per stock) after each NSE close, in about a minute.
- In market hours the page reads TradingView's screener feed once a minute (≈15 min delayed); RS Rating and pivots stay
  on the last NSE close.
- The backtest's comparison table runs every weighting over the same period (from the first month-end on which all of
  them can be scored), so its CAGR and drawdown columns can be compared row with row.

## 2g. Research Desk page

The seventh page, **`https://<your-github-username>.github.io/<repo>/research.html`** (linked from every header), turns
an institutional research brief into a report for every liquid NSE stock. The brief asks for nine sections: business
quality, financial health, management and governance, growth, valuation, competitive positioning, technical structure,
risks and an investment-committee verdict with a weighted score out of 100 and a veto. The page does everything that
numbers and exchange filings can settle, by fixed rules, and hands the judgement calls to Claude with a ready brief.

| Tab | What it shows |
|---|---|
| **Coverage** | Every covered company with its score out of 100, decision (Buy / Hold / Watchlist / Avoid), type (compounder, growth, cyclical, value, speculative, avoid), the six section scores, price against base-case value and the entry price. Filters for universe, sector, type, decision, score and veto; CSV. |
| **Company report** | The nine sections for one company: executive summary; compounder tests; 5–8 year financials, cash conversion, debt, working capital and capital allocation; promoter holding, auditor / rating / filing events, three positives and three warnings; bear / base / bull scenarios you can edit; value per share by method with the calculation shown; P/E band; peers; chart with 20/50/100/200-day averages, support and resistance; five risks with early warnings; weighted calculation, final assessment and a four-quarter monitoring list. Print / PDF. |
| **Compare** | Up to five companies side by side: scores, value, growth the price needs, returns, debt, promoter trend, plus a radar of the six sections. |
| **Red flags** | Companies under a veto or with a serious finding, and the last 60 days of filings worth reading (auditor resignations, results delays, rating moves, defaults, insolvency, share issues, buybacks). |
| **Watchlist** | The ★ list shared with the Intraday and Momentum pages: decision, price against entry price, change in score, next results date. |
| **Methodology** | Every rule, weight, threshold and assumption, the sources with their refresh times, what the page cannot see, and the research brief itself. |

Notes
- Weights follow the brief: business 20, financial 20, governance 15, growth 15, valuation 20, peers 10. Each section is a
  weighted average of components scored 0–10; every report lists them with the reading, score and weight.
- Every figure is tagged **R** (reported by the source), **C** (calculated on the page) or **A** (an assumption of the
  model). Missing figures stay missing: nothing is estimated to fill a gap.
- A serious governance, accounting or solvency finding (insolvency list, default, rating D, negative net worth; or two of:
  results delay, auditor resignation with another warning, forensic audit, restructuring, sub-investment-grade downgrade,
  enhanced surveillance, uncovered interest) vetoes the investment whatever the score.
- Valuation, the total, the type and the decision are worked out in the browser from the latest price, so they follow
  the live price in market hours and your own assumptions (kept in the browser, marked "yours").
- **Brief for Claude**: each report ends with your research prompt plus the company's data pack and the questions the
  page could not answer (segments, auditor's report, related parties, pledges, management commentary). Copy it into
  Claude and attach the annual reports for the written analysis.
- Banks, lenders and insurers are scored on ROE, ROA and leverage and valued on residual income; asset quality is not in
  the feed and is listed as an open check.
- The workflow writes `site/research-data.js` (~0.7 MB) and `site/rd-hist/` (one report file per stock, loaded on
  demand) in about a minute, and keeps NSE's filings lists in `data/research/` (shareholding patterns ~5 years,
  announcements ~13 months, credit ratings ~14 months, result filings, surveillance lists). The lists are downloaded a
  few weeks per run, so a new repository fills in over several runs; the page shows what is stored so far.
- `python tests/check_research.py` repeats the valuation engine in Python and recomputes every section score.

## 2h. Episodic Pivot page

The eighth page, **`https://<your-github-username>.github.io/<repo>/ep.html`** (linked from every header as **EP ↗**), finds
stocks in the *episodic pivot* setup: a gap up on heavy volume because something changed, most often quarterly results. The
setup is Pradeep Bonde's (Stockbee) and Kristjan Kullamägi's (Qullamaggie); the rules for NSE follow TradeTM's EP playbook and
masterclass (a 3% gap as the cut-off, results timing from NSE's board-meeting calendar, circuit limits, a market-cap floor,
and follow-through entries because most Indian EPs cannot be bought on the gap day).

| Tab | What it shows |
|---|---|
| **EP board** | *Results watch*: companies that declared results since the last close (tomorrow's gap candidates) and board meetings still to come, each with where the stock stands. Then the EP days of any recent session, or of today from the live feed: gap, day's move, where it closed in its range, volume multiple, what happened (results with sales / EPS growth, order wins, deals, approvals, industry-wide moves), the stock's context before the day, price band and an **EP score** out of 100. |
| **Follow-through radar** | Every EP day of the last 30 sessions and where it stands now: second-day entry, pullback to the 10- or 21-day EMA, tight flag, failure reset, extended, or failed (closed below the EP-day low), with a buy-above level, stop and risk %. Live prices mark the ones trading above the buy level or below the stop. |
| **EP database & what worked** | Every EP day in the store (four to five years) with what followed: next open, 5 / 20 / 60-session returns, best and worst point, first close below the EP-day low, and three ways of holding it (10-day EMA trail, TradeTM's 21-day EMA trail, 20 sessions). Filter by catalyst, score, gap, volume, close position, context, market cap, market state or growth, then split the result by any of them. Returns are also shown against the average liquid stock over the same days. CSV export. |
| **Watchlist** | The ★ list shared with the Intraday, Momentum and Research pages: context, next results date, latest EP day and radar state. |
| **Methodology** | Every rule, the score's weights and why, what cannot be tested on daily bars, sources (with the three reference videos) and how far back each data list reaches. |

Click a stock for its chart with every EP day marked by its score, the latest EP day's high and low, the radar's buy level and
stop, a checklist of the EP day, a position-size calculator, last / next results and recent filings, eight quarters of sales,
EBITDA, profit and EPS with year-on-year growth, and the stock's own EP history with outcomes.

Notes
- **EP day** = a gap of 3% or more at the open on at least 1.5× the 50-session average volume (stocks locked at the upper circuit
  are kept and marked), or a no-gap move: a close 5% or more up on 5× volume in the top 40% of the day's range. Universe: main-board
  stocks with a previous close of ₹20 or more, ₹1 cr traded a day and a market cap of ₹300 cr or more; the page starts at ₹1,000 cr.
- Two of TradeTM's screens are shown but not scored: the **growth screen** (sales and EPS both up 30% or more, year on year
  and quarter on quarter) on the checklist of a results EP, and the **12% limit** (skip a gap-day entry that would be more than
  12% above the previous close, because the circuit caps the rest of the day). The database can be split by either.
- **EP score** = catalyst 30 + price action 25 + volume 10 + context 25 + tradability 10. The weights follow what the store shows:
  a gap alone has had no edge on NSE; results behind the gap, a strong close, a stock near its highs rather than in a downtrend,
  no run-up before and a mid-sized company are what separated the good ones. The *what worked* tab lets you check that yourself.
- Results dates come from NSE's event calendar (board meetings, back to the start of the price store, plus the weeks ahead) and,
  from April 2025, the minute each result was broadcast (NSE integrated filings). Price bands come from NSE's daily price-band
  list. These are kept in `data/ep/` and filled a few windows per run, so on a new installation older EP days read "not checked"
  for the first few runs. Order wins, deals and approvals come from the Research Desk's announcement store; quarterly figures
  and analyst counts from TradingView (one request per run). If a source does not answer, the page says which one is missing.
- The workflow writes `site/ep-data.js` (~0.9 MB) and `site/ep-hist.js` (the database, ~3 MB, loaded when needed) in about a
  minute. Charts reuse the Momentum page's files (`site/mo-hist`).
- In market hours the board is rebuilt every minute from TradingView's feed (≈15 min delayed): it is for preparing and ranking,
  not for timing the first minutes of a gap. `python tests/check_ep.py` repeats the scores and the outcome figures independently.

---

## 2i. What changes on 1 January

Several things are tied to the calendar year. This is what to expect on the first session of January, and what the
pages do about it.

| Page | What changes with the new year | What stays the same |
|---|---|---|
| Screener | Yearly Camarilla levels switch for every stock (new levels from the year just ended), so "Above R4" empties and nearly every stock sits between S1 and R1. *Levels for → Last* and the "last year's R4" quick screens show the old levels. | Formulas; weekly / monthly / daily levels |
| Intraday Pulse | Yearly R4 / R3 switch the same way (the page does it itself on the morning of the first session); last year's R4 stays available. | Daily levels, sectors, events |
| Swing Lab | The radar built after the last December session already quotes the new year's R4 for its "R4 / 52-week breakout" and "Pocket pivot R4" triggers. The oldest stored year is dropped, so the test window is one year shorter (never below four years of signals). | Rules, exits, costs |
| Momentum, Research Desk, Episodic Pivot | They read the same store: the oldest year drops (the Momentum backtest and the EP database start a year later; the P/E history keeps its five years). | Ranking, scores |
| Sector Rotation | Nothing: it always reads the last 760 sessions and shows the last 500. | Everything |
| Smart Money | Delivery and F&O files of the year before last are deleted, so the sheet, signals and statistics reach back one year instead of two; delivery-based setups of the window's first three weeks go with them. | RS Rating, 52-week high, Institutional Score and the price-and-volume setups of the sessions that remain |

---

## 3. Where the numbers come from

| Data | Source |
|---|---|
| Daily OHLC, volume, previous close, ISIN | NSE UDiFF CM bhavcopy, `nsearchives.nseindia.com/content/cm/…` |
| Shares outstanding (→ market cap, split/bonus detection) | NSE PR bundle, MCAP file |
| Delivery % | NSE `sec_bhavdata_full` |
| Stock list, face value, listing date | NSE `EQUITY_L.csv` |
| Symbol renames | NSE `symbolchange.csv` |
| Index membership, F&O list | NSE index constituent CSVs, `fo_mktlots.csv` |
| Fundamentals (P/E inputs, ROCE, ROE, growth, D/E, Piotroski, shareholders …) | TradingView screener feed: one request covers all NSE stocks (unofficial endpoint) |
| Intraday prices (market hours only) | TradingView screener feed, ≈15-min delayed |
| Delivery qty / %, VWAP, trades (smart-money page) | NSE `sec_bhavdata_full` |
| Futures & options OI | NSE F&O UDiFF bhavcopy, `/content/fo/BhavCopy_NSE_FO_…` |
| Participant-wise OI | NSE `/content/nsccl/fao_participant_oi_DDMMYYYY.csv` |
| Bulk / block deals | NSE `/content/equities/bulk.csv`, `block.csv` (+ report API back-fill) |
| FII / DII cash | NSE provisional figures (www.nseindia.com API, best effort) |
| 5–8 year financials, quarterly results, cash flow, analyst estimates (research page) | TradingView screener feed, history fields |
| Promoter holding, announcements, credit ratings, result filing dates, GSM / ASM lists (research page) | NSE corporate-filings lists (www.nseindia.com API, best effort; stored in `data/research/`) |
| Board-meeting calendar (results dates, past and upcoming), results broadcast times, price bands (EP page) | NSE event calendar and integrated-filing lists (www.nseindia.com API, best effort), NSE daily price-band list; stored in `data/ep/` |

**Camarilla formulas** (previous period H, L, C):
`R1/S1 = C ± 1.1(H−L)/12 · R2/S2 = C ± 1.1(H−L)/6 · R3/S3 = C ± 1.1(H−L)/4 · R4/S4 = C ± 1.1(H−L)/2 ·
R5 = (H/L)·C · S5 = C − (R5 − C) · P = (H+L+C)/3`

**Checked against your chart (TIPSMUSIC, yearly 2026 levels).** NSE's 2025 bhavcopies give H = 760.50,
L = 483.00 and C = 552.25. From those, R3 = **628.56**, R4 = **704.88** and S4 = **399.63**. TradingView shows
628.55 / 704.90 / 399.65 because it rounds to the ₹0.05 tick. The monthly R3 for Nov 2026 (835.056) matches
TradingView's own value exactly.

**Splits & bonuses:** NSE's daily file does *not* adjust the previous close for splits or bonuses. The
build detects them from the jump in NSE's share count and back-adjusts history the way TradingView
does. Example: Bajaj Finance's 1:2 split + 4:1 bonus on 16-Jun-2025 becomes a ×0.1 adjustment. The stock
detail panel lists every adjustment applied.

**Screener.in metrics:** almost all have a direct equivalent (see the detail panel). Two don't, because
no free source publishes them: **pledged %** and **ROE 5-yr variance**. **EPS growth over 3 and 5 years** is the
compound growth of annual diluted EPS (TradingView's annual history) from 3 / 5 fiscal years ago to the latest
reported year; it is blank when either year was a loss. Values come from TradingView's definitions, so they can
differ slightly from Screener.in's. For example, TIPSMUSIC ROCE shows 111.8 % here and 118 % on Screener.in, and its
3- and 5-year EPS growth 42.1 % and 39.0 % here against 40.3 % and 37.7 % there.

---

## 4. Optional: run it on your own PC

Install Python 3.10+ from python.org (tick *Add python.exe to PATH*), then double-click
**`run_local.bat`**. It downloads only the days you don't have yet and then opens the screener in your
browser. This is handy as a backup if GitHub is ever unavailable.

Commands for other systems:
```bash
pip install -r requirements.txt
python scripts/build_data.py          # download new NSE days + build site/data.js
python scripts/build_rotation.py      # NSE index files + build the rotation page data
python scripts/build_smartmoney.py    # delivery, F&O, deals + build the smart-money page data
python scripts/build_swinglab.py      # swing backtest, radar, charts, research notes
python scripts/build_intraday.py      # small helper for the intraday page (live prices load in the browser)
python scripts/build_momentum.py      # momentum ranking inputs, month-end history, chart files
python scripts/build_research.py      # research reports: fundamentals, NSE filings lists, scores, scenarios
python scripts/build_ep.py            # episodic pivots: EP days, catalysts, score, radar, database
# then open site/index.html, rotation.html, smartmoney.html, swinglab.html, intraday.html, momentum.html, research.html or ep.html in a browser
```
Useful flags: `--no-download` (rebuild offline), `--no-fundamentals`, `--no-live`, `--start 2025-01-01`.

---

## 5. Troubleshooting

| Symptom | Fix |
|---|---|
| Page says *Data not available yet* | The first workflow run hasn't finished. Check the **Actions** tab. |
| Workflow fails at *Save new NSE data* with 403 | Step 4 above: set workflow permissions to *Read and write*. |
| Workflow fails at *deploy* | Step 3 above: set Pages source to *GitHub Actions*, then re-run. |
| Banner: *Fundamentals unavailable* | The TradingView feed didn't answer that run. Prices and levels still work, and the next run usually fixes it. |
| Data stuck on an old date | NSE may not have published yet (holiday or late). Runs retry at 20:00 and 22:00. You can also click *Run workflow*. |
| NSE blocks GitHub's servers (download errors in the log) | Use `run_local.bat` on your PC, which uses your own Indian internet connection. |
| Smart-money page says *smartmoney-data.js was not found* | The workflow hasn't run since you added the page, or its *Build the Smart Money* step failed (open the run log). |
| Intraday page says *intraday-data.js was not found* | The workflow hasn't run since you added the page, or its *Build the Intraday Pulse* step failed (open the run log). |
| Intraday page shows *Live prices unavailable* | TradingView's feed didn't answer (ad blockers or office networks can block `scanner.tradingview.com`). The page retries every minute; the levels and last session still show. |
| Swing Lab says *swinglab-data.js was not found* | The workflow hasn't run since you added the page, or its *Build the Swing Lab* step failed (open the run log). The other pages are unaffected. |
| Momentum page says *momentum-data.js was not found* | The workflow hasn't run since you added the page, or its *Build the Momentum page* step failed (open the run log). The other pages are unaffected. |
| EP page says *ep-data.js was not found* | The workflow hasn't run since you added the page, or its *Build the Episodic Pivot* step failed (open the run log). The other pages are unaffected. |
| EP page shows *not loaded yet: results calendar* | NSE's filings site did not answer GitHub on that run. Prices, gaps and the radar still work; the next runs try again and fill the history a few windows at a time. |
| Rotation page says *rotation-data.js was not found* | The workflow hasn't run since you added the page, or its *Build the Sector Rotation* step failed (open the run log). The screener is unaffected. |
| Scheduled runs stopped | GitHub pauses schedules after 60 days without commits. The daily data commits normally prevent this. If it happens, click *Enable workflow* in Actions. |

---

## 6. Project layout

```
.github/workflows/update.yml   schedule + build + publish
scripts/nse_data.py            NSE downloads and the daily file store (data/eod/YYYY/YYYYMMDD.csv.gz)
scripts/fundamentals.py        TradingView fundamentals (one request)
scripts/build_data.py          adjustments, periods, indicators → site/data.js
scripts/nse_indices.py         NSE daily index file store (data/indices/) + index constituents
scripts/build_rotation.py      RS Rating, Mansfield, RRG, stages, breadth → site/rotation-data.js,
                               site/rotation-series.js, site/breadth-data.js
site/index.html                the screener (single file, no external libraries)
site/rotation.html             Sector Rotation & Relative Strength page
scripts/nse_smartmoney.py      NSE delivery / F&O / participant OI / deals / FII-DII downloads (data/sm/)
scripts/build_smartmoney.py    SMF score, Institutional Score, setups, post-move stats → site/smartmoney-data.js,
                               site/sm-hist/ (per-stock history, loaded on demand)
site/smartmoney.html           Smart Money & Institutional page
scripts/build_swinglab.py      swing backtest (25 rules x 11 exits), model portfolios, radar, research notes →
                               site/swinglab-data.js, site/sl-hist/ (per-stock bars, trades, notes; on demand)
scripts/sl_industries.py       plain-language explainers for TradingView's 121 NSE industries (research note)
site/swinglab.html             Swing Lab page (charts with smart-money layers, research notes, live radar)
scripts/build_intraday.py      helper for the intraday page (stock lists, last 10 sessions, levels) → site/intraday-data.js
site/intraday.html             Intraday Pulse page (since-the-open board, sectors vs Nifty, levels, event tape)
scripts/build_momentum.py      momentum inputs, month-end snapshots, benchmarks → site/momentum-data.js,
                               site/momentum-hist.js, site/mo-hist/ (per-stock chart bars, on demand)
site/momentum.html             Momentum page (ranking with your weights, near breakout, sectors, backtest, alerts)
scripts/nse_research.py        NSE filings lists: shareholding, announcements, credit ratings, result filings,
                               surveillance (data/research/)
scripts/build_research.py      nine-section research report per stock: scores, scenarios, veto, risks →
                               site/research-data.js, site/rd-hist/ (per-stock report, on demand)
site/research.html             Research Desk page (coverage, company report, compare, red flags, Claude brief)
tests/check_research.py        independent re-run of the valuation engine, section scores and filings parsers
scripts/nse_ep.py              NSE board-meeting calendar, results broadcast times and price bands (data/ep/)
scripts/build_ep.py            episodic pivots: EP days, catalysts, EP score, follow-through radar, outcomes →
                               site/ep-data.js, site/ep-hist.js (the EP database, on demand)
site/ep.html                   Episodic Pivot page (results watch, EP board, radar, database & what worked)
tests/check_ep.py              independent re-run of the EP days, scores and outcome figures; store parsers
tests/sm_fixture_server.py     local stand-in for NSE/TradingView to test the smart-money build offline
site/vendor/echarts.min.js     Apache ECharts 5.6 (charting library used by rotation.html)
data/                          stored NSE history (kept from 1 Jan five years back, 5 to 6 years; older files pruned)
tests/                         synthetic fixtures + checks (python tests/make_fixtures.py, etc.)
run_local.bat                  optional Windows launcher
workflow-update.yml            copy of the workflow, for pasting into GitHub if needed
```

*For research only. Not investment advice. Check levels on your own chart before trading.*
