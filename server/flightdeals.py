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
import datetime as dt, html, json, math, pathlib, sqlite3, statistics, sys, time, urllib.error, urllib.parse, urllib.request

APP = pathlib.Path("/srv/apps/flightdeals")
CFG = json.loads((APP / "config.json").read_text())
KEY_FILE = pathlib.Path.home() / ".config/flightdeals/serpapi_key"
DB = APP / "data/flightdeals.db"
WWW = APP / "www/index.html"
LOG = APP / "data/run.log"
NOW = dt.datetime.now()
TODAY = dt.date.today()
ARGS = set(sys.argv[1:])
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
""")
RUN = NOW.strftime("%Y-%m-%dT%H:%M")


def account():
    """SerpApi account info (free to read): searches left, renewal date. {} if it can't be read."""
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
    url = "https://serpapi.com/search.json?" + urllib.parse.urlencode({**q, "api_key": KEY_FILE.read_text().strip()})
    ok, cached, data = 0, 0, {}
    try:
        with urllib.request.urlopen(url, timeout=120) as r:
            data = json.load(r)
        ok = 1 if data.get("search_metadata", {}).get("status") == "Success" and "error" not in data else 0
        cached = 1 if data.get("search_information", {}).get("cached") or data.get("search_metadata", {}).get("cached") else 0
    except urllib.error.HTTPError as e:
        try:
            data = json.load(e)
        except Exception:
            data = {"error": f"HTTP {e.code}"}
    except Exception as e:  # timeouts, network
        data = {"error": f"{type(e).__name__}: {e}"}
    db.execute("INSERT INTO searches VALUES (?,?,?,?,?)", (dt.datetime.now().isoformat(timespec="seconds"), engine, json.dumps(q), ok, cached))
    db.commit()
    if data.get("error"):
        log(f"  {engine} {q.get('departure_id', '')}->{q.get('arrival_id', q.get('arrival_area_id', '*'))}: {data['error']}")
    return data


def add_obs(scope, route, route_name, kind, out_date, ret_date, price, meta=None):
    db.execute("INSERT INTO obs VALUES (?,?,?,?,?,?,?,?,?)",
               (RUN, scope, route, route_name, kind, out_date, ret_date, price, json.dumps(meta or {})))


def month_sql(route):
    """SQL filter for focus destinations limited to certain travel months (focus_plan months / whole_trip)."""
    name = next((k for k, v in CFG["focus"].items() if v == route), None)
    months = plan(name).get("months") if name else None
    if not months:
        return ""
    ms = ",".join(str(int(m)) for m in months)
    sql = f" AND CAST(substr(out_date,6,2) AS INTEGER) IN ({ms})"
    if plan(name).get("whole_trip", True):
        sql += f" AND (ret_date IS NULL OR CAST(substr(ret_date,6,2) AS INTEGER) IN ({ms}))"
    return sql


def baseline(route, kind, exclude_run=False):
    """Mean price for this route+kind over the last baseline_days; also the number of points and distinct runs."""
    since = (NOW - dt.timedelta(days=CFG["baseline_days"])).strftime("%Y-%m-%dT%H:%M")
    rows = db.execute("SELECT price, run FROM obs WHERE route=? AND kind=? AND run>=?" + (" AND run<>?" if exclude_run else "") + month_sql(route),
                      (route, kind, since) + ((RUN,) if exclude_run else ())).fetchall()
    prices = [r[0] for r in rows]
    return (statistics.fmean(prices) if prices else None), len(prices), len({r[1] for r in rows})


def is_rt(kind):
    return kind.startswith("rt") or kind.endswith("_rt")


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
    r = db.execute("SELECT MAX(run) FROM obs WHERE route=? AND kind=? AND run>=?", (route, kind, since)).fetchone()
    return r[0]


def cal(route, kind):
    """Latest calendar for route+kind (not older than 3 days): {out_date: (price, ret_date)}."""
    run = fresh_run(route, kind)
    if not run:
        return {}
    return {o: (p, r) for o, r, p in db.execute("SELECT out_date, ret_date, price FROM obs WHERE run=? AND route=? AND kind=?", (run, route, kind))}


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
                add_obs(scope, route, name, kind, row.get("outbound_date"), row.get("return_date"), row["price"])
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
    return [j for j in jobs if j[3]["_ranges"] != []]  # [] = none of the allowed months within the horizon yet


def scan_focus(jobs=None):
    for name, dest, kind, p in (focus_jobs() if jobs is None else jobs):
        p = dict(p)
        calendar("focus", dest, name, kind, ranges=p.pop("_ranges"), **p)


