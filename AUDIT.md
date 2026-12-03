# MSP Flight Deals: audit (2026-12-01)

Scope: the server script (`server/flightdeals.py`, running live at `/srv/apps/flightdeals/`), its config, the
SQLite store, the generated feed and page, and the Android app (WebView UI `assets/app.html`, widget,
background refresh, notifications).

How I tested:
- I read every file.
- I opened the real `app.html` in headless Chromium with a mock Android bridge and the live `deals.json`,
  at phone (390 px) and desktop (1280 px) widths.
- I ran SQL against the live database (read-only).
- I used no SerpApi searches: the free plan has about 130 left until 2027-01-01.
- No Android emulator was possible, because SVM is disabled in the BIOS.

Ratings: **Impact** H/M/L (does it cost you cheaper flights, money, or trust?) · **Effort** S/M/L.

## What works well

- The free-plan pacing works. Each run spends `searches left ÷ days to renewal` and refreshes the stalest calendars
  first. It degrades gracefully: when no searches are affordable, it just rewrites the page.
- Calendar searches are efficient: one search returns about 180 dated prices.
- Live verification before an alert works well. The fare is re-priced, Google must rate it "low", the domestic
  2.5 h layover cap is applied, and the same deal is not re-sent unless it gets 5% cheaper.
- The NYC "any 7–12 days from two one-ways" trick is clever, and correct for this route (two one-ways cost the
  same as a round trip, ratio 1.00).
- The app is small: framework-only Java, no third-party libraries, about 30 KB of UI. Links open in the browser,
  feed text is HTML-escaped, there are no secrets in the APK, and backup is off.
- The widget, notifications and pull-to-refresh all work in the code paths I could test.

## Findings

### Deal detection (core value)

| # | Finding | Impact | Effort |
|---|---------|--------|--------|
| D1 | **"Average" mixes seasons.** A focus route's baseline is the *mean of every date in the 6-month calendar*. Cheap-season dates always look like deals, and peak-season deals never do. Example: NYC Dec holiday one-ways reach $1,670, so the one-way "average" is $164. An ordinary January $93 fare shows as 🔥 "43% below avg", and Dec/Jan fares trigger alerts while a genuine summer drop would not. | **H** | M |
| D2 | **Mean, not median.** A handful of holiday fares drags the mean up. Mean prices: ow_out $460, ow_back $508, rt7 $774, with min $93 and max $1,979. A robust statistic (median, percentile) is needed. | H | S |
| D3 | **No sense of time.** History is kept in `obs`, but nothing uses it to say "this date was $140 last week, now $93" or "prices are rising". There is no trend, no "buy now vs wait", and no price-history chart. | H | M |
| D4 | **No single quality score.** Lists rank only by "% below average". Nonstop vs 2 stops, a 1-day vs a 7-day trip, and Google's own price level are all ignored. In Abroad, a $446 Mazatlán trip outranks a $137 nonstop one way. | M | M |
| D5 | **No mistake-fare flag.** A 60–70% drop gets the same 🔥 as a 33% one. | M | S |
| D6 | Google's `price_insights` (typical range plus about 60 days of price history for the exact trip) is fetched on every live check and then **thrown away**, apart from the alert text. That is the best "is this really cheap?" data available. | M | S |
| D7 | Free value left unused: the NYC one-way calendars already contain every **weekend trip** (Fri→Sun, Thu→Mon) and every **month's cheapest trip**, at zero extra searches. Neither is shown. | **H** | S |
| D8 | Explore ("anywhere") lists a destination twice (round trip and one way). Denver, Austin and Charleston appear twice in the top 20, which crowds out other places. | M | S |

### Correctness and trust

| # | Finding | Impact | Effort |
|---|---------|--------|--------|
| C1 | **Suppressed alerts are published as real alerts.** With `--no-alerts`, `send_alert` still writes the alert to the table. The feed then shows it, and app users **get a phone notification**. The "Open jaw Amsterdam → Stockholm $672" alert from a test run is currently alert #1 in everyone's app. | **H** | S |
| C2 | **Expired alerts stay forever** (up to 15). When the travel date has passed, or the fare is surely gone, the alert still looks current. | M | S |
| C3 | The alert history mixes rules. Charleston $99 was alerted while Google said "typical", before the "low only" rule existed. There is no record of which rule produced an alert. | L | S |
| C4 | `write_feed` hard-codes `/m/05qtj → Paris` and `/m/02_286 → New York` for booking links. Adding a focus city breaks its links. | L | S |
| C5 | `serp()` makes one attempt, so a single network blip loses a paid run's calendar (SerpApi doesn't bill failed searches, so a retry is free). Only Explore retries. | M | S |
| C6 | Feed links for focus rows are Google "q=" text searches. They work, but a calendar-specific date can't be opened from the app at all. | M | S |

### UI and UX (app and web)

