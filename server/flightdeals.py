#!/usr/bin/env python3
"""flightdeals: flight-deal finder for MSP using SerpApi (Google Flights data).

PACED MODE (config pacing.enabled, used on the free plan): each run spends only its share of the searches left
until the plan renews (searches left / days left), keeps 1 for the live check before an alert, and refreshes the
focus calendars that were refreshed longest ago. Anywhere / international / open jaw / positioning are off.

Full mode, every run ("core"):
  1. Focus routes (config "focus"): Google Flights *calendar* prices for every departure date in the next
     horizon_days -- round trips of each length in rt_days, one way out, one way back.
  2. Anywhere: Google Travel *Explore* from the home airport (round trip of ~1 week, and one way).
  3. Deal = a price at least deal_threshold (33%) below the AVERAGE (mean) price seen for the same route and
     trip type over the last baseline_days, AND Google itself rating that exact trip "low". Before alerting, the
     exact trip is re-checked with a normal Google Flights search (live price, airline, stops, Google's "typical
     price" range and price level, booking link). Explore averages only use earlier regular Explore scans
     (the per-month seed values from --bootstrap help rank the page but never trigger alerts).
  4. Phone alert via ntfy (tap opens Google Flights). Same deal is not re-alerted unless it gets 5% cheaper.
  5. Writes the deals page to www/index.html.

At most every smart_every_hours ("smart" scan, more searches):
  6. International: Explore from MSP limited to each region in config "international" (top 5 international list,
     alerts with the same rules as Anywhere).
  7. Open jaw (fly into A, home from B): one-way-home calendars for the "return_from" cities; combos priced as two
     one-way tickets from calendars, plus a few live single-ticket multi-city checks per run. Deal = the trip is
     deal_threshold below the average ROUND TRIP price to A for the same trip length.
  8. Positioning: cheap one-way MSP -> gateway, then an international flight from the gateway that leaves
     connect_hours after the positioning flight lands, either round trip from the gateway (+ one way back to MSP)
     or open jaw home straight to MSP. Compared with flying the same trip from MSP.

  flightdeals.py                 one run (what the timer runs; smart scan included when due)
  flightdeals.py --smart         force the smart scan     --no-smart   skip it
  flightdeals.py --bootstrap     also seed "anywhere" averages with one Explore search per month
  flightdeals.py --no-alerts     run, store, write page, but send no alerts
  flightdeals.py --page          only rewrite the page from stored data (no searches)
  flightdeals.py --usage         show searches used this month
"""
import base64, datetime as dt, html, json, math, os, pathlib, random, re, sqlite3, statistics, sys, time, urllib.error, urllib.parse, urllib.request

# Everything below can be pointed elsewhere for tests (all optional; production uses the defaults):
#   FLIGHTDEALS_HOME   app folder with config.json, data/, www/       (default /srv/apps/flightdeals)
#   FLIGHTDEALS_NOW    pretend "now", e.g. 2026-12-01T07:06            (default: the real time)
#   FLIGHTDEALS_FAKE   folder of canned SerpApi answers: no network, no searches spent (see tests/)
APP = pathlib.Path(os.environ.get("FLIGHTDEALS_HOME", "/srv/apps/flightdeals"))
CFG = json.loads((APP / "config.json").read_text())
KEY_FILE = pathlib.Path.home() / ".config/flightdeals/serpapi_key"
FAKE = os.environ.get("FLIGHTDEALS_FAKE")
DB = APP / "data/flightdeals.db"
WWW = APP / "www/table.html"  # detailed table page; www/index.html is the app UI (deploy.sh copies it)
LOG = APP / "data/run.log"
NOW = dt.datetime.fromisoformat(os.environ["FLIGHTDEALS_NOW"]) if os.environ.get("FLIGHTDEALS_NOW") else dt.datetime.now()
TODAY = NOW.date()
ARGS = set(sys.argv[1:])
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import dealscore as ds  # noqa: E402  (deal maths, unit-tested)

HOME = CFG["home"]
THR = CFG["deal_threshold"]
D = dt.date.fromisoformat


def log(msg):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


# ---------------------------------------------------------------- storage
db = sqlite3.connect(DB)
db.executescript("""
CREATE TABLE IF NOT EXISTS obs (run TEXT, scope TEXT, route TEXT, route_name TEXT, kind TEXT,
    out_date TEXT, ret_date TEXT, price REAL, meta TEXT);
CREATE INDEX IF NOT EXISTS obs_rk ON obs(route, kind, run);
CREATE TABLE IF NOT EXISTS searches (ts TEXT, engine TEXT, params TEXT, ok INTEGER, cached INTEGER);
CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY, price REAL, ts TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS runs (run TEXT PRIMARY KEY, searches INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS insights (ts TEXT, route TEXT, kind TEXT, out_date TEXT, ret_date TEXT, price REAL,
    level TEXT, typical_lo REAL, typical_hi REAL, history TEXT, flight TEXT);
CREATE INDEX IF NOT EXISTS insights_rk ON insights(route, kind, out_date);
""")
RUN = NOW.strftime("%Y-%m-%dT%H:%M")


def migrate():
    """Additive schema changes only (never drops or rewrites data)."""
    if "sent" not in [r[1] for r in db.execute("PRAGMA table_info(alerts)")]:
        db.execute("ALTER TABLE alerts ADD COLUMN sent INTEGER DEFAULT 1")
        # alerts stored by --no-alerts runs before this column existed: the log names them
        if LOG.exists():
            for line in LOG.read_text(errors="replace").splitlines():
                if "ALERT (suppressed) " in line:
                    title = line.split("ALERT (suppressed) ", 1)[1]
                    db.execute("UPDATE alerts SET sent=0 WHERE substr(text, 1, length(?)) = ?", (title, title))
        db.commit()


migrate()


def account():
    """SerpApi account info (free to read): searches left, renewal date. {} if it can't be read."""
    if FAKE:
        f = pathlib.Path(FAKE) / "account.json"
        return json.loads(f.read_text()) if f.exists() else {}
    try:
        url = "https://serpapi.com/account.json?api_key=" + urllib.parse.quote(KEY_FILE.read_text().strip())
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.load(r)
    except Exception:
        return {}


def account_left():
    return account().get("total_searches_left")


def month_usage():
    return db.execute("SELECT COUNT(*) FROM searches WHERE ok=1 AND cached=0 AND ts >= ?",
                      (TODAY.replace(day=1).isoformat(),)).fetchone()[0]


class OutOfBudget(Exception):
    pass


def serp(engine, **params):
    """One SerpApi request. Counts it, enforces the monthly budget, never logs the key."""
    if month_usage() >= CFG["monthly_search_budget"]:
        raise OutOfBudget(f"monthly budget of {CFG['monthly_search_budget']} searches reached")
    q = {"engine": engine, "hl": "en", "gl": "us", "currency": CFG["currency"], **{k: v for k, v in params.items() if v is not None}}
    ok, cached, data = 0, 0, {}
    for attempt in (1, 2, 3):  # failed searches are not billed by SerpApi, so transient errors get two more tries
        data, transient = fetch_serp(q)
        if not transient:
            break
        log(f"  {engine}: {data.get('error')} (attempt {attempt}, retrying)")
        time.sleep(0 if FAKE else 10 * attempt)
    ok = 1 if data.get("search_metadata", {}).get("status") == "Success" and "error" not in data else 0
    cached = 1 if data.get("search_information", {}).get("cached") or data.get("search_metadata", {}).get("cached") else 0
    db.execute("INSERT INTO searches VALUES (?,?,?,?,?)", (dt.datetime.now().isoformat(timespec="seconds"), engine, json.dumps(q), ok, cached))
    db.commit()
    if data.get("error"):
        log(f"  {engine} {q.get('departure_id', '')}->{q.get('arrival_id', q.get('arrival_area_id', '*'))}: {data['error']}")
    return data


def fetch_serp(q):
    """-> (answer dict, transient?). Transient = network trouble or a 5xx/429 answer, worth retrying."""
    if FAKE:
        return fake_serp(q), False
    url = "https://serpapi.com/search.json?" + urllib.parse.urlencode({**q, "api_key": KEY_FILE.read_text().strip()})
    try:
        with urllib.request.urlopen(url, timeout=120) as r:
            return json.load(r), False
    except urllib.error.HTTPError as e:
        try:
            data = json.load(e)
        except Exception:
            data = {"error": f"HTTP {e.code}"}
        return data, e.code >= 500 or e.code == 429
    except Exception as e:  # timeouts, DNS, connection resets
        return {"error": f"{type(e).__name__}: {e}"}, True


def fake_serp(q):
    """Canned answer from FLIGHTDEALS_FAKE: <engine>.json, or <engine>-<arrival>.json when present ('/' -> '_')."""
    folder = pathlib.Path(FAKE)
    arr = str(q.get("arrival_id") or q.get("arrival_area_id") or "").replace("/", "_")
    names = [f"{q['engine']}-{arr}-{q['round_trip_days']}.json"] if q.get("round_trip_days") else []
    if str(q.get("type")) == "3":  # multi-city (open jaw): -multi-token.json for the return-leg lookup, then -multi.json
        names = ([f"{q['engine']}-multi-token.json"] if q.get("departure_token") else []) + [f"{q['engine']}-multi.json"]
    for name in names + [f"{q['engine']}-{arr}.json", f"{q['engine']}.json"]:
        if (folder / name).exists():
            return json.loads((folder / name).read_text())
    return {"search_metadata": {"status": "Success"}}


def add_obs(scope, route, route_name, kind, out_date, ret_date, price, meta=None):
    db.execute("INSERT INTO obs VALUES (?,?,?,?,?,?,?,?,?)",
               (RUN, scope, route, route_name, kind, out_date, ret_date, price, json.dumps(meta or {})))


def focus_sql(route):
    """SQL filter for a focus destination's calendar prices: only nonstop-searched prices for nonstop-only (domestic)
    cities, so older prices that may include long layovers are never shown or used as a baseline; and only the
    allowed travel months (focus_plan months / whole_trip)."""
    name = next((k for k, v in CFG["focus"].items() if v == route), None)
    ns = " AND json_extract(meta, '$.nonstop') = 1" if name and nonstop_only(name) else ""
    months = plan(name).get("months") if name else None
    if not months:
        return ns
    ms = ",".join(str(int(m)) for m in months)
    sql = f" AND CAST(substr(out_date,6,2) AS INTEGER) IN ({ms})"
    if plan(name).get("whole_trip", True):
        sql += f" AND (ret_date IS NULL OR CAST(substr(ret_date,6,2) AS INTEGER) IN ({ms}))"
    return ns + sql


def baseline(route, kind, exclude_run=False):
    """Typical (MEDIAN) price for this route+kind over the last baseline_days; also the number of points and distinct
    runs. Median, not mean: a few holiday fares no longer drag the reference up."""
    since = (NOW - dt.timedelta(days=CFG["baseline_days"])).strftime("%Y-%m-%dT%H:%M")
    rows = db.execute("SELECT price, run FROM obs WHERE route=? AND kind=? AND run>=?" + (" AND run<>?" if exclude_run else "") + focus_sql(route),
                      (route, kind, since) + ((RUN,) if exclude_run else ())).fetchall()
    prices = [r[0] for r in rows]
    return ds.median(prices), len(prices), len({r[1] for r in rows})


_SEASONS = {}


