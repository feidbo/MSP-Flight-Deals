# MSP Flight Deals: improvements (branch `overhaul-2026-12`)

Everything is committed on branch `overhaul-2026-12` in 13 separate commits, so any change can be reverted on its
own (`git log --oneline main..overhaul-2026-12`). See [AUDIT.md](AUDIT.md) for the findings and the list of 36 ideas.

**Nothing on the live server was changed.** The daily timer and the public feed page still run the old code
until you deploy (see Setup). Nothing was pushed to GitHub and no release was published.

![before](docs/screenshots/before-mobile.png) ![after](docs/screenshots/after-mobile-today.png)
![calendar](docs/screenshots/after-mobile-calendar.png) ![desktop](docs/screenshots/after-desktop-today.png)

## What changed

### Deal finding (server)

| Area | Before | After |
|---|---|---|
| **What "usual price" means** | Mean of *every date in the 6-month calendar*. Christmas fares ($1,670) inflated it, so every January fare looked like a deal and summer drops never did. | Each date is compared with the **median of departures within ±3 weeks** (same route and trip type, last 30 days of prices): January vs January. Explore destinations use the median of earlier scans. Pure, tested module `server/dealscore.py`. |
| **Which date is the candidate** | The cheapest date. | The date with the biggest discount against its season. That is the real outlier, not just the cheapest week of the year. |
| **Ranking** | % below average only. | A **0–100 deal score**: discount (70 pts), how cheap among the route's dates (15), stops (10), Google's verdict (±), one-way penalty. |
| **Mistake fares** | Not detected. | ⚡ flag at 55%+ below usual (and below 70% of Google's low end when known). |
| **Time** | No history used. | Price trend per route (sparkline, %/week), "▼ $12 since Nov 30" for the same trip, and a **Book / Watch / Wait** rule-of-thumb hint (booking-window, trend, discount, Google level). |
| **Free extras from data already paid for** | none | **Cheapest long weekends** in NYC (Thu/Fri/Sat → Sun/Mon, from the one-way calendars), **cheapest trip per month**, and the **whole calendar** in the feed for the heatmap. 0 extra searches. |
| **Google's verdict** | Fetched on each live check, then thrown away. | Stored (`insights` table: price level, typical range, ~60-day history) and shown on the card. Optional `insight_checks` can spend spare daily searches on it (off by default). |
| **Alerts** | — | Show the longest layover ("longest layover 1 h 20 min (limit 2.5 h)"); wording "below usual". |
| **Anywhere / Abroad** | Same city twice (round trip and one way) crowded the top 20. | One row per destination with the other trip type shown as "also". |
| **Reliability** | One try per search; a network blip lost a paid calendar. | Two retries on network errors, 5xx and 429 (SerpApi doesn't bill failed searches). |

### Correctness

- **Test alerts were sent to everyone's phone.** Alerts from `--no-alerts` runs were stored like real ones, so the
  feed published them and the app notified. "Open jaw Amsterdam → Stockholm $672" was alert #1 for everyone. There
  is now an additive `alerts.sent` column, plus a one-time migration that finds the old suppressed alerts in
  `run.log`. A suppressed alert also no longer blocks a later real alert for the same trip.
- Alerts carry their trip dates and are marked **expired** after the travel date. The app folds them away and doesn't
  notify for them.
- Booking links work for any focus city (the hard-coded Paris and New York mapping is gone).

### App and web (one UI for both)

- **Today**: a "Best deal right now" spotlight, then city cards showing:
  - the usual price for those dates
  - the book/watch/wait hint
  - Google's verdict
  - the trend sparkline
  - the best-value date
  - the mistake-fare banner

  Below the cards are the weekend deals and the top 3 anywhere.
- **Calendar** (new): month grids for each city, coloured cheap → pricey, with every departure day's price. Tap a day
  for details and a Google Flights link for exactly those dates. A cheapest-by-month list follows.
- **Explore**: Anywhere and Abroad are merged, with search (city, country or code), region, trip type, month and sort.
  Filters are remembered.
- **Detail sheet** for every deal: dates and nights, tickets, usual price, airline and stops, Google's verdict, a note
  on the layover rule, **Open in Google Flights** and **Share**.
- **The web page is now the app.** `index.html` + `app.js` fetch `deals.json`, keep the last copy for offline use, and
  offer the APK and a one-tap setup link. iPhone and desktop friends get the same experience. The old table is at
  `table.html`.
- States: a stale-data banner (no update in 36 h), an offline banner, a loading skeleton, and friendly errors with
  retry.
- Accessibility (WCAG AA):
  - real buttons, focus rings, `aria-current`, labelled controls
  - a dialog that closes with Esc
  - reduced motion
  - every colour pair measured at ≥ 4.9:1
  - a light theme that follows the system
- Desktop layout (top tabs, two columns). Keyboard shortcuts on the web: `1`–`5`, `/`, `r`, `Esc`.

### Android app 1.2

- Share sheet for deals.
- One-tap setup: `mspdeals://feed?url=https://…/deals.json` opens the app, shows the host, and asks before switching.
- Hourly refresh sends `If-None-Match`, so most hours it's a tiny 304 (the feed changes about once a day).
- Widget:
  - same headline rule as the app
  - best destination across USA and abroad
  - ⚡ and stale markers
  - "below usual" wording
- No Tailscale wording in errors (the feed is public).
- `data_extraction_rules`: the settings (which can hold a feed password) are excluded from Android 12+ device
  transfer and cloud backup.
- Same signing key as 1.0/1.1, so it installs over the old version. APK:
  `app/build/outputs/apk/release/app-release.apk` (SHA-256 `ddf7cd5e…5a6f`).

### Engineering

- Server test hooks: `FLIGHTDEALS_HOME`, `FLIGHTDEALS_NOW`, `FLIGHTDEALS_FAKE` (canned SerpApi answers: no network,
  no searches).
- Tests:
  - **15 unit tests** for the deal maths
  - **5 end-to-end tests**: a full paced run on a fresh install with canned answers. They check:
    - the search budget
    - finding and live-checking a mistake fare
    - a suppressed alert staying out of the feed
    - the feed v2 contents
    - that `--page` is free
  - **12 JS tests** for the UI logic, run with `node --test`
  - Run them all with `sh tools/check.sh`.
- Android lint: 0 errors. The remaining warnings are cosmetic: widget placeholder text and nested weights.
- Feed `version: 2` only adds fields; app 1.1 reads it fine (tested in a browser). One meaning changed: `avg` and
  `drop` now mean "usual for these dates" and "below that".
- `tools/deploy.sh`: runs the checks, backs up code, config, page and database, deploys, then rebuilds the page from
  stored prices (no searches).

### How it was verified (Phase 4)

- Headless Chromium at 390 px, 320 px and 1280 px, dark and light, in app mode (mock Android bridge) and web mode.
  The sandbox used a copy of the real database; production was not touched.
- Edge cases, all passing:
  - old app 1.1 with the new feed
  - new UI with the old feed
  - empty install
  - missing feed (404)
  - stale feed
  - offline after a good load
  - no horizontal scroll at 320 px
  - HTML/`javascript:` injection in feed text
  - share and open from the detail sheet
  - keyboard-only use
- The new deal detection was run against the two real runs in the database:
  - NYC $93 on Jan 19 is still flagged (37% under a typical $147 for mid-January), so it's genuine.
  - Paris $1,041 is "typical" (6% under).
- **Not verified on a phone.** There is no emulator because SVM is off in the BIOS. App 1.2 needs a quick check on
  your Pixel: launch, widget, share, and the setup link.

### 1.2.1: search links and no long layovers

- **Every link opens a Google Flights search results page** for the exact trip: Today, Calendar days, months,
  weekends, Explore, the table page and alerts. Explore links used to open Google's destination (Explore) page.
  Links use Google's own `tfs` encoding, byte-identical to the URLs Google returns (unit-tested against real ones).
- **Domestic focus calendars (NYC) are searched with Google's "Nonstop only" filter** (`stops=1`, config
  `domestic_nonstop_calendars`). Prices saved before this rule are ignored, never shown and never used as a baseline,
  until the calendar has been searched nonstop again. The links for these trips add the same filter.
  Example: the $93 New York one-way shown on Jan 19 was a connecting fare. The cheapest nonstop that day was $289.
- **Explore hides US destinations whose fare has a stop**, because Explore doesn't report layover length. Today
  this removed Miami $58, Houston $63, Tampa, Austin, New Orleans, San Antonio, Charlotte, San Francisco and
  Des Moines (all one-stop).
- Alerts: live check with layovers ≤ 2.5 h for domestic trips (unchanged). The link is nonstop-filtered when the
  confirmed flight is nonstop.
- Old domestic alerts with a connection whose layover was never checked (six Frontier one-stops from Nov 30,
  sent before the layover rule) are left out of the Alerts tab and the table. They stay in the database.
- App 1.2.1 (versionCode 4) bundles the new link code for calendar taps, and shows "Nonstop only" in the details.

### 1.2.2: round trips and open jaw only

- One-way trips are no longer shown or alerted (config `one_way_trips`, default false): not on Today, Calendar,
  Explore, the table page or in alerts (old one-way alerts are hidden, still in the database).
- Explore and the international scan search round trips only (`explore.one_way` false, `one_way_regions` empty),
  so each Explore refresh costs 1 search instead of 2.
- New York's one-way calendars are still searched (nonstop), but only as the two halves of its 7–12-day round trips
  and long weekends.
- Explore's "Any trip / Round trip / One way" buttons hide themselves when there are no one-way trips.

### 1.2.3: no one-way tickets for anything

- New York is searched as single round-trip tickets: 3-day and 7-day calendars (`rt_days [3, 7]`, nonstop), the
  same 2 searches as the two one-way calendars before. Nothing is built from two one-way tickets any more (rtx off).
- Long weekends come from the 3-day round-trip calendar (Thu–Sun and Fri–Mon tickets), not from two one-ways.
- Open jaw as two one-way tickets (oj2) is off; only one-ticket open jaw counts. Old alerts that relied on one-way
  tickets (one-way trips, two-ticket open jaw, positioning) are hidden.
- App 1.2.3: weekend cards say "Round trip, 3 days" instead of "7–12 days".

### 1.2.4: daily open-jaw check (one ticket)

- Cities (config `open_jaw_scan.airports`): the 8 with nonstops from MSP (AMS, CDG, LHR, DUB, KEF, FCO, CPH, FRA)
  plus the two busiest for US flights that aren't among them (MUC, MAD). Google accepts at most 10 airports per
  leg (tested: 10 works, 12 doesn't).
- One search a day (`every_days: 1`, taken first from the paced share): fly into the city checked longest ago,
  home from any of the other 9, as one multi-city ticket. The "into" city is never on the return list, so every
  result is a real open jaw. 9-day trips leaving on a Friday, a different week each check, 3 to 26 weeks out.
- "Usual" = median of all open-jaw checks in the last 60 days (needs 8+). A result 33%+ below that costs 1 more
  search to name the return city, then alerts.
- Shown on Today ("🔀 Open jaw"), in the table page and in the feed (`open_jaw`). App 1.2.4 shows them.

### 1.2.5 (2026-12-03): open jaw prices 5 cities per search, each against its own usual price

- The 10 cities are split into two groups of 5. Each check flies into one group and comes home from the other;
  the next check swaps them. Google gives the cheapest one-ticket total for every city you can fly into, so one
  search prices up to 5 cities (before: 1). Every city gets a price about every 2 days for the same 1 search a day.
- The groups are reshuffled every 6 checks (fixed seed), so within 60 checks every into/home-from pair of the 10
  has come up (tested). The groups never overlap, so every result is still a real open jaw.
- "Usual" is now per city: the median of that city's prices in the last 60 days (needs 5+). Before, it mixed all
  10 cities, so a normal Reykjavík fare could look like a deal next to Rome.
- Several deals in one check: only the biggest gets the extra search for the return city and an alert.
- Trips touching Dec 20 - Jan 3 (`open_jaw_scan.skip_periods`) are not checked and don't count towards a city's
  usual price. App 1.2.5: Today says "5 cities checked each day".

## Setup / what you need to do

No new API keys or environment variables. Nothing new is exposed: the same static files are served from the same
`www/` folder, now including `app.js` and `table.html`.

**1. Deploy the server and web page** (PuTTY, as feidbo):

```
cd /srv/apps/flightdeals-app
git checkout overhaul-2026-12
sh tools/deploy.sh
```

It prints the backup folder, for example `/srv/apps/flightdeals/backup-20261202-090000`. Then open
https://<your-server>/<feed-path>/ on your phone; the old table is at https://<your-server>/<feed-path>/table.html.
The deploy also copies the 1.2 APK to `www/app/`, so the web page's **More → Download the app** offers it.

**Undo** (replace the folder name with the one deploy printed):

```
B=/srv/apps/flightdeals/backup-20261202-090000
cp $B/flightdeals.py $B/config.json /srv/apps/flightdeals/
cp $B/index.html /srv/apps/flightdeals/www/index.html
cp $B/flightdeals.db /srv/apps/flightdeals/data/flightdeals.db
rm /srv/apps/flightdeals/dealscore.py /srv/apps/flightdeals/www/app.js
```

The database restore is needed because the old script can't write to the new `alerts` column. It loses only the
prices gathered after the deploy.

**2. Install app 1.2 on your phone.** After deploying, open https://<your-server>/<feed-path>/ → **More** →
**Download the app (APK)**. Install it over 1.1, then add or refresh the widget. To publish it for friends, I can
make a GitHub release v1.2 when you say so.

**3. Optional config** (`/srv/apps/flightdeals/config.json`, all have safe defaults):

- `"insight_checks": 1`: after the plan renews on Jan 1 (250/month ≈ 8/day), this spends at most one *spare* search a
  day on Google's verdict for Paris/NYC. That improves the Book/Wait hint and the mistake-fare check.
- `"season_window_days": 21`, `"season_min_points": 8`, `"top_weekends": 8`.
- `focus_plan.<city>.weekends`: on by default for cities with `combine_one_ways` (NYC).

**4. Merge** once you're happy: `git checkout main && git merge overhaul-2026-12 && git push`.

Note: nginx's limit of 10 requests a minute per IP (burst 10) is fine. A page load is 3 requests, and the app's
hourly check is 1.

## Judgment calls to review

1. **Seasonal median instead of mean.** This changes which fares count as deals. Expect fewer alerts for "just
   cheap season" dates and new ones for real dips in pricier months. The 33% threshold is unchanged.
2. **Feed v1 fields changed meaning** (`avg` = usual for those dates). Old 1.1 apps still work and show the new
   numbers.
3. **`insight_checks` is off by default**, because you asked to save searches.
4. **Anywhere's top 20 is now 20 *different* places**, ranked by deal score instead of pure % off.
5. **Anywhere and Abroad merged into one Explore tab** with a region filter, which frees a tab for the Calendar.
6. **Book/Watch/Wait is a published rule of thumb**, labelled as such in the app, not a prediction.
7. **Domestic prices are nonstop-only** (since 1.2.1, see below). The price calendar and Explore can't filter by
   layover length, so "nonstop" is the only way to guarantee no long layovers. A one-stop trip with a short layover
   can still come through an alert, because alerts are live-checked with the 2.5 h layover filter.
8. **The setup link always asks** before switching feeds, so a malicious link can't silently point the app at fake
   deals.
9. **I didn't deploy, push or publish a release.** Those are public-facing, so they're your call (commands above).
10. **Rejected on purpose:** hidden-city/skiplagging (breaks airline contracts of carriage). Positioning and open-jaw
    stay off to save searches (the code is still there).

## Roadmap (not built), ranked by value per search spent

1. **Watch a date (0 searches).** Star a day in the Calendar; the app compares it with each new feed and notifies
   locally when it drops. Every friend gets personal alerts with no server cost. (Small: app-only.)
2. **Turn on `insight_checks` after Jan 1** and draw Google's 60-day price history for the headline trip.
   (Data already stored; UI only.)
3. **Europe in Abroad:** add one Explore search with the Europe region to the anywhere scan (+1 search per scan),
   because the plain scan only returns Canada/Mexico/Caribbean.
4. **Nearby airports** (RST, DLH, EAU, FSD, or driving to ORD) for Paris, with a drive-cost estimate (+1 calendar
   search per airport per refresh).
5. **True total cost:** detect basic economy and carry-on rules from the live check's flight extensions, plus a
   dated per-airline bag-fee table. Shown as "≈ $X with a carry-on". Needs the fee table kept current.
6. **Alert de-duplication** across neighbouring dates and trip lengths (one alert per "deal window").
7. **Web install (PWA):** a manifest and a small service worker, so iPhone friends get an icon and offline use.
8. **Resizable/list widget** (Android 12+ responsive layouts) showing the top 5.
9. **Browser smoke test in the repo:** the Playwright walkthrough used here, kept as `tools/ui_check.py`. It needs
   Playwright and Chromium, which aren't installed system-wide.
10. **Paid SerpApi tier** (if ever): hourly refresh, more focus cities, and positioning and open-jaw back on.