| # | Finding | Impact | Effort |
|---|---------|--------|--------|
| U1 | **No calendar view.** The data has about 180 prices per route, but the app shows one date. Flexible travelers can't see which weeks are cheap. | **H** | M |
| U2 | **The web page is a plain table.** Friends on iPhone or desktop get a 2010-style table page, while the app has a much nicer UI. The two UIs are maintained separately. | **H** | M |
| U3 | Desktop width: cards stretch to 1280 px, nav buttons are 250 px wide, and there is no max width. | M | S |
| U4 | No search, sort or month filter in Anywhere (20 items) or Abroad, and filter state is lost. | M | S |
| U5 | No stale-data warning. If the server stops running, the app keeps showing week-old prices with only a small "Updated 8 days ago". | M | S |
| U6 | No sharing. Sharing a deal with a friend (the reason the repo is public) needs a screenshot. | M | S |
| U7 | Setup is hard for friends: they must type a long feed URL by hand. | M | S |
| U8 | Accessibility: tappable `div`s (not buttons/links) are invisible to TalkBack and keyboards; there are no focus styles; the nav has no `aria-current`; nothing honors reduced motion. Contrast: muted text #a9b1d6 on #18214d is ≈7.7:1 (OK), and white on the teal "good" badge is fine. | M | S |
| U9 | No loading skeleton. A first launch shows "No deals loaded yet" with a settings button even while a fetch is in progress. | L | S |
| U10 | There is no light theme (some people use the phone in light mode outdoors). | L | S |
| U11 | Alerts are a wall of preformatted text, and price/date are not scannable. | L | S |

### Engineering

| # | Finding | Impact | Effort |
|---|---------|--------|--------|
| E1 | **No tests at all.** The deal maths, pacing and feed format are untested. | H | M |
| E2 | The server script can't be tested safely. It opens the production DB and reads the production config at import time, and has no fake-SerpApi mode. | H | S |
| E3 | The app re-downloads the whole feed every hour, although the feed changes once a day. There is no `If-None-Match`/ETag (nginx already sends ETags). | L | S |
| E4 | The UI's JS logic is inline in the HTML, so it can't be unit-tested. | L | S |
| E5 | The app's emoji table is duplicated in Java and JS (documented, acceptable). | L | – |
| E6 | `flightdeals.py` is 1,050 lines with disabled features (open jaw, positioning) interleaved. That's OK, but the deal maths should be a pure, separate module. | M | M |

### Not problems (checked)

- There are no secrets in the repo or the APK (the key is read from `~/.config/flightdeals/serpapi_key`, and
  `config.example.json` is scrubbed).
- Feed text is escaped before it is put into the HTML, and only `http(s)` links can be opened.
- The rate limits in nginx (10 req/min per IP) and SerpApi pacing are sensible.

## Phase 2: Brainstorm (36 ideas)

Constraint that shapes everything: **searches are the scarce resource** (250/month, about 8 a day). The best
ideas squeeze more value out of data already paid for.

**Deal finding**
1. Seasonal baseline: compare each date with the median of nearby departure dates (±3 weeks) of the same route and trip type. ✅
2. Robust stats: median plus percentile rank instead of mean. ✅
3. Mistake-fare flag: ≥ 55% under the seasonal median, or a price far outside the route's spread. ✅
4. Deal score 0–100 combining discount, percentile, stops, trip type and Google's price level. ✅
5. Per-date price history ("was $140, now $93") from earlier runs. ✅
6. Cheapest-price trend per route (sparkline). ✅
7. "Book now / Wait / Watch" hint from days-to-departure, trend, percentile and Google level. ✅
8. Cheapest weekend trips (Thu/Fri → Sun/Mon) from one-way calendars, at 0 searches. ✅
9. Cheapest trip per month. ✅
10. Keep Google `price_insights` (typical range, history) from live checks and surface them. ✅
11. Optional "insight check": spend leftover daily allowance on Google's verdict for the best Paris/NYC trip (off by default). ✅
12. One row per destination in Anywhere (best of round trip / one way). ✅
13. Weekend trips for every Explore destination (needs more Explore searches) → roadmap.
14. Nearby airports (RST, DLH, EAU, FSD, plus driving to ORD) with drive-cost estimate → roadmap (needs searches).
15. Hidden-city / skiplagging → **rejected** (breaks airline contracts of carriage).
16. Split-ticket / self-transfer: the code exists (positioning, open jaw), off to save searches; risk warnings are already in place.
17. Bag-fee-aware true cost (basic-economy detection from live checks plus a per-airline fee table) → architecture in roadmap.
18. Layover length surfaced in alerts (longest layover). ✅
19. Retry transient SerpApi failures (failed searches aren't billed). ✅
20. Alert dedupe across trip lengths (same dates ±1 day) → roadmap.

**Correctness**
21. Don't publish suppressed alerts; mark old ones. ✅
22. Expire alerts whose travel date has passed. ✅
23. Generic booking links for any focus city. ✅

**GUI and usability**
24. One UI for app and web: the web page becomes the app UI, loading `deals.json` (old table kept at `table.html`). ✅
25. Price-calendar heatmap per focus city, with month paging; tap a day to open that date in Google Flights. ✅
26. "Best right now" spotlight at the top of the Deals tab. ✅
27. Trend sparkline on each city card. ✅
28. Search box, sort (score/price/date), month filter, all remembered. ✅
29. Share a deal (Android share sheet / Web Share / copy). ✅
30. One-tap setup link for friends (`mspdeals://feed?url=…`, plus a web button). ✅
31. Stale-data banner, loading skeleton, clear error states. ✅
32. Accessibility: real buttons, focus rings, aria labels/current, reduced motion, contrast-checked tokens. ✅
33. Light theme (follows the system). ✅
34. Desktop layout (max width, two columns). ✅
35. Keyboard shortcuts on web (1–5 tabs, `/` search, `r` refresh). ✅
36. Conditional feed download (ETag) in the app, saving battery and data. ✅

**Engineering**: testable server (env-configurable paths, fake SerpApi), a pure `dealscore.py` module with unit
tests, JS logic split into `app.js` with `node --test` tests, and a feed schema `version: 2` that stays
backward compatible with app 1.1.