def season(route, kind):
    """Seasonal typical-price lookup for a focus route+kind (each date vs departures within +-season_window_days),
    from all its calendar prices of the last baseline_days. Cached; call _SEASONS.clear() after new prices arrive."""
    if (route, kind) not in _SEASONS:
        since = (NOW - dt.timedelta(days=CFG["baseline_days"])).strftime("%Y-%m-%dT%H:%M")
        pts = db.execute("SELECT out_date, price FROM obs WHERE scope='focus' AND route=? AND kind=? AND run>=?" + focus_sql(route),
                         (route, kind, since)).fetchall()
        _SEASONS[(route, kind)] = ds.Season(pts, CFG.get("season_window_days", 21), CFG.get("season_min_points", 8))
    return _SEASONS[(route, kind)]


def is_rt(kind):
    return kind.startswith("rt") or kind.endswith("_rt")


def wanted(kind):
    """Trip types that are shown and alerted: single round-trip tickets and one-ticket open jaw (oj1). One-way
    tickets are not used for anything (not shown, not combined into round trips: rtx, open jaw oj2) unless config
    one_way_trips is true."""
    if CFG.get("one_way_trips", False):
        return True
    return (is_rt(kind) and kind != "rtx") or kind == "oj1"


def canon(code):
    """Map an airport code to the config's city id when it has one (CDG -> Paris /m/05qtj)."""
    for city, codes in CFG.get("aliases", {}).items():
        if code in codes:
            return city
    return code


def place_name(code):
    for name, c in list(CFG["focus"].items()) + list(CFG.get("open_jaw", {}).get("return_from", {}).items()):
        if c == canon(code):
            return name
    r = db.execute("SELECT route_name FROM obs WHERE route=? AND scope IN ('anywhere','intl') ORDER BY run DESC LIMIT 1", (code,)).fetchone()
    return (r[0].split(",")[0] + f" ({code})") if r else code


def fresh_run(route, kind, max_age_h=72):
    since = (NOW - dt.timedelta(hours=max_age_h)).strftime("%Y-%m-%dT%H:%M")
    r = db.execute("SELECT MAX(run) FROM obs WHERE route=? AND kind=? AND run>=?" + focus_sql(route), (route, kind, since)).fetchone()
    return r[0]


def cal(route, kind):
    """Latest calendar for route+kind (not older than 3 days): {out_date: (price, ret_date)}."""
    run = fresh_run(route, kind)
    if not run:
        return {}
    return {o: (p, r) for o, r, p in db.execute("SELECT out_date, ret_date, price FROM obs WHERE run=? AND route=? AND kind=?" + focus_sql(route), (run, route, kind))}


def add_days(d, n):
    return (D(d) + dt.timedelta(days=n)).isoformat()


# ---------------------------------------------------------------- searches
def chunks():
    start, end = TODAY + dt.timedelta(days=1), TODAY + dt.timedelta(days=CFG["horizon_days"])
    while start <= end:
        stop = min(end, start + dt.timedelta(days=CFG["chunk_days"] - 1))
        yield start.isoformat(), stop.isoformat()
        start = stop + dt.timedelta(days=1)


NCHUNKS = len(list(chunks()))


def plan_ranges(name, trip_days):
    """Departure-date ranges inside the horizon for a destination limited to certain months (None = no limit)."""
    months = plan(name).get("months")
    if not months:
        return None
    whole = plan(name).get("whole_trip", True)
    out, d, end = [], TODAY + dt.timedelta(days=1), TODAY + dt.timedelta(days=CFG["horizon_days"])
    while d <= end:
        ok = all((d + dt.timedelta(days=i)).month in months for i in range(trip_days + 1)) if whole else d.month in months
        if ok:
            if out and (d - D(out[-1][1])).days == 1 and (d - D(out[-1][0])).days < CFG["chunk_days"]:
                out[-1][1] = d.isoformat()
            else:
                out.append([d.isoformat(), d.isoformat()])
        d += dt.timedelta(days=1)
    return [tuple(r) for r in out]


def calendar(scope, route, name, kind, ranges=None, **p):
    n = 0
    for a, b in (chunks() if ranges is None else ranges):
        data = serp("google_flights_calendar", date_range_start=a, date_range_end=b, adults=CFG["adults"], **p)
        for row in data.get("prices") or []:
            if row.get("price"):
                add_obs(scope, route, name, kind, row.get("outbound_date"), row.get("return_date"), row["price"],
                        {"nonstop": 1} if p.get("stops") == 1 else None)
                n += 1
    db.commit()
    log(f"  {scope} {name} {kind}: {n} dated prices")
    return n


def plan(name):
    return CFG.get("focus_plan", {}).get(name, {})


def focus_jobs():
    """Calendar searches per focus destination (config focus_plan: rt_days, one_way)."""
    jobs = []
    for name, dest in CFG["focus"].items():
        jobs += [(name, dest, f"rt{d}", dict(departure_id=HOME, arrival_id=dest, type=1, round_trip_days=d, _ranges=plan_ranges(name, d)))
                 for d in plan(name).get("rt_days", CFG["rt_days"])]
        if plan(name).get("one_way", True):
            jobs += [(name, dest, "ow_out", dict(departure_id=HOME, arrival_id=dest, type=2, _ranges=plan_ranges(name, 0))),
                     (name, dest, "ow_back", dict(departure_id=dest, arrival_id=HOME, type=2, _ranges=plan_ranges(name, 0)))]
    for j in jobs:
        if nonstop_only(j[0]):
            j[3]["stops"] = 1  # Google 'Nonstop only': the price calendar has no layover filter, so this is the only way to keep long layovers out
    return [j for j in jobs if j[3]["_ranges"] != []]


def nonstop_only(name):
    """Domestic focus city whose calendars are searched nonstop-only (config domestic_nonstop_calendars, default on)."""
    return bool(plan(name).get("domestic")) and CFG.get("domestic_nonstop_calendars", True)  # [] = none of the allowed months within the horizon yet


def scan_focus(jobs=None):
    for name, dest, kind, p in (focus_jobs() if jobs is None else jobs):
        p = dict(p)
        calendar("focus", dest, name, kind, ranges=p.pop("_ranges"), **p)


def cal_at(route, kind, run):
    """Calendar for route+kind from the newest run at or before `run`, at most 3 days older: (run, {out_date: price})."""
    since = (dt.datetime.fromisoformat(run) - dt.timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")
    r = db.execute("SELECT MAX(run) FROM obs WHERE scope='focus' AND route=? AND kind=? AND run<=? AND run>=?" + focus_sql(route), (route, kind, run, since)).fetchone()[0]
    if not r:
        return None, {}
    return r, {o: p for o, p in db.execute("SELECT out_date, price FROM obs WHERE run=? AND route=? AND kind=?" + focus_sql(route), (r, route, kind))}


def combine_one_ways(run=None):
    """Round trips of any length in focus_plan combine_one_ways [min, max] days, priced as one way out + one way back
    (for routes where two one-ways cost the same as a round trip, e.g. MSP-NYC). Stored as kind 'rtx'."""
    run = run or RUN
    for name, dest in CFG["focus"].items():
        rng = plan(name).get("combine_one_ways")
        if not rng:
            continue
        ro, out = cal_at(dest, "ow_out", run)
        rb, back = cal_at(dest, "ow_back", run)
        if not out or not back or run not in (ro, rb):
            continue  # need both, and at least one refreshed in this run
        n = 0
        for d, p in out.items():
            opts = [(p + back[add_days(d, k)], k) for k in range(rng[0], rng[1] + 1) if add_days(d, k) in back]
            if opts:
                tot, k = min(opts)
                r = add_days(d, k)
                db.execute("INSERT INTO obs VALUES (?,?,?,?,?,?,?,?,?)", (run, "focus", dest, name, "rtx", d, r, tot,
                                                                       json.dumps({"k": k, "legs": [p, back[r]], **({"nonstop": 1} if nonstop_only(name) else {})})))
                n += 1
        db.commit()
        if run == RUN:
            log(f"  focus {name} rtx: {n} round trips of {rng[0]}-{rng[1]} days from one-way prices")


def explore(dep, typ, area=None, month=None):
    ex = CFG["explore"]
    data = {}
    for attempt in (1, 2):  # Explore sometimes answers "Empty results" and works on a retry
        data = serp("google_travel_explore", departure_id=dep, type=typ, month=month or None, arrival_area_id=area,
                    travel_duration=ex.get("travel_duration") if typ == 1 else None,
                    adults=CFG["adults"] if CFG["adults"] != 1 else None)  # adults=1 makes round-trip Explore return nothing (tested 2026-11-30)
        if data.get("destinations") or "month" in str(data.get("error", "")):
            break
        time.sleep(20)
    out, seen = [], set()
    for d in data.get("destinations") or []:
        code = (d.get("destination_airport") or {}).get("code") or d.get("destination_id")
        if not code or not d.get("flight_price") or code in seen:
            continue  # one row per airport (Explore can list e.g. Miami and Fort Lauderdale, both FLL)
        seen.add(code)
        out.append((code, d))
    return out


def explore_meta(d, **extra):
    return {**{k: d.get(k) for k in ("airline", "number_of_stops", "flight_duration", "link")}, **extra}


def scan_anywhere(months=(0,)):
    ex = CFG["explore"]
    kinds = ([("explore_rt", 1)] if ex.get("round_trip") else []) + ([("explore_ow", 2)] if ex.get("one_way") else [])
    for kind, typ in kinds:
        for m in months:
            n = 0
            for code, d in explore(HOME, typ, month=m):
                add_obs("anywhere", code, f"{d.get('name')}, {d.get('country')}".strip(", "), kind + ("_m" if m else ""),
                        d.get("start_date"), d.get("end_date") if typ == 1 else None, d["flight_price"], explore_meta(d))
                n += 1
            db.commit()
            log(f"  anywhere {kind}{f' month {m}' if m else ''}: {n} destinations")


def scan_international():
    ic = CFG["international"]
    seen = {"intl_rt": set(), "intl_ow": set()}
    for region, area in ic["regions"].items():
        for kind, typ in [("intl_rt", 1)] + ([("intl_ow", 2)] if region in ic.get("one_way_regions", []) else []):
            n = 0
            for code, d in explore(HOME, typ, area=area):
                if code in seen[kind] or d.get("country") == "United States":
                    continue
                seen[kind].add(code)
                add_obs("intl", code, f"{d.get('name')}, {d.get('country')}", kind, d.get("start_date"),
                        d.get("end_date") if typ == 1 else None, d["flight_price"], explore_meta(d, region=region))
                n += 1
            db.commit()
            log(f"  international {region} {kind}: {n} destinations")


def flights(data):
    return sorted([f for f in (data.get("best_flights") or []) + (data.get("other_flights") or []) if f.get("price")],
                  key=lambda f: f["price"])


def tm(s):
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M")


def legs_txt(f):
    legs = f.get("flights") or []
    if not legs:
        return ""
    air = ", ".join(sorted({l.get("airline") for l in legs if l.get("airline")}))
    route = " → ".join([legs[0]["departure_airport"]["id"]] + [l["arrival_airport"]["id"] for l in legs])
    return f"{route}, departs {legs[0]['departure_airport']['time'][-5:]}, lands {legs[-1]['arrival_airport']['time'][-5:]} ({air})"


def verify(dep, arr, out_date, ret_date, max_layover=None):
    """Live Google Flights search for the exact trip -> (cheapest dict, price_insights, google_flights_url) or None.
    max_layover (minutes): Google's layover filter for the whole search, and every returned layover is checked again."""
    data = serp("google_flights", departure_id=dep, arrival_id=arr, outbound_date=out_date,
                return_date=ret_date, type=1 if ret_date else 2, adults=CFG["adults"],
                layover_duration=f"0,{max_layover}" if max_layover else None)
    fl = flights(data)
    if max_layover:
        fl = [f for f in fl if all((l.get("duration") or 0) <= max_layover for l in f.get("layovers") or [])]
    if not fl:
        return None
    best = fl[0]
    legs = best.get("flights") or []
    lays = [l.get("duration") or 0 for l in best.get("layovers") or []]
    info = {"price": best["price"], "airlines": sorted({l.get("airline") for l in legs if l.get("airline")}),
            "stops": max(len(legs) - 1, 0), "duration": best.get("total_duration"), "max_layover": max(lays) if lays else 0,
            "summary": legs_txt(best)}
    return info, data.get("price_insights") or {}, data.get("search_metadata", {}).get("google_flights_url")


def save_insight(route, kind, out_date, ret_date, info, ins):
    """Keep Google's verdict for an exact trip (price level, typical range, ~60 days of price history)."""
    typ = ins.get("typical_price_range") or [None, None]
    hist = [[int(t), p] for t, p in (ins.get("price_history") or []) if p]
    db.execute("INSERT INTO insights VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               (NOW.isoformat(timespec="seconds"), route, kind, out_date, ret_date, info["price"], ins.get("price_level"),
                typ[0], typ[1] if len(typ) > 1 else None, json.dumps(hist), json.dumps(info)))
    db.commit()