def cal_at(route, kind, run):
    """Calendar for route+kind from the newest run at or before `run`, at most 3 days older: (run, {out_date: price})."""
    since = (dt.datetime.fromisoformat(run) - dt.timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")
    r = db.execute("SELECT MAX(run) FROM obs WHERE scope='focus' AND route=? AND kind=? AND run<=? AND run>=?", (route, kind, run, since)).fetchone()[0]
    if not r:
        return None, {}
    return r, {o: p for o, p in db.execute("SELECT out_date, price FROM obs WHERE run=? AND route=? AND kind=?", (r, route, kind))}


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
                                                                       json.dumps({"k": k, "legs": [p, back[r]]})))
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
    info = {"price": best["price"], "airlines": sorted({l.get("airline") for l in legs if l.get("airline")}),
            "stops": max(len(legs) - 1, 0), "duration": best.get("total_duration")}
    return info, data.get("price_insights") or {}, data.get("search_metadata", {}).get("google_flights_url")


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
            if best2:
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
    """Current-run prices at least deal_threshold below the route's average."""
    deals = []
    for route, kind, scope, name in db.execute("SELECT DISTINCT route, kind, scope, route_name FROM obs WHERE run=? AND scope IN ('focus','anywhere','intl') "
                                               "AND kind NOT LIKE '%\\_m' ESCAPE '\\'", (RUN,)).fetchall():
        if scope == "focus":
            avg, n, _ = baseline(route, kind)
            if not avg or n < CFG["min_baseline_points"]:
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


def send_alert(key, price, title, lines, url):
    prev = db.execute("SELECT price FROM alerts WHERE key=?", (key,)).fetchone()
    if prev and price > prev[0] * 0.95:
        return log(f"  already alerted: {title}")
    msg = "\n".join(l for l in lines if l)
    if "--no-alerts" not in ARGS:
        ntfy(title, msg, url)
    db.execute("INSERT OR REPLACE INTO alerts VALUES (?,?,?,?)", (key, price, NOW.isoformat(timespec="seconds"), title + "\n" + msg + (f"\n{url}" if url else "")))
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
        prev = db.execute("SELECT price FROM alerts WHERE key=?", (key,)).fetchone()
        if prev and d["price"] > prev[0] * 0.95:
            continue  # already alerted at this price
        dep, arr = endpoints(d["scope"], d["route"], d["kind"])
        ret = d["ret"] if is_rt(d["kind"]) else None
        dom = is_domestic(d)
        v = verify(dep, arr, d["out"], ret, CFG.get("domestic_max_layover_min") if dom else None)
        sent += 1
        if not v:
            log(f"  deal not confirmed (no live flights): {d['name']} {d['kind']} {d['out']} ${d['price']:.0f}")
            continue
        live, ins, url = v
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
        title = f"✈ {d['name']}: ${price} — {drop:.0%} below average"
        lines = [f"{'MSP → ' if dep == HOME else ''}{d['name']}{' → MSP' if arr == HOME else ''}, {describe_trip(d['kind'], d['out'], ret)}",
                 f"${price} vs average ${d['avg']:.0f}{lvl}",
                 ", ".join(live["airlines"]) + (", nonstop" if live["stops"] == 0 else f", {live['stops']} stop(s)")
                 + (f", layovers ≤ {CFG['domestic_max_layover_min'] / 60:g} h" if dom and CFG.get("domestic_max_layover_min") else ""),
                 typ_txt, "Tap to open in Google Flights."]
        send_alert(key, price, title, lines, url)


# ---------------------------------------------------------------- page
def latest_run(scope):
    r = db.execute("SELECT MAX(run) FROM obs WHERE scope=?", (scope,)).fetchone()
    return r[0]


def explore_rows(scope, keep=lambda name: True):
    run = latest_run(scope)
    if not run:
        return [], run
    out = []
    since = (dt.datetime.fromisoformat(run) - dt.timedelta(days=CFG["baseline_days"])).strftime("%Y-%m-%dT%H:%M")
    for route, name, kind, out_date, ret_date, price, meta in db.execute(
            "SELECT route, route_name, kind, out_date, ret_date, price, meta FROM obs WHERE scope=? AND run=? AND kind NOT LIKE '%\\_m' ESCAPE '\\'", (scope, run)):
        if not keep(name):
            continue
        hist = [p for (p,) in db.execute("SELECT price FROM obs WHERE route=? AND kind IN (?, ?) AND run>=? AND run<>?", (route, kind, kind + "_m", since, run))]
        avg = statistics.fmean(hist) if len(hist) >= CFG["anywhere_min_history"] else None
        out.append(dict(route=route, name=name, kind=kind, out=out_date, ret=ret_date, price=price, avg=avg,
                        drop=(1 - price / avg) if avg else None, meta=json.loads(meta)))
    return out, run


def top_n(rows, n=None):
    ranked = sorted([o for o in rows if o["drop"] is not None], key=lambda o: -o["drop"])
    unranked = sorted([o for o in rows if o["drop"] is None], key=lambda o: o["price"])
    n = n or CFG["top_n"]
    return ranked[:n] + ([] if len(ranked) >= n else unranked[:n - len(ranked)])


def focus_rows():
    rows = []
    jobs = focus_jobs() + [(n, r, "rtx", None) for n, r in CFG["focus"].items() if plan(n).get("combine_one_ways")]
    for name, route, kind, _ in jobs:
        run = db.execute("SELECT MAX(run) FROM obs WHERE scope='focus' AND route=? AND kind=?", (route, kind)).fetchone()[0]
        if not run:
            continue
        best = db.execute("SELECT out_date, ret_date, price FROM obs WHERE run=? AND route=? AND kind=?" + month_sql(route) + " ORDER BY price LIMIT 1", (run, route, kind)).fetchone()
        if not best:
            continue
        avg, n, _ = baseline(route, kind)
        rows.append(dict(name=name, kind=kind, out=best[0], ret=best[1], price=best[2], avg=avg, n=n, run=run,
                         drop=(1 - best[2] / avg) if avg else None))
    return rows, latest_run("focus")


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
    alerts = db.execute("SELECT ts, text FROM alerts ORDER BY ts DESC LIMIT 15").fetchall()
    used = month_usage()

    def pct(x):
        return f"{x:.0%}" if x is not None else "–"

    def trip(o):
        return f"{e(o['out'] or '')}{' → ' + e(o['ret']) if o.get('ret') else ''}"

    def explore_table(rows, n=None):
        t = ["<table><tr><th>#</th><th>Destination</th><th>Trip</th><th>Dates</th><th>Price</th><th>Average</th><th>Below avg</th><th>Airline / stops</th></tr>"]
        for i, o in enumerate(top_n(rows, n), 1):
            m = o["meta"]
            cls = ' class="deal"' if o["drop"] and o["drop"] >= THR else ""
            link = f'<a href="{e(m["link"])}">{e(o["name"])}</a>' if m.get("link") else e(o["name"])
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
<p class="muted">Deal = at least {THR:.0%} below the average price seen for that route and trip type over the last {CFG['baseline_days']} days.
Prices: Google Flights via SerpApi, {e(CFG['currency'])}, {CFG['adults']} adult, economy. Searches used this month: {used} of {CFG['monthly_search_budget']}.</p>
<!--any--><h2>Top {CFG['top_n']} deals anywhere from {e(HOME)} right now</h2><p class="muted">From the Explore scan of {e(arun or 'never')}.
Ranked by how far below each destination's own average; destinations without enough history yet are listed by price.</p>""",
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
             "<table><tr><th>Route</th><th>Trip</th><th>Cheapest dates</th><th>Price</th><th>Average</th><th>Below avg</th><th>Checked</th></tr>")
    for r in focus:
        cls = ' class="deal"' if r["drop"] is not None and r["drop"] >= THR else ""
        route = f"{e(r['name'])} → MSP" if r["kind"] == "ow_back" else f"MSP → {e(r['name'])}"
        h.append(f"<tr{cls}><td>{route}</td><td>{e(kind_txt(r['kind']))}</td><td>{trip(r)}</td><td>${r['price']:.0f}</td>"
                 f"<td>{'$%.0f' % r['avg'] if r['avg'] else '–'}</td><td>{pct(r['drop'])}</td><td>{e(r['run'][:10])}</td></tr>")
    h.append("</table><h2>Recent alerts</h2>" + ("".join(f"<pre>{e(ts)}\n{e(t)}</pre>" for ts, t in alerts) or "<p class=muted>None yet.</p>"))
    h.append(f"<p class=muted>Updated {dt.datetime.now():%Y-%m-%d %H:%M}.</p></body></html>")
    tmp = WWW.with_suffix(".tmp")
    tmp.write_text("\n".join(h))
    tmp.replace(WWW)
    write_feed(focus, top_n(any_rows), alerts, top_n([r for r in any_rows if not r["name"].endswith("United States")], CFG.get("top_n_international", 10)))