def latest_insight(route, kind, out_date, ret_date, max_age_days=3):
    since = (NOW - dt.timedelta(days=max_age_days)).isoformat(timespec="seconds")
    r = db.execute("SELECT ts, price, level, typical_lo, typical_hi, history, flight FROM insights WHERE route=? AND kind=? AND out_date=? "
                   "AND ret_date IS ? AND ts>=? ORDER BY ts DESC LIMIT 1", (route, kind, out_date, ret_date, since)).fetchone()
    if not r:
        return None
    ts, price, level, lo, hi, hist, flight = r
    return {"checked": ts, "price": price, "level": level, "typical": [lo, hi] if lo else None,
            "history": ds.downsample(json.loads(hist or "[]"), 40), "flight": json.loads(flight or "{}")}


def hm(minutes):
    h, m = divmod(int(minutes), 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


# ---------------------------------------------------------------- reference prices
def rt_avg(city, k):
    """Average MSP round-trip price to a focus city for a k-day trip."""
    return baseline(city, f"rt{k}")[0]


def msp_rt_ref(code):
    """(average, cheapest current) MSP round-trip price to a destination, for comparing positioning trips."""
    city = canon(code)
    if city in CFG["focus"].values():
        avgs = [a for a in (rt_avg(city, k) for k in CFG["rt_days"]) if a]
        cur = [min(p for p, _ in c.values()) for c in (cal(city, f"rt{k}") for k in CFG["rt_days"]) if c]
        if avgs and cur:
            return statistics.fmean(avgs), min(cur)
    avg, n, _ = baseline(code, "intl_rt")
    run = fresh_run(code, "intl_rt")
    cur = db.execute("SELECT MIN(price) FROM obs WHERE run=? AND route=? AND kind='intl_rt'", (run, code)).fetchone()[0] if run else None
    return (avg, cur) if avg and cur else (None, None)


# ---------------------------------------------------------------- open jaw
def scan_openjaw():
    oj = CFG["open_jaw"]
    for name, code in oj["return_from"].items():
        calendar("ojcal", code, name, "ow_back", departure_id=code, arrival_id=HOME, type=2)
    into = [(n, CFG["focus"][n]) for n in oj["into"]]
    backs = {code: name for name, code in list(oj["return_from"].items()) + into}
    cands = []
    for a_name, A in into:
        out_a, back_a = cal(A, "ow_out"), cal(A, "ow_back")
        for B, b_name in backs.items():
            if B == A:
                continue
            back_b = cal(B, "ow_back")
            best2, bestp = None, None
            for k in CFG["rt_days"]:
                avg = rt_avg(A, k)
                if not avg:
                    continue
                for d, (p_out, _) in out_a.items():  # two one-way tickets, real calendar prices
                    r = add_days(d, k)
                    if r in back_b:
                        tot = p_out + back_b[r][0]
                        if not best2 or tot / avg < best2["price"] / best2["avg"]:
                            best2 = dict(out=d, ret=r, k=k, price=tot, avg=avg, legs=[p_out, back_b[r][0]])
                for d, (p_rt, r) in cal(A, f"rt{k}").items():  # single-ticket guess: A round trip with the return leg swapped
                    r = r or add_days(d, k)
                    if r in back_b and r in back_a:
                        proxy = p_rt + back_b[r][0] - back_a[r][0]
                        if not bestp or proxy / avg < bestp["proxy"] / bestp["avg"]:
                            bestp = dict(out=d, ret=r, k=k, proxy=proxy, avg=avg)
            route = f"{A}>{B}"
            if best2 and wanted("oj2"):  # two one-way tickets: only when one-way trips are wanted
                add_obs("openjaw", route, f"{a_name} → {b_name}", "oj2", best2["out"], best2["ret"], best2["price"],
                        {"k": best2["k"], "avg": best2["avg"], "legs": best2["legs"]})
            if bestp:
                cands.append(dict(route=route, A=A, B=B, a_name=a_name, b_name=b_name, **bestp))
    db.commit()
    # live single-ticket checks: least recently checked pairs first, then best guess
    last = dict(db.execute("SELECT route, MAX(run) FROM obs WHERE kind='oj1' GROUP BY route").fetchall())
    cands.sort(key=lambda c: (last.get(c["route"], ""), c["proxy"] / c["avg"]))
    budget = oj["checks_per_run"]
    for c in cands[:budget]:
        data = serp("google_flights", type=3, adults=CFG["adults"], multi_city_json=json.dumps(
            [{"departure_id": HOME, "arrival_id": c["A"], "date": c["out"]}, {"departure_id": c["B"], "arrival_id": HOME, "date": c["ret"]}]))
        fl = flights(data)
        if not fl:
            continue
        f = fl[0]
        add_obs("openjaw", c["route"], f"{c['a_name']} → {c['b_name']}", "oj1", c["out"], c["ret"], f["price"],
                {"k": c["k"], "avg": c["avg"], "out_flight": legs_txt(f), "url": data.get("search_metadata", {}).get("google_flights_url")})
        log(f"  open jaw {c['a_name']} → {c['b_name']} {c['out']}..{c['ret']}: ${f['price']} one ticket (round trip average ${c['avg']:.0f})")
    db.commit()
    for row in db.execute("SELECT route, route_name, kind, out_date, ret_date, price, meta FROM obs WHERE run=? AND scope='openjaw'", (RUN,)).fetchall():
        route, name, kind, out, ret, price, meta = row
        m = json.loads(meta)
        if price <= (1 - THR) * m["avg"]:
            openjaw_alert(route, name, kind, out, ret, price, m)


OJ_LIVE_CHECKS = [0]


# ---------------------------------------------------------------- open jaw scan (paced, one ticket)
def ojs_cfg():
    return CFG.get("open_jaw_scan") or {}


def ojs_due():
    """An open-jaw check is due every open_jaw_scan.every_days (2 h slack so a daily 07:00 run always qualifies)."""
    c = ojs_cfg()
    if not c.get("airports") or not c.get("every_days"):
        return False
    last = db.execute("SELECT MAX(run) FROM obs WHERE scope='ojscan'").fetchone()[0]
    return not last or dt.datetime.fromisoformat(last) <= NOW - dt.timedelta(days=c["every_days"]) + dt.timedelta(hours=2)


def ojs_plan(n=None):
    """The n-th check. The 10 cities are split into two halves of 5 (a fresh split every 6 checks, so over time every pair
    of cities lands on opposite sides); checks alternate which half you fly into and which half you fly home from.
    Leaves on the (n % weeks)-th departure weekday between first_week and last_week from today, trip_days long.
    -> (into list, back list, out, ret)."""
    c = ojs_cfg()
    codes = list(c["airports"])
    if n is None:
        n = db.execute("SELECT COUNT(DISTINCT run) FROM obs WHERE scope='ojscan'").fetchone()[0]
    first = TODAY + dt.timedelta(days=7 * c.get("first_week", 3))
    first += dt.timedelta(days=(c.get("depart_weekday", 4) - first.weekday()) % 7)
    weeks = max(1, c.get("last_week", 26) - c.get("first_week", 3))
    days = c.get("trip_days", 9)
    for k in range(weeks):  # the (n % weeks)-th week, or the next one that isn't in a skipped period (Christmas)
        out = first + dt.timedelta(days=7 * ((n + k) % weeks))
        if not ojs_skipped(out.isoformat(), (out + dt.timedelta(days=days)).isoformat()):
            break
    split = random.Random(f"openjaw-{n // 6}").sample(codes, len(codes)) if n >= 6 else codes  # 1st split: list order
    half = len(split) // 2
    into, back = (split[:half], split[half:]) if n % 2 == 0 else (split[half:], split[:half])
    return into, back, out.isoformat(), (out + dt.timedelta(days=days)).isoformat()


def ojs_skipped(out, ret):
    """True if the trip touches a skipped period (open_jaw_scan.skip_periods, month-day pairs; default Dec 20 - Jan 3,
    when fares are far above normal). Such weeks are not checked and don't count towards a city's usual price."""
    o, r = dt.date.fromisoformat(out), dt.date.fromisoformat(ret)
    for a, b in ojs_cfg().get("skip_periods", [["12-20", "01-03"]]):
        (am, ad), (bm, bd) = map(int, a.split("-")), map(int, b.split("-"))
        for y in range(o.year - 1, r.year + 1):
            start, end = dt.date(y, am, ad), dt.date(y + (1 if (bm, bd) < (am, ad) else 0), bm, bd)
            if o <= end and r >= start:
                return True
    return False


def ojs_typical(into, exclude_run=None):
    """Usual price of open jaws into this city: median of its checks in the last 60 days (not counting trips in a
    skipped period such as Christmas), once 5+ exist."""
    since = (NOW - dt.timedelta(days=60)).strftime("%Y-%m-%dT%H:%M")
    xs = [p for (p, o, r) in db.execute("SELECT price, out_date, ret_date FROM obs WHERE scope='ojscan' AND price IS NOT NULL "
                                        "AND run>=? AND run<>? AND substr(route, 1, instr(route, '>') - 1)=?",
                                        (since, exclude_run or "", into)) if not ojs_skipped(o, r)]
    return ds.median(xs) if len(xs) >= 5 else None


def scan_openjaw_paced():
    """One search: MSP -> any of 5 cities, home from any of the other 5, as one multi-city ticket. Google returns the
    cheapest one-ticket total for each city you can fly into, so one search prices up to 5 'into' cities. The two lists
    never overlap, so every result is a real open jaw. The return city is looked up (1 more search) only for a deal."""
    c = ojs_cfg()
    names = c["airports"]
    into, back, out, ret = ojs_plan()
    q = json.dumps([{"departure_id": HOME, "arrival_id": ",".join(into), "date": out},
                    {"departure_id": ",".join(back), "arrival_id": HOME, "date": ret}])
    data = serp("google_flights", type=3, adults=CFG["adults"], multi_city_json=q)
    url = data.get("search_metadata", {}).get("google_flights_url")
    best = {}  # into city -> cheapest outbound option (its price is the whole one-ticket trip)
    for f in flights(data):
        a = ((f.get("flights") or [{}])[-1].get("arrival_airport") or {}).get("id")
        if a in into and a not in best:
            best[a] = f
    if not best:  # still recorded, so the next check moves on to the next split/week
        add_obs("ojscan", "*>*", f"one of {len(into)} → one of {len(back)}", "oj1", out, ret, None, {"into": into, "others": back, "url": url})
        db.commit()
        return log(f"  open jaw into {', '.join(into)} {out}..{ret}: no results")
    deals = []
    for a, f in sorted(best.items(), key=lambda x: x[1]["price"]):
        typ = ojs_typical(a, exclude_run=RUN)
        drop = ds.discount(f["price"], typ)
        meta = {"into": into, "others": back, "url": url, "out_flight": legs_txt(f),
                "airlines": sorted({l.get("airline") for l in f.get("flights") or [] if l.get("airline")}),
                "stops": max(len(f.get("flights") or []) - 1, 0), "back": None}
        add_obs("ojscan", f"{a}>*", f"{names[a]} → one of {len(back)}", "oj1", out, ret, f["price"], meta)
        log(f"  open jaw into {names[a]} {out}..{ret}: ${f['price']} one ticket"
            + (f" ({drop:.0%} below usual ${typ:.0f})" if drop is not None else " (no usual price for this city yet)"))
        if drop is not None and drop >= THR and f.get("departure_token"):
            deals.append((drop, a, f, typ))
    db.commit()
    missing = [x for x in into if x not in best]
    if missing:
        log(f"  open jaw: no flights shown into {', '.join(missing)}")
    if not deals:
        return
    drop, a, f, typ = max(deals, key=lambda d: d[0])  # only the biggest deal gets the extra search (return city)
    rb = flights(serp("google_flights", type=3, adults=CFG["adults"], multi_city_json=q, departure_token=f["departure_token"]))
    if not rb:
        return log(f"  open jaw into {names[a]}: return flights not found, no alert")
    b = (rb[0].get("flights") or [{}])[0].get("departure_airport", {}).get("id")
    db.execute("UPDATE obs SET route=?, route_name=?, meta=json_set(meta, '$.back', ?, '$.back_flight', ?, '$.price_total', ?) "
               "WHERE scope='ojscan' AND run=? AND route=?",
               (f"{a}>{b}", f"{names[a]} → {names.get(b, b)}", b, legs_txt(rb[0]), rb[0]["price"], RUN, f"{a}>*"))
    db.commit()
    title = f"✈ Open jaw into {names[a]}, home from {names.get(b, b)}: ${f['price']} — {drop:.0%} below usual"
    lines = [f"MSP → {names[a]} {out}, home from {names.get(b, b)} {ret} ({c.get('trip_days', 9)} days)",
             f"${f['price']} as one ticket (multi-city), vs usually about ${typ:.0f} into {names[a]}",
             f"Out: {legs_txt(f)}", f"Back: {legs_txt(rb[0])}",
             "Getting between the two cities is up to you.", "Tap to open in Google Flights."]
    send_alert(f"oj|{a}>{b}|{out}|{ret}", f["price"], title, lines, url or gf_link(HOME, a, out))


def openjaw_rows():
    """Latest check per 'into' city (last 30 days, trip still ahead), cheapest first, for the page and the feed."""
    c = ojs_cfg()
    if not c.get("airports"):
        return []
    since = (NOW - dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M")
    seen, out = set(), []
    for run, route, name, o, r, price, meta in db.execute(
            "SELECT run, route, route_name, out_date, ret_date, price, meta FROM obs WHERE scope='ojscan' AND price IS NOT NULL AND run>=? "
            "AND out_date>? ORDER BY run DESC", (since, TODAY.isoformat())):
        into = route.split(">")[0]
        if into in seen or into not in c["airports"]:
            continue
        seen.add(into)
        m = json.loads(meta)
        typ = ojs_typical(into)
        drop = ds.discount(price, typ)
        out.append({"into": c["airports"].get(into, into), "into_code": into, "back_code": m.get("back"),
                    "back": c["airports"].get(m.get("back")) if m.get("back") else None,
                    "back_options": [c["airports"].get(x, x) for x in m.get("others", [])], "out": o, "ret": r, "price": price,
                    "typical": typ, "drop": drop, "label": ds.label(drop, THR), "airlines": m.get("airlines"), "stops": m.get("stops"),
                    "summary": m.get("out_flight"), "back_summary": m.get("back_flight"), "checked": run, "link": m.get("url")})
    return sorted(out, key=lambda x: x["price"])


def openjaw_alert(route, name, kind, out, ret, price, m):
    A, B = route.split(">")
    if kind == "oj2" and OJ_LIVE_CHECKS[0] >= 2:
        return log(f"  open jaw {name} ${price:.0f} looks like a deal; live check left for the next scan")
    url = m.get("url")
    how = "one ticket (multi-city)" if kind == "oj1" else f"two one-way tickets (${m['legs'][0]:.0f} + ${m['legs'][1]:.0f})"
    if kind == "oj2":  # calendar prices: re-check both one-ways live before alerting
        OJ_LIVE_CHECKS[0] += 1
        v1, v2 = verify(HOME, A, out, None), verify(B, HOME, ret, None)
        if not v1 or not v2 or v1[0]["price"] + v2[0]["price"] > (1 - THR) * m["avg"]:
            log(f"  open jaw {name} ${price:.0f} not confirmed live")
            return
        price = v1[0]["price"] + v2[0]["price"]
        how = f"two one-way tickets (${v1[0]['price']} + ${v2[0]['price']})"
        url = v1[2]
    drop = 1 - price / m["avg"]
    title = f"✈ Open jaw {name}: ${price:.0f} — {drop:.0%} below a round trip"
    lines = [f"MSP → {name.split(' → ')[0]} {out}, home from {name.split(' → ')[1]} {ret} ({m['k']} days)",
             f"${price:.0f} as {how}", f"Average {m['k']}-day MSP round trip to {name.split(' → ')[0]}: ${m['avg']:.0f}",
             m.get("out_flight") and f"Out: {m['out_flight']}", "Getting between the two cities is up to you.", "Tap to open in Google Flights."]
    send_alert(f"oj|{route}|{out}|{ret}", price, title, lines, url)


# ---------------------------------------------------------------- positioning
def pick_gateways():
    ps = CFG["positioning"]
    pool = ps["gateway_pool"]
    run = db.execute("SELECT MAX(run) FROM obs WHERE kind='explore_ow'").fetchone()[0]
    cheap = [r for (r,) in db.execute("SELECT route FROM obs WHERE run=? AND kind='explore_ow' ORDER BY price", (run,)) if r in pool]
    n = ps["gateways_per_run"]
    picked = cheap[:max(n - 1, 1)]
    last = dict(db.execute("SELECT route, MAX(run) FROM obs WHERE kind='pos_in' GROUP BY route").fetchall())
    rest = sorted([g for g in pool if g not in picked], key=lambda g: (last.get(g, ""), pool.index(g)))
    return picked + rest[:n - len(picked)]


def scan_positioning():
    ps = CFG["positioning"]
    lo_h, hi_h = ps["connect_hours"]
    cands = []
    for G in pick_gateways():
        g_name = place_name(G)
        pos_in = cal(G, "pos_in") if fresh_run(G, "pos_in", 1) else {}
        if not pos_in:
            calendar("pos", G, g_name, "pos_in", departure_id=HOME, arrival_id=G, type=2)
            calendar("pos", G, g_name, "pos_home", departure_id=G, arrival_id=HOME, type=2)
            pos_in = cal(G, "pos_in")
        pos_home = cal(G, "pos_home")
        for region, area in ps["regions"].items():
            for kind, typ in (("g_rt", 1), ("g_ow", 2)):
                n = 0
                for X, d in explore(G, typ, area=area):
                    if d.get("country") == "United States" or canon(X) == canon(G):
                        continue
                    out, ret, p_int = d.get("start_date"), d.get("end_date"), d["flight_price"]
                    add_obs("pos", f"{G}>{X}", f"{g_name} → {d.get('name')}", kind, out, ret if typ == 1 else None, p_int, explore_meta(d))
                    n += 1
                    if out not in pos_in:
                        continue
                    avg, cur = msp_rt_ref(X)
                    if not avg:
                        continue
                    if typ == 1:  # round trip from the gateway, then one way gateway -> MSP the day you land (or next day)
                        homes = [(pos_home[r][0], r) for r in (ret, add_days(ret, 1)) if r in pos_home]
                        if not homes:
                            continue
                        p_home, r_home = min(homes)
                        tot = pos_in[out][0] + p_int + p_home
                        cands.append(dict(variant="rt", G=G, X=X, x_name=d.get("name"), out=out, ret=ret, home_date=r_home,
                                          est=tot, parts=[pos_in[out][0], p_int, p_home], avg=avg, cur=cur))
                    else:  # open jaw: gateway -> X one way, X -> MSP direct home 7-12 days later
                        back = cal(canon(X), "ow_back")
                        opts = [(back[add_days(out, k)][0], add_days(out, k)) for k in CFG["rt_days"] if add_days(out, k) in back]
                        if not opts:
                            continue
                        p_back, r = min(opts)
                        tot = pos_in[out][0] + p_int + p_back
                        cands.append(dict(variant="oj", G=G, X=X, x_name=d.get("name"), out=out, ret=r, est=tot,
                                          parts=[pos_in[out][0], p_int, p_back], avg=avg, cur=cur))
                db.commit()
                log(f"  positioning from {G} {region} {kind}: {n} destinations")
    for c in cands:  # page shows the best estimates (calendar/Explore prices, connection not yet checked)
        add_obs("pos", f"{c['G']}>{c['X']}", f"{place_name(c['G'])} → {c['x_name']}", "pos_est_" + c["variant"], c["out"], c["ret"], c["est"],
                {k: c.get(k) for k in ("parts", "avg", "cur", "home_date", "x_name")})
    db.commit()
    good = [c for c in cands if c["est"] <= (1 - THR) * c["avg"] and c["cur"] - c["est"] >= ps["min_saving"]]
    good.sort(key=lambda c: c["est"] / c["avg"])
    log(f"  positioning: {len(cands)} combos priced, {len(good)} worth a live check")
    checked = set()
    for c in good:
        if len(checked) >= ps["checks_per_run"]:
            break
        if (c["G"], canon(c["X"])) in checked:
            continue
        checked.add((c["G"], canon(c["X"])))
        verify_positioning(c, lo_h, hi_h)


def verify_positioning(c, lo_h, hi_h):
    G, X = c["G"], canon(c["X"])
    pos = flights(serp("google_flights", departure_id=HOME, arrival_id=G, outbound_date=c["out"], type=2, adults=CFG["adults"]))
    if not pos:
        return log(f"  positioning {G}→{c['x_name']}: no MSP→{G} flights on {c['out']}")
    def window(f):
        land = tm(f["flights"][-1]["arrival_airport"]["time"])
        return land, land + dt.timedelta(hours=lo_h), land + dt.timedelta(hours=hi_h)
    # cheapest positioning flight that still leaves a same-day connection (departing by 22:00)
    early = [f for f in pos if window(f)[1].date().isoformat() == c["out"] and window(f)[1].hour < 22]
    if not early:
        return log(f"  positioning {G}→{c['x_name']}: no MSP→{G} flight lands early enough for a same-day connection")
    p = early[0]
    land, lo, hi = window(p)
    a, b = lo.hour + (1 if lo.minute else 0), (hi.hour if hi.date() == lo.date() else 23)
    if a > b:
        return log(f"  positioning {G}→{c['x_name']}: connection window runs past midnight")
    times = f"{a},{b}"
    if c["variant"] == "rt":
        data = serp("google_flights", departure_id=G, arrival_id=X, outbound_date=c["out"], return_date=c["ret"], type=1,
                    outbound_times=times, adults=CFG["adults"])
    else:
        data = serp("google_flights", type=3, adults=CFG["adults"], multi_city_json=json.dumps(
            [{"departure_id": G, "arrival_id": X, "date": c["out"], "times": times}, {"departure_id": X, "arrival_id": HOME, "date": c["ret"]}]))
    ok = [f for f in flights(data) if lo <= tm(f["flights"][0]["departure_airport"]["time"]) <= hi]
    if not ok:
        return log(f"  positioning {G}→{c['x_name']}: nothing leaves {lo:%H:%M}–{hi:%H:%M} after the MSP→{G} flight")
    f = ok[0]
    gap = tm(f["flights"][0]["departure_airport"]["time"]) - land
    home = c["parts"][2] if c["variant"] == "rt" else 0
    total = p["price"] + f["price"] + home
    url = data.get("search_metadata", {}).get("google_flights_url")
    meta = {"variant": c["variant"], "avg": c["avg"], "cur": c["cur"], "pos": legs_txt(p), "pos_price": p["price"],
            "intl": legs_txt(f), "intl_price": f["price"], "home_price": home, "home_date": c.get("home_date"),
            "gap_min": int(gap.total_seconds() // 60), "url": url}
    route, name = f"{G}>{c['X']}", f"{place_name(G)} → {c['x_name']}"
    add_obs("pos", route, name, "pos_" + c["variant"], c["out"], c["ret"], total, meta)
    db.commit()
    log(f"  positioning {name} {c['variant']} {c['out']}..{c['ret']}: live ${total} (from MSP: average ${c['avg']:.0f}, now ${c['cur']:.0f})")
    if total > (1 - THR) * c["avg"] or c["cur"] - total < CFG["positioning"]["min_saving"]:
        return
    drop = 1 - total / c["avg"]
    gh, gm = divmod(meta["gap_min"], 60)
    title = f"✈ {c['x_name']} via {G}: ${total} — {drop:.0%} below flying from MSP"
    lines = [f"1) MSP → {G} {c['out']}: ${p['price']} — {legs_txt(p)}",
             f"2) {G} → {c['x_name']} leaves {gh}h{gm:02d} after you land: "
             + (f"${f['price']} round trip {c['out']} → {c['ret']} — {legs_txt(f)}" if c["variant"] == "rt"
                else f"${f['price']} one ticket, home straight to MSP {c['ret']} — {legs_txt(f)}"),
             c["variant"] == "rt" and f"3) {G} → MSP {c['home_date']}: about ${home} (calendar price; pick a flight 3h+ after you land)",
             f"From MSP instead: average ${c['avg']:.0f}, cheapest now ${c['cur']:.0f}",
             "Separate tickets: if the first flight is late, nobody rebooks you; re-check bags in between.",
             "Tap to open the international flight in Google Flights."]
    send_alert(f"pos|{route}|{c['variant']}|{c['out']}|{c['ret']}", total, title, lines, url)


# ---------------------------------------------------------------- deals
def describe_trip(kind, out_date, ret_date):
    return f"round trip {out_date} → {ret_date}" if is_rt(kind) else f"one way {out_date}"


def endpoints(scope, route, kind):
    return (route, HOME) if kind == "ow_back" else (HOME, route)


def find_deals():
    """Current-run prices at least deal_threshold below typical. Focus routes: each date against its season (median of
    departures within +-3 weeks); Explore: against the destination's median of earlier scans."""
    deals = []
    _SEASONS.clear()
    for route, kind, scope, name in db.execute("SELECT DISTINCT route, kind, scope, route_name FROM obs WHERE run=? AND scope IN ('focus','anywhere','intl') "
                                               "AND kind NOT LIKE '%\\_m' ESCAPE '\\'", (RUN,)).fetchall():
        if not wanted(kind):
            continue
        if scope == "focus":
            se = season(route, kind)
            if len(se.prices) < CFG["min_baseline_points"]:
                continue
            best = None
            for out_date, ret_date, price, meta in db.execute("SELECT out_date, ret_date, price, meta FROM obs WHERE run=? AND route=? AND kind=?"
                                                              + focus_sql(route), (RUN, route, kind)):
                typ = se.typical(out_date)[0]
                disc = ds.discount(price, typ)
                if disc is not None and (best is None or (disc, -price) > (best["drop"], -best["price"])):
                    best = dict(scope=scope, route=route, name=name, kind=kind, out=out_date, ret=ret_date, price=price,
                                avg=typ, drop=disc, meta=json.loads(meta))
            if best and best["drop"] >= THR:
                deals.append(best)
            continue
        else:
            if not CFG.get("anywhere_alerts"):
                continue
            avg, n, runs = baseline(route, kind, exclude_run=True)
            if not avg or runs < CFG["anywhere_min_history"]:  # earlier regular Explore scans with this destination
                continue
        rows = db.execute("SELECT out_date, ret_date, price, meta FROM obs WHERE run=? AND route=? AND kind=? ORDER BY price LIMIT 1",
                          (RUN, route, kind)).fetchall()
        for out_date, ret_date, price, meta in rows:
            if price <= (1 - THR) * avg:
                deals.append(dict(scope=scope, route=route, name=name, kind=kind, out=out_date, ret=ret_date,
                                  price=price, avg=avg, drop=1 - price / avg, meta=json.loads(meta)))
    return sorted(deals, key=lambda d: -d["drop"])


def ntfy(title, msg, click=None, prio="4"):
    topic = pathlib.Path("/srv/apps/ntfy/topic.txt").read_text().strip()
    headers = {"Title": title.encode("utf-8").decode("latin-1", "replace"), "Priority": prio, "Tags": "airplane"}
    if click:
        headers["Click"] = click
    req = urllib.request.Request(f"{CFG['ntfy_url']}/{topic}", data=msg.encode(), headers=headers)
    urllib.request.urlopen(req, timeout=15)


def alerted_price(key):
    """Price of the last alert really sent for this trip (alerts from --no-alerts test runs don't count)."""
    r = db.execute("SELECT price FROM alerts WHERE key=? AND COALESCE(sent, 1)=1", (key,)).fetchone()
    return r[0] if r else None


def send_alert(key, price, title, lines, url):
    prev = alerted_price(key)
    if prev and price > prev * 0.95:
        return log(f"  already alerted: {title}")
    msg = "\n".join(l for l in lines if l)
    sent = "--no-alerts" not in ARGS
    if sent:
        ntfy(title, msg, url)
    db.execute("INSERT OR REPLACE INTO alerts (key, price, ts, text, sent) VALUES (?,?,?,?,?)",
               (key, price, NOW.isoformat(timespec="seconds"), title + "\n" + msg + (f"\n{url}" if url else ""), int(sent)))
    db.commit()
    log(f"  ALERT {'(suppressed) ' if '--no-alerts' in ARGS else ''}{title}")


def is_domestic(d):
    """US-only trip: focus routes marked domestic in focus_plan, or Explore destinations in the United States."""
    if d["scope"] == "focus":
        name = next((k for k, v in CFG["focus"].items() if v == d["route"]), "")
        return bool(plan(name).get("domestic"))
    return d["name"].endswith(", United States")


def alert(deals, max_checks=None):
    sent = 0
    max_checks = CFG["max_verifications_per_run"] if max_checks is None else max_checks
    for d in deals:
        if sent >= max_checks:
            break
        key = f"{d['route']}|{d['kind']}|{d['out']}|{d['ret']}"
        prev = alerted_price(key)
        if prev and d["price"] > prev * 0.95:
            continue  # already alerted at this price
        dep, arr = endpoints(d["scope"], d["route"], d["kind"])
        ret = d["ret"] if is_rt(d["kind"]) else None
        dom = is_domestic(d)
        v = verify(dep, arr, d["out"], ret, CFG.get("domestic_max_layover_min") if dom else None)
        sent += 1
        if not v:
            log(f"  deal not confirmed (no live flights): {d['name']} {d['kind']} {d['out']} ${d['price']:.0f}")
            continue
        live, ins, _ = v
        # our own search-results link: same format as Google's, plus 'Nonstop only' when the confirmed domestic flight is nonstop
        url = gf_link(dep, arr, d["out"], ret, nonstop=dom and live["stops"] == 0)
        save_insight(d["route"], d["kind"], d["out"], ret, live, ins)
        if live["price"] > d["price"] * 1.10:
            log(f"  deal gone: {d['name']} {d['kind']} {d['out']} calendar ${d['price']:.0f}, live ${live['price']}")
            continue
        price = live["price"]
        if ins.get("price_level") and ins["price_level"] != "low":
            log(f"  not alerted, Google calls ${price} '{ins['price_level']}': {d['name']} {d['kind']} {d['out']}")
            continue
        drop = 1 - price / d["avg"]
        if drop < THR:
            log(f"  deal below threshold after live check: {d['name']} ${price} ({drop:.0%})")
            continue
        typ = ins.get("typical_price_range") or []
        typ_txt = f"Google's typical price: ${typ[0]}–${typ[1]}" if len(typ) == 2 else ""
        lvl = f" (Google says: {ins['price_level']})" if ins.get("price_level") else ""
        title = f"✈ {d['name']}: ${price} — {drop:.0%} below usual"
        lines = [f"{'MSP → ' if dep == HOME else ''}{d['name']}{' → MSP' if arr == HOME else ''}, {describe_trip(d['kind'], d['out'], ret)}",
                 f"${price} vs usually ${d['avg']:.0f}" + (" for these dates" if d["scope"] == "focus" else "") + lvl,
                 ", ".join(live["airlines"]) + (", nonstop" if live["stops"] == 0 else f", {live['stops']} stop(s)")
                 + (f", longest layover {hm(live['max_layover'])}" if live.get("max_layover") else "")
                 + (f" (limit {CFG['domestic_max_layover_min'] / 60:g} h)" if dom and CFG.get("domestic_max_layover_min") else ""),
                 typ_txt, "Tap to open in Google Flights."]
        send_alert(key, price, title, lines, url)


# ---------------------------------------------------------------- page
def latest_run(scope):
    r = db.execute("SELECT MAX(run) FROM obs WHERE scope=?", (scope,)).fetchone()
    return r[0]


def explore_rows(scope, keep=lambda name: True):
    """Latest Explore scan with each destination's typical price (median of earlier scans) and a deal score."""
    run = latest_run(scope)
    if not run:
        return [], run
    out = []
    since = (dt.datetime.fromisoformat(run) - dt.timedelta(days=CFG["baseline_days"])).strftime("%Y-%m-%dT%H:%M")
    for route, name, kind, out_date, ret_date, price, meta in db.execute(
            "SELECT route, route_name, kind, out_date, ret_date, price, meta FROM obs WHERE scope=? AND run=? AND kind NOT LIKE '%\\_m' ESCAPE '\\'", (scope, run)):
        if not keep(name) or not wanted(kind):
            continue
        m = json.loads(meta)
        if long_layover_risk(name, m):
            continue
        hist = [p for (p,) in db.execute("SELECT price FROM obs WHERE route=? AND kind IN (?, ?) AND run>=? AND run<>?", (route, kind, kind + "_m", since, run))]
        avg = ds.median(hist) if len(hist) >= CFG["anywhere_min_history"] else None
        drop = ds.discount(price, avg)
        out.append(dict(route=route, name=name, kind=kind, out=out_date, ret=ret_date, price=price, avg=avg, drop=drop, meta=m,
                        score=ds.deal_score(drop, None, m.get("number_of_stops"), None, is_rt(kind))))
    return out, run


def long_layover_risk(name, meta):
    """Explore has no layover filter and reports only the number of stops, so a domestic destination is shown only
    when its fare is nonstop (a connecting fare could hide a layover over domestic_max_layover_min)."""
    return bool(CFG.get("domestic_max_layover_min")) and name.endswith(", United States") and (meta.get("number_of_stops") or 0) > 0


def alert_wanted(key, text=""):
    """Alert keys are 'route|kind|out|ret' (open jaw: 'oj|...', positioning: 'pos|...'). Hides alerts that rely on
    one-way tickets: one-way trips, open jaw as two one-way tickets, positioning (separate tickets)."""
    parts = (key or "").split("|")
    if CFG.get("one_way_trips", False) or len(parts) < 2:
        return True
    if parts[0] == "oj":
        return "one-way ticket" not in text
    if parts[0] == "pos":
        return False
    return wanted(parts[1])


def layover_unchecked(text, key):
    """Old domestic alert with a connection whose layover was never checked (sent before the layover rule existed;
    newer alerts state 'longest layover'). Kept in the database, left out of the page and the feed."""
    if " stop(s)" not in text or "longest layover" in text:
        return False
    route = (key or "").split("|")[0]
    focus_dom = any(v == route and plan(n).get("domestic") for n, v in CFG["focus"].items())
    return focus_dom or ", United States" in text.split("\n")[0]


def explore_link(o):
    dom = o["name"].endswith(", United States")
    return gf_link(HOME, o["route"], o["out"], o.get("ret") if is_rt(o["kind"]) else None, nonstop=dom and o["meta"].get("number_of_stops") == 0)


def top_n(rows, n=None):
    """One row per destination (its best-scoring trip type; the other is kept as 'alt'), ranked by deal score;
    destinations without enough history yet fill the rest, cheapest first."""
    by_dest = {}
    for o in rows:
        by_dest.setdefault(o["route"], []).append(o)
    best = []
    for opts in by_dest.values():
        opts.sort(key=lambda o: (o["score"] is None, -(o["score"] or 0), o["price"]))
        b = dict(opts[0])
        b["alt"] = [{"kind": o["kind"], "price": o["price"], "out": o["out"], "ret": o["ret"], "drop": o["drop"], "link": explore_link(o)}
                    for o in opts[1:]]
        best.append(b)
    ranked = sorted([o for o in best if o["score"] is not None], key=lambda o: (-o["score"], o["price"]))
    unranked = sorted([o for o in best if o["score"] is None], key=lambda o: o["price"])
    n = n or CFG["top_n"]
    return ranked[:n] + ([] if len(ranked) >= n else unranked[:n - len(ranked)])


def focus_rows():
    """Per focus route+kind: the cheapest date of the latest calendar, judged against its season, plus everything the
    app shows about it (whole calendar, best value date, trend, book/wait hint, Google's verdict, cheapest per month)."""
    rows = []
    _SEASONS.clear()
    jobs = focus_jobs() + [(n, r, "rtx", None) for n, r in CFG["focus"].items() if plan(n).get("combine_one_ways")]
    for name, route, kind, _ in jobs:
        run = db.execute("SELECT MAX(run) FROM obs WHERE scope='focus' AND route=? AND kind=?" + focus_sql(route), (route, kind)).fetchone()[0]
        if not run:
            continue
        cal_rows = db.execute("SELECT out_date, ret_date, price FROM obs WHERE run=? AND route=? AND kind=?" + focus_sql(route)
                              + " AND out_date > ? ORDER BY out_date", (run, route, kind, TODAY.isoformat())).fetchall()
        if not cal_rows:
            continue
        se = season(route, kind)
        prices = [p for _, _, p in cal_rows]
        days = []
        for o, r, p in cal_rows:
            typ = se.typical(o)[0]
            disc = ds.discount(p, typ)
            pct = ds.percentile_rank(p, prices)
            days.append(dict(out=o, ret=r, price=p, typical=typ, drop=disc, pct=pct, score=ds.deal_score(disc, pct, None, None, is_rt(kind))))
        best = min(days, key=lambda x: (x["price"], x["out"]))
        value = max(days, key=lambda x: (x["score"] or -1, -x["price"]))
        prev = db.execute("SELECT price, run FROM obs WHERE route=? AND kind=? AND out_date=? AND ret_date IS ? AND run<?" + focus_sql(route) + " ORDER BY run DESC LIMIT 1",
                          (route, kind, best["out"], best["ret"], run)).fetchone()
        series = db.execute("SELECT run, MIN(price) FROM obs WHERE scope='focus' AND route=? AND kind=?" + focus_sql(route)
                            + " GROUP BY run ORDER BY run", (route, kind)).fetchall()[-60:]
        tdir, tweek = ds.trend(series)
        g = latest_insight(route, kind, best["out"], best["ret"] if is_rt(kind) else None)
        dom = bool(plan(name).get("domestic"))
        adv = ds.advice((D(best["out"]) - TODAY).days, best["drop"], best["pct"], tdir, dom, g and g["level"], THR)
        rows.append(dict(name=name, route=route, kind=kind, out=best["out"], ret=best["ret"], price=best["price"],
                         avg=best["typical"], typical=best["typical"], drop=best["drop"], pct=best["pct"], score=best["score"],
                         label=ds.label(best["drop"], THR), n=len(se.prices), run=run, domestic=dom,
                         mistake=ds.is_mistake(best["drop"], g and g["typical"] and g["typical"][0], best["price"]),
                         prev={"price": prev[0], "run": prev[1]} if prev else None,
                         trend={"dir": tdir, "weekly": tweek, "series": [[r[:10], p] for r, p in ds.downsample(series, 30)]},
                         advice={"code": adv[0], "text": adv[1]}, google=g,
                         value={k: value[k] for k in ("out", "ret", "price", "typical", "drop", "score")} if value["out"] != best["out"] else None,
                         months=ds.month_best([(d["out"], d["ret"], d["price"]) for d in days]),
                         calendar=calendar_blob(days)))
    return rows, latest_run("focus")


def calendar_blob(days):
    """Compact per-date prices for the app's heatmap: index i = start + i days; null = no price that day."""
    if not days:
        return None
    start = D(days[0]["out"])
    n = (D(days[-1]["out"]) - start).days + 1
    price, ret, drop = [None] * n, [None] * n, [None] * n
    for d in days:
        i = (D(d["out"]) - start).days
        price[i] = round(d["price"])
        ret[i] = (D(d["ret"]) - D(d["out"])).days if d["ret"] else None
        drop[i] = round(d["drop"], 3) if d["drop"] is not None else None
    return {"start": start.isoformat(), "price": price, "nights": ret, "drop": drop}


def weekend_rows():
    """Cheapest long weekends (Thu/Fri -> Sun/Mon) for focus cities with a short round-trip calendar (focus_plan
    rt_days of 2-4 days, e.g. 3 = Thu-Sun and Fri-Mon): single round-trip tickets, 0 extra searches.
    Each is compared with the median of all weekend trips in the calendar."""
    out = []
    for name, dest in CFG["focus"].items():
        if not plan(name).get("weekends"):
            continue
        rows, kind_of = [], {}
        for k in [d for d in plan(name).get("rt_days", CFG["rt_days"]) if 2 <= d <= 4]:
            run = db.execute("SELECT MAX(run) FROM obs WHERE scope='focus' AND route=? AND kind=?" + focus_sql(dest), (dest, f"rt{k}")).fetchone()[0]
            if run:
                for o, r, p in db.execute("SELECT out_date, ret_date, price FROM obs WHERE run=? AND route=? AND kind=?" + focus_sql(dest), (run, dest, f"rt{k}")):
                    rows.append((o, r, p))
                    kind_of[(o, r)] = f"rt{k}"
        every = ds.weekend_trips(rows, start=TODAY + dt.timedelta(days=1), top=999)
        typ = ds.median([w["price"] for w in every])
        for w in every[:CFG.get("top_weekends", 8)]:
            out.append({**w, "kind": kind_of[(w["out"], w["ret"])], "city": name.split(" (")[0], "name": name, "typical": typ,
                        "drop": ds.discount(w["price"], typ),
                        "link": gf_link(HOME, dest, w["out"], w["ret"], nonstop=nonstop_only(name)), "nonstop": nonstop_only(name)})
    return out


def query_name(name):
    """Place name Google Flights understands in a text query: config focus_query, else 'Paris (CDG/ORY)' -> 'Paris'."""
    return CFG.get("focus_query", {}).get(name) or name.split(" (")[0]


def _pb(field, value):
    """One protobuf field: int -> varint, str/bytes -> length-delimited."""
    def var(n):
        out = b""
        while True:
            b, n = n & 0x7F, n >> 7
            out += bytes([b | (0x80 if n else 0)])
            if not n:
                return out
    if isinstance(value, int):
        return var(field << 3) + var(value)
    value = value.encode() if isinstance(value, str) else value
    return var(field << 3 | 2) + var(len(value)) + value


def _places(field, place):
    """'MSP' / 'JFK,LGA' -> airports (type 1); '/m/02_286' (Google place id, as in config focus) -> city (type 3)."""
    if place.startswith("/"):
        return _pb(field, _pb(1, 3) + _pb(2, place))
    return b"".join(_pb(field, _pb(1, 1) + _pb(2, code.strip())) for code in place.split(","))


def gf_link(frm, to, out, ret=None, nonstop=False):
    """Google Flights SEARCH RESULTS link for this exact trip (never the Explore/destination page). Same 'tfs' encoding
    Google uses in its own result URLs (and SerpApi returns as google_flights_url); nonstop adds Google's
    'Nonstop only' filter, so the page matches prices that were searched nonstop-only."""
    def leg(date, a, b):
        return _pb(3, _pb(2, date) + (_pb(5, 0) if nonstop else b"") + _places(13, a) + _places(14, b))
    tfs = (_pb(1, 28) + _pb(2, 2) + leg(out, frm, to) + (leg(ret, to, frm) if ret else b"")
           + _pb(8, 1) * CFG.get("adults", 1) + _pb(9, 1) + _pb(14, 1) + _pb(19, 1 if ret else 2))
    return "https://www.google.com/travel/flights?" + urllib.parse.urlencode(
        {"tfs": base64.urlsafe_b64encode(tfs).decode().rstrip("="), "tfu": "EgIIAQ", "curr": CFG["currency"], "hl": "en", "gl": "us"})


def recent(scope, kinds, hours=72):
    since = (NOW - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")
    rows = db.execute(f"SELECT run, route, route_name, kind, out_date, ret_date, price, meta FROM obs WHERE scope=? AND run>=? AND kind IN ({','.join('?' * len(kinds))}) "
                      "ORDER BY run DESC", (scope, since, *kinds)).fetchall()
    seen, out = set(), []
    for run, route, name, kind, o, r, p, meta in rows:  # newest value per route+kind
        if (route, kind) in seen:
            continue
        seen.add((route, kind))
        out.append(dict(run=run, route=route, name=name, kind=kind, out=o, ret=r, price=p, meta=json.loads(meta)))
    return out


KIND_TXT = {"ow_out": "one way from MSP", "ow_back": "one way to MSP", "explore_rt": "round trip (~1 week)", "explore_ow": "one way",
            "intl_rt": "round trip (~1 week)", "intl_ow": "one way", "rtx": "round trip, any 7–12 days (priced as two one-ways)"}


def kind_txt(k):
    return KIND_TXT.get(k) or (f"round trip, {k[2:]} days" if k.startswith("rt") else k)


def write_page():
    e = html.escape
    any_rows, arun = explore_rows("anywhere")
    intl_rows, irun = explore_rows("intl")
    intl_rows += [r for r in any_rows if not r["name"].endswith("United States")]  # Canada/Mexico/Caribbean from the plain Explore scan
    focus, frun = focus_rows()
    focus = [r for r in focus if wanted(r["kind"])]
    alerts = [a for a in db.execute("SELECT ts, text, key FROM alerts WHERE COALESCE(sent, 1)=1 ORDER BY ts DESC LIMIT 40").fetchall()
              if not layover_unchecked(a[1], a[2]) and alert_wanted(a[2], a[1])][:15]
    used = month_usage()

    def pct(x):
        return f"{x:.0%}" if x is not None else "–"

    def trip(o):
        return f"{e(o['out'] or '')}{' → ' + e(o['ret']) if o.get('ret') else ''}"

    def explore_table(rows, n=None):
        t = ["<table><tr><th>#</th><th>Destination</th><th>Trip</th><th>Dates</th><th>Price</th><th>Usual</th><th>Below usual</th><th>Airline / stops</th></tr>"]
        for i, o in enumerate(top_n(rows, n), 1):
            m = o["meta"]
            cls = ' class="deal"' if o["drop"] and o["drop"] >= THR else ""
            link = f'<a href="{e(explore_link(o))}">{e(o["name"])}</a>'
            stops = m.get("number_of_stops")
            t.append(f"<tr{cls}><td>{i}</td><td>{link} ({e(o['route'])})</td><td>{e(kind_txt(o['kind']))}</td><td>{trip(o)}</td>"
                     f"<td>${o['price']:.0f}</td><td>{'$%.0f' % o['avg'] if o['avg'] else 'building'}</td><td>{pct(o['drop'])}</td>"
                     f"<td>{e(m.get('airline') or '')}{'' if stops is None else (', nonstop' if stops == 0 else f', {stops} stop(s)')}</td></tr>")
        return "".join(t) + "</table>"

    h = [f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Flight deals from {e(HOME)}</title><style>
body{{font-family:system-ui,sans-serif;margin:1.2em;max-width:1100px;color:#222}} h1{{font-size:1.4em}} h2{{font-size:1.1em;margin-top:1.6em}}
table{{border-collapse:collapse;width:100%;font-size:.92em}} th,td{{padding:.35em .5em;border-bottom:1px solid #ddd;text-align:left;vertical-align:top}}
th{{background:#f4f4f4}} .deal{{background:#e8f6e8;font-weight:600}} .muted{{color:#777;font-size:.85em}} pre{{white-space:pre-wrap;font-size:.85em}}
</style></head><body><h1>Flight deals from {e(CFG['home_name'])} ({e(HOME)})</h1>
<p class="muted"><a href="./">← Back to the app view</a></p>
<p class="muted">Deal = at least {THR:.0%} below the usual price: for Paris/New York the median price of departures within 3 weeks of the same date
(last {CFG['baseline_days']} days of prices); for Explore destinations the median of earlier scans.
Prices: Google Flights via SerpApi, {e(CFG['currency'])}, {CFG['adults']} adult, economy. Searches used this month: {used} of {CFG['monthly_search_budget']}.</p>
<!--any--><h2>Top {CFG['top_n']} deals anywhere from {e(HOME)} right now</h2><p class="muted">From the Explore scan of {e(arun or 'never')}.
Ranked by deal score (discount, stops, trip type); one line per destination; places without enough history yet are listed by price.</p>""",
         explore_table(any_rows),
         f"""<h2>Top {CFG['top_n']} international deals from {e(HOME)}</h2><p class="muted">Explore scans by region ({e(', '.join(CFG['international']['regions']))}) of {e(irun or 'never')},
plus Canada/Mexico/Caribbean from the scan above. Same ranking.</p>""", explore_table(intl_rows)]

    ex = CFG["explore"]
    if not (ex.get("round_trip") or ex.get("one_way")):
        h = [h[0].split("<!--any-->")[0]]  # anywhere + international lists are off
    elif not CFG.get("smart_enabled", True):
        intl_any = [r for r in any_rows if not r["name"].endswith("United States")]
        h = h[:2] + [f"""<h2>Top {CFG['top_n_international']} international deals from {e(HOME)}</h2><p class="muted">Destinations outside the US from the same Explore scan. Same ranking.</p>""",
                     explore_table(intl_any, CFG["top_n_international"])]
    # open jaw
    oj = recent("openjaw", ["oj1", "oj2"]) if CFG.get("smart_enabled", True) else []
    for o in oj:
        o["drop"] = 1 - o["price"] / o["meta"]["avg"]
    oj.sort(key=lambda o: -o["drop"])
    oj_h = len(h)
    h.append(f"""<h2>Open jaw: fly into one city, home from another</h2><p class="muted">Compared with the average round trip of the same length to the first city.
"One ticket" = live Google Flights multi-city price ({CFG['open_jaw']['checks_per_run']} pairs checked per scan, in rotation). "Two tickets" = two one-way fares from the calendars. Last 3 days.</p>
<table><tr><th>Into → home from</th><th>Dates</th><th>Price</th><th>How</th><th>Round-trip avg</th><th>Below avg</th></tr>""")
    for o in oj[:8]:
        m = o["meta"]
        cls = ' class="deal"' if o["drop"] >= THR else ""
        name = f'<a href="{e(m["url"])}">{e(o["name"])}</a>' if m.get("url") else e(o["name"])
        how = "one ticket" if o["kind"] == "oj1" else f"two tickets (${m['legs'][0]:.0f} + ${m['legs'][1]:.0f})"
        h.append(f"<tr{cls}><td>{name}</td><td>{trip(o)} ({m['k']} d)</td><td>${o['price']:.0f}</td><td>{how}</td><td>${m['avg']:.0f}</td><td>{pct(o['drop'])}</td></tr>")
    h.append("</table>" if oj else "<tr><td colspan=6 class=muted>No data yet.</td></tr></table>")
    if not CFG.get("smart_enabled", True):
        h = h[:oj_h]

    # open jaw scan (one ticket, into one of 10 cities, home from another)
    ojr = openjaw_rows()
    if ojr:
        h.append(f"""<h2>Open jaw: into one city, home from another (one ticket)</h2><p class="muted">One check a day, rotating through
{len(ojs_cfg()['airports'])} cities and departure weeks; each is home from the cheapest of the other cities. Usual = median of all open-jaw checks, last 60 days.</p>
<table><tr><th>Into → home from</th><th>Dates</th><th>Price</th><th>Usual</th><th>Below usual</th><th>Out</th><th>Checked</th></tr>""")
        for o in ojr:
            cls = ' class="deal"' if o["drop"] is not None and o["drop"] >= THR else ""
            name = f"{e(o['into'])} → {e(o['back'] or 'cheapest of ' + ', '.join(o['back_options']))}"
            name = f'<a href="{e(o["link"])}">{name}</a>' if o.get("link") else name
            h.append(f"<tr{cls}><td>{name}</td><td>{trip(o)}</td><td>${o['price']:.0f}</td><td>{'$%.0f' % o['typical'] if o['typical'] else 'building'}</td>"
                     f"<td>{pct(o['drop'])}</td><td>{e(o['summary'] or '')}</td><td>{e(o['checked'][:10])}</td></tr>")
        h.append("</table>")

    # positioning
    pos = [] if not CFG["positioning"].get("enabled") else recent("pos", ["pos_rt", "pos_oj"]) + recent("pos", ["pos_est_rt", "pos_est_oj"], hours=30)
    for o in pos:
        o["save"] = o["meta"]["cur"] - o["price"]
    pos.sort(key=lambda o: (o["kind"] not in ("pos_rt", "pos_oj"), -o["save"]))
    lo_h, hi_h = CFG["positioning"]["connect_hours"]
    if CFG["positioning"].get("enabled"): h.append(f"""<h2>Positioning: cheap flight to another airport, international from there</h2><p class="muted">Total = MSP → gateway + international trip
(+ gateway → MSP for round trips; open jaw comes home straight to MSP). "Checked" = live prices with a {lo_h:g}–{hi_h:g} h connection confirmed. "Estimate" = calendar/Explore prices, connection not checked yet.
Separate tickets: a late first flight is your risk.</p>
<table><tr><th>Route</th><th>Dates</th><th>Total</th><th>Parts</th><th>From MSP now</th><th>Saving</th><th>Status</th></tr>""")
    shown = 0
    for o in pos:
        if shown >= 8 or o["save"] <= 0:
            continue
        m = o["meta"]
        live = o["kind"] in ("pos_rt", "pos_oj")
        variant = (m.get("variant") or o["kind"][-2:])
        parts = (f"${m['pos_price']} + ${m['intl_price']}" + (f" + ${m['home_price']:.0f}" if m.get("home_price") else "")) if live else " + ".join(f"${x:.0f}" for x in m["parts"])
        kindt = "round trip from gateway" if variant == "rt" else "open jaw, home to MSP"
        name = f'<a href="{e(m["url"])}">{e(o["name"])}</a>' if m.get("url") else e(o["name"])
        cls = ' class="deal"' if o["price"] <= (1 - THR) * m["avg"] else ""
        status = f"checked, {m['gap_min'] // 60}h{m['gap_min'] % 60:02d} connection" if live else "estimate"
        h.append(f"<tr{cls}><td>{name}<br><span class=muted>{kindt}</span></td><td>{trip(o)}</td><td>${o['price']:.0f}</td><td>{parts}</td>"
                 f"<td>${m['cur']:.0f} (avg ${m['avg']:.0f})</td><td>${o['save']:.0f}</td><td>{status}</td></tr>")
        shown += 1
    if CFG["positioning"].get("enabled"): h.append("</table>" if shown else "<tr><td colspan=7 class=muted>No data yet.</td></tr></table>")

    h.append(f"<h2>Focus routes</h2><p class=\"muted\">Cheapest date in the next {CFG['horizon_days']} days. Each line is refreshed in rotation (see Checked).</p>"
             "<table><tr><th>Route</th><th>Trip</th><th>Cheapest dates</th><th>Price</th><th>Usual for these dates</th><th>Below usual</th><th>Checked</th></tr>")
    for r in focus:
        cls = ' class="deal"' if r["drop"] is not None and r["drop"] >= THR else ""
        route = f"{e(r['name'])} → MSP" if r["kind"] == "ow_back" else f"MSP → {e(r['name'])}"
        h.append(f"<tr{cls}><td>{route}</td><td>{e(kind_txt(r['kind']))}</td><td>{trip(r)}</td><td>${r['price']:.0f}</td>"
                 f"<td>{'$%.0f' % r['avg'] if r['avg'] else '–'}</td><td>{pct(r['drop'])}</td><td>{e(r['run'][:10])}</td></tr>")
    h.append("</table><h2>Recent alerts</h2>" + ("".join(f"<pre>{e(ts)}\n{e(t)}</pre>" for ts, t, _ in alerts) or "<p class=muted>None yet.</p>"))
    h.append(f"<p class=muted>Updated {dt.datetime.now():%Y-%m-%d %H:%M}.</p></body></html>")
    tmp = WWW.with_suffix(".tmp")
    tmp.write_text("\n".join(h))
    tmp.replace(WWW)
    write_feed(focus, top_n(any_rows), alerts, top_n([r for r in any_rows if not r["name"].endswith("United States")], CFG.get("top_n_international", 10)),
               weekend_rows(), ojr)


def write_feed(focus, top, alerts, intl=(), weekends=(), open_jaw=()):
    """deals.json for the phone app, the web app and the widget. Version 2 only ADDS fields to version 1, so older
    apps keep working (avg/drop now mean 'typical for these dates' / 'below that')."""
    import hashlib
    def r2(x):
        return round(x, 3) if x is not None else None
    feed = {"version": 2, "updated": NOW.astimezone().isoformat(timespec="seconds"), "home": HOME,
            "home_name": CFG["home_name"], "threshold": THR, "focus": [], "anywhere": [], "international": [], "alerts": [],
            "weekends": [], "domestic_max_layover_min": CFG.get("domestic_max_layover_min"),
            "stale_after_hours": round(36 / max(1, (CFG.get("pacing") or {}).get("runs_per_day", 1))),
            "links": {"table": "table.html", "apk": latest_apk()}}
    for r in focus:
        q = query_name(r["name"])
        frm, to = (q, HOME) if r["kind"] == "ow_back" else (HOME, q)
        dest = CFG["focus"][r["name"]]
        ids = {"from": dest, "to": HOME} if r["kind"] == "ow_back" else {"from": HOME, "to": dest}
        ns = nonstop_only(r["name"])
        feed["focus"].append({"city": q, "name": r["name"], "kind": r["kind"], "trip": kind_txt(r["kind"]),
                              "direction": "to_home" if r["kind"] == "ow_back" else "from_home", "out": r["out"], "ret": r.get("ret"),
                              "price": r["price"], "avg": r2(r["avg"]), "drop": r2(r["drop"]), "checked": r["run"],
                              "link": gf_link(ids["from"], ids["to"], r["out"], r.get("ret"), nonstop=ns), "q": {"from": frm, "to": to},
                              "ids": ids, "nonstop": ns,
                              "typical": r2(r["typical"]), "score": r["score"], "label": r["label"], "pct": r2(r["pct"]),
                              "mistake": r["mistake"], "domestic": r["domestic"], "prev": r["prev"], "trend": r["trend"],
                              "advice": r["advice"], "google": r["google"], "value": r["value"], "months": r["months"],
                              "calendar": r["calendar"], "points": r["n"]})
    for key, rows in (("anywhere", top), ("international", intl)):
        for o in rows:
            m = o["meta"]
            city_name, _, country = o["name"].partition(", ")
            feed[key].append({"city": city_name, "country": country, "code": o["route"], "trip": kind_txt(o["kind"]), "kind": o["kind"],
                              "out": o["out"], "ret": o.get("ret"), "price": o["price"], "avg": r2(o["avg"]), "drop": r2(o["drop"]),
                              "airline": m.get("airline"), "stops": m.get("number_of_stops"), "link": explore_link(o),
                              "duration": m.get("flight_duration"), "score": o.get("score"), "label": ds.label(o["drop"], THR),
                              "alt": [{**a, "drop": r2(a["drop"])} for a in o.get("alt", [])]})
    feed["open_jaw"] = [{**o, "typical": r2(o["typical"]), "drop": r2(o["drop"])} for o in open_jaw]
    for w in weekends:
        feed["weekends"].append({**w, "typical": r2(w["typical"]), "drop": r2(w["drop"])})
    for ts, text, key in alerts:
        lines = text.split("\n")
        url = lines[-1] if lines[-1].startswith("http") else None
        body = lines[1:-1] if url else lines[1:]
        trip_dates = re.findall(r"\d{4}-\d{2}-\d{2}", key or "")
        price = re.search(r"\$([\d,]+)", lines[0])
        feed["alerts"].append({"id": hashlib.sha1((ts + lines[0]).encode()).hexdigest()[:12], "ts": ts, "title": lines[0].lstrip("✈ ").strip(),
                               "text": "\n".join(l for l in body if not l.startswith("Tap to open")), "link": url,
                               "price": float(price.group(1).replace(",", "")) if price else None,
                               "out": trip_dates[0] if trip_dates else None, "ret": trip_dates[1] if len(trip_dates) > 1 else None,
                               "expired": bool(trip_dates) and trip_dates[0] < TODAY.isoformat()})
    out = WWW.parent / "deals.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(feed, ensure_ascii=False, separators=(",", ":")))
    tmp.replace(out)


def latest_apk():
    """Newest APK in www/app/ (relative link for the web app's 'Get the Android app' button), or None."""
    def ver(f):
        return [int(x) for x in re.findall(r"\d+", f.stem)] or [0]
    apks = sorted((WWW.parent / "app").glob("*.apk"), key=ver)
    return f"app/{apks[-1].name}" if apks else None


# ---------------------------------------------------------------- main
def need_core():
    return len(CFG["focus"]) * (len(CFG["rt_days"]) + 2) * NCHUNKS + 2 + CFG["max_verifications_per_run"]


def need_smart():
    ic, oj, ps = CFG["international"], CFG["open_jaw"], CFG["positioning"]
    return (len(ic["regions"]) + len(ic.get("one_way_regions", [])) + len(oj["return_from"]) * NCHUNKS + oj["checks_per_run"] + 4
            + (ps["gateways_per_run"] * (2 * NCHUNKS + 2 * len(ps["regions"])) + 2 * ps["checks_per_run"] if ps.get("enabled") else 0))


def smart_due():
    if "--no-smart" in ARGS or not CFG.get("smart_enabled", True) and "--smart" not in ARGS:
        return False
    if "--smart" in ARGS:
        return True
    last = db.execute("SELECT MAX(run) FROM runs WHERE note LIKE '%smart%'").fetchone()[0]
    return not last or dt.datetime.fromisoformat(last) <= NOW - dt.timedelta(hours=CFG["smart_every_hours"] - 1)


def insight_checks(n):
    """Spend up to n spare searches on Google's verdict (price level, typical range, price history) for the cheapest
    current trip of each focus city, oldest verdict first. Off unless config insight_checks > 0."""
    done = 0
    last = dict(db.execute("SELECT route, MAX(ts) FROM insights GROUP BY route").fetchall())
    rows = sorted([r for r in focus_rows()[0] if r["kind"] != "ow_back" and wanted(r["kind"])],
                  key=lambda r: (last.get(CFG["focus"][r["name"]], ""), not is_rt(r["kind"]), r["price"]))
    seen = set()
    for r in rows:
        dest = CFG["focus"][r["name"]]
        ret = r["ret"] if is_rt(r["kind"]) else None
        if done >= n:
            break
        recent_city = last.get(dest, "") >= (NOW - dt.timedelta(days=3)).isoformat(timespec="seconds")
        if r["name"] in seen or recent_city or latest_insight(dest, r["kind"], r["out"], ret):
            continue
        seen.add(r["name"])
        dom = bool(plan(r["name"]).get("domestic"))
        v = verify(HOME, dest, r["out"], ret, CFG.get("domestic_max_layover_min") if dom else None)
        done += 1
        if v:
            save_insight(dest, r["kind"], r["out"], ret, v[0], v[1])
            log(f"  insight {r['name']} {r['out']}: live ${v[0]['price']}, Google says {v[1].get('price_level')}, typical {v[1].get('typical_price_range')}")
    return done


def paced_run(start, acct, pc):
    """Spend only this run's share of the searches left until the plan renews; refresh the stalest calendars."""
    try:
        renew = D(acct["plan_renewal_date"])
    except Exception:
        renew = (TODAY.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
    left = acct.get("total_searches_left")
    if left is None:
        left = CFG["monthly_search_budget"] - month_usage()
    runs_left = max(1, (renew - TODAY).days * pc.get("runs_per_day", 1))
    allowance = left // runs_left
    budget = max(0, allowance - pc.get("reserve_checks", 1))
    # jobs: each focus calendar (1 search) and the anywhere Explore scan (2 searches); stalest first
    def last_run(route, kind):  # nonstop-only cities: an older any-stops calendar counts as never searched
        return db.execute("SELECT MAX(run) FROM obs WHERE scope='focus' AND route=? AND kind=?" + focus_sql(route), (route, kind)).fetchone()[0] or ""
    jobs = [(last_run(j[1], j[2]), 1, j) for j in focus_jobs()]
    ex = CFG["explore"]
    if ex.get("round_trip") or ex.get("one_way"):
        a_last = db.execute("SELECT MAX(run) FROM obs WHERE scope='anywhere' AND kind NOT LIKE '%\\_m' ESCAPE '\\'").fetchone()[0] or ""
        jobs.append((a_last, int(bool(ex.get("round_trip"))) + int(bool(ex.get("one_way"))), "anywhere"))
    picked, spend = [], 0
    if ojs_due() and budget >= 1:  # open jaw first: it has its own schedule (open_jaw_scan.every_days)
        picked.append("openjaw")
        spend += 1
    for _, cost, j in sorted(jobs, key=lambda x: x[0]):  # stable: config order among ties
        if spend + cost <= budget:
            picked.append(j)
            spend += cost
    if not picked:
        log(f"run {RUN} skipped: {left} searches left for {runs_left} runs until {renew}")
        return write_page()
    try:
        names = [j if j in ("anywhere", "openjaw") else f"{j[0].split(' (')[0]} {j[2]}" for j in picked]
        log(f"run {RUN} start, paced: {left} searches left until {renew} ({runs_left} runs) -> {', '.join(names)} + live checks")
        scan_focus([j for j in picked if j not in ("anywhere", "openjaw")])
        combine_one_ways()
        if "anywhere" in picked:
            scan_anywhere()
        if "openjaw" in picked:
            scan_openjaw_paced()
        deals = find_deals()
        log(f"  {len(deals)} candidate deal(s) at {THR:.0%}+ below usual")
        alert(deals, max_checks=max(0, allowance - (month_usage() - start)))
        spare = allowance - (month_usage() - start)
        if CFG.get("insight_checks") and spare > 0:
            insight_checks(min(spare, CFG["insight_checks"]))
    except OutOfBudget as e:
        log(f"  stopped: {e}")
    finally:
        used = month_usage() - start
        db.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?)", (RUN, used, "paced"))
        db.commit()
        write_page()
        log(f"run {RUN} done, {used} searches used (month total {month_usage()})")


def main():
    if "--usage" in ARGS:
        print(f"searches this month: {month_usage()} of budget {CFG['monthly_search_budget']}; a core run needs up to {need_core()}, a smart scan up to {need_smart()}")
        return
    if "--page" in ARGS:
        write_page()
        return
    start = month_usage()
    acct = account()
    left = acct.get("total_searches_left")
    pc = CFG.get("pacing") or {}
    if pc.get("enabled") and not ARGS & {"--smart", "--bootstrap"}:
        return paced_run(start, acct, pc)
    smart = smart_due()
    need = need_core() + (need_smart() if smart else 0)
    if smart and left is not None and left < need:
        log(f"  smart scan postponed: plan has {left} searches left, core + smart needs up to {need}")
        smart, need = False, need_core()
    if left is not None and left < need:
        log(f"run {RUN} skipped: SerpApi plan has {left} searches left, a full run needs up to {need}")
        write_page()
        return
    note = ""
    try:
        log(f"run {RUN} start{' with smart scan' if smart else ''} (searches used this month: {start}; plan searches left: {left}; this run needs up to {need})")
        if "--no-focus" not in ARGS:
            scan_focus()
        if "--no-anywhere" not in ARGS:
            scan_anywhere()
            if "--bootstrap" in ARGS:
                scan_anywhere(months=[(TODAY.month + i - 1) % 12 + 1 for i in range(1, 7)])  # Google accepts the next 6 months, from next month
        if smart:
            scan_international()
        deals = find_deals()
        log(f"  {len(deals)} candidate deal(s) at {THR:.0%}+ below usual")
        alert(deals)
        if smart:
            for step in (scan_openjaw,) + ((scan_positioning,) if CFG["positioning"].get("enabled") else ()):
                try:
                    step()
                except OutOfBudget:
                    raise
                except Exception as e:  # one broken step must not stop the rest
                    log(f"  {step.__name__} failed: {type(e).__name__}: {e}")
            note = "smart"
    except OutOfBudget as e:
        log(f"  stopped: {e}")
    finally:
        used = month_usage() - start
        db.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?)", (RUN, used, note))
        db.commit()
        write_page()
        log(f"run {RUN} done, {used} searches used (month total {month_usage()})")


if __name__ == "__main__":
    main()