def write_feed(focus, top, alerts, intl=()):
    """deals.json for the phone app / widget (same data as the page)."""
    import hashlib
    city = {v: k for k, v in CFG["focus"].items()}
    def r2(x):
        return round(x, 3) if x is not None else None
    feed = {"version": 1, "updated": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "home": HOME,
            "home_name": CFG["home_name"], "threshold": THR, "focus": [], "anywhere": [], "international": [], "alerts": [],
            "domestic_max_layover_min": CFG.get("domestic_max_layover_min")}
    for r in focus:
        dest = next((v for k, v in CFG["focus"].items() if k == r["name"]), None)
        q_dest = {"/m/05qtj": "Paris", "/m/02_286": "New York"}.get(dest, r["name"].split(" (")[0])
        frm, to = (q_dest, HOME) if r["kind"] == "ow_back" else (HOME, q_dest)
        link = "https://www.google.com/travel/flights?" + urllib.parse.urlencode(
            {"q": f"Flights from {frm} to {to} on {r['out']}" + (f" through {r['ret']}" if r.get("ret") else " one way"), "curr": CFG["currency"], "hl": "en"})
        feed["focus"].append({"city": r["name"].split(" (")[0], "name": r["name"], "kind": r["kind"], "trip": kind_txt(r["kind"]),
                              "direction": "to_home" if r["kind"] == "ow_back" else "from_home", "out": r["out"], "ret": r.get("ret"),
                              "price": r["price"], "avg": r2(r["avg"]), "drop": r2(r["drop"]), "checked": r["run"], "link": link})
    for key, rows in (("anywhere", top), ("international", intl)):
      for o in rows:
        m = o["meta"]
        city_name, _, country = o["name"].partition(", ")
        feed[key].append({"city": city_name, "country": country, "code": o["route"], "trip": kind_txt(o["kind"]), "kind": o["kind"],
                                 "out": o["out"], "ret": o.get("ret"), "price": o["price"], "avg": r2(o["avg"]), "drop": r2(o["drop"]),
                                 "airline": m.get("airline"), "stops": m.get("number_of_stops"), "link": m.get("link")})
    for ts, text in alerts:
        lines = text.split("\n")
        url = lines[-1] if lines[-1].startswith("http") else None
        body = lines[1:-1] if url else lines[1:]
        feed["alerts"].append({"id": hashlib.sha1((ts + lines[0]).encode()).hexdigest()[:12], "ts": ts, "title": lines[0].lstrip("✈ ").strip(),
                               "text": "\n".join(l for l in body if not l.startswith("Tap to open")), "link": url})
    out = WWW.parent / "deals.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(feed, ensure_ascii=False, indent=1))
    tmp.replace(out)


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
    last = {(r, k): run for r, k, run in db.execute("SELECT route, kind, MAX(run) FROM obs WHERE scope='focus' GROUP BY route, kind")}
    jobs = [(last.get((j[1], j[2]), ""), 1, j) for j in focus_jobs()]
    ex = CFG["explore"]
    if ex.get("round_trip") or ex.get("one_way"):
        a_last = db.execute("SELECT MAX(run) FROM obs WHERE scope='anywhere' AND kind NOT LIKE '%\\_m' ESCAPE '\\'").fetchone()[0] or ""
        jobs.append((a_last, int(bool(ex.get("round_trip"))) + int(bool(ex.get("one_way"))), "anywhere"))
    picked, spend = [], 0
    for _, cost, j in sorted(jobs, key=lambda x: x[0]):  # stable: config order among ties
        if spend + cost <= budget:
            picked.append(j)
            spend += cost
    if not picked:
        log(f"run {RUN} skipped: {left} searches left for {runs_left} runs until {renew}")
        return write_page()
    try:
        names = [j if j == "anywhere" else f"{j[0].split(' (')[0]} {j[2]}" for j in picked]
        log(f"run {RUN} start, paced: {left} searches left until {renew} ({runs_left} runs) -> {', '.join(names)} + live checks")
        scan_focus([j for j in picked if j != "anywhere"])
        combine_one_ways()
        if "anywhere" in picked:
            scan_anywhere()
        deals = find_deals()
        log(f"  {len(deals)} candidate deal(s) at {THR:.0%}+ below average")
        alert(deals, max_checks=max(0, allowance - (month_usage() - start)))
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
        log(f"  {len(deals)} candidate deal(s) at {THR:.0%}+ below average")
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
