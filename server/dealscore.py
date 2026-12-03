"""Deal maths for flightdeals: pure functions, no I/O, no network (unit-tested in tests/test_dealscore.py).

Why a seasonal baseline: a 6-month calendar holds Christmas fares and January fares side by side. Comparing a date
with the mean of the whole calendar makes every cheap-season date look like a "deal" and hides real drops in peak
season. Here a date is compared with the MEDIAN price of departures within +-window days of it (same route, same
trip type, over the recent runs), so January is compared with January.
"""
import bisect
import datetime as dt
import statistics

D = dt.date.fromisoformat


def median(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def percentile_rank(x, xs):
    """Share of xs that are cheaper than x: 0.0 = cheapest of all, 1.0 = most expensive."""
    xs = [v for v in xs if v is not None]
    if not xs:
        return None
    below = sum(1 for v in xs if v < x)
    return below / len(xs)


class Season:
    """Seasonal 'typical price' lookup for one route + trip type.

    points: iterable of (out_date 'YYYY-MM-DD', price) from the recent runs (the current run included: even with no
    history, a date is then compared with the weeks around it, which is what a flexible traveler cares about)."""

    def __init__(self, points, window_days=21, min_points=8):
        pts = sorted((D(o).toordinal(), p) for o, p in points if o and p)
        self.days = [d for d, _ in pts]
        self.prices = [p for _, p in pts]
        self.window = window_days
        self.min_points = min_points
        self.all_median = median(self.prices)

    def typical(self, out_date):
        """(median price of departures within +-window days, number of points). Falls back to the whole-route
        median when the window is too thin (start/end of the horizon, sparse data)."""
        d = D(out_date).toordinal()
        lo = bisect.bisect_left(self.days, d - self.window)
        hi = bisect.bisect_right(self.days, d + self.window)
        near = self.prices[lo:hi]
        if len(near) >= self.min_points:
            return statistics.median(near), len(near)
        return self.all_median, len(self.prices)


def discount(price, typical):
    """Fraction below typical (0.4 = 40% cheaper than usual; negative = pricier than usual)."""
    if not typical or price is None:
        return None
    return 1 - price / typical


def is_mistake(disc, google_typical_low=None, price=None, threshold=0.55):
    """Possible mistake / error fare: far below the route's usual price (and below Google's low end, if known)."""
    if disc is None or disc < threshold:
        return False
    return google_typical_low is None or price is None or price < 0.7 * google_typical_low


def deal_score(disc, pct=None, stops=None, google_level=None, round_trip=True):
    """0-100 'how good is this' score, used for ranking. Not a probability.

    70 pts discount (50%+ below typical = all 70) + 15 pts how cheap among this route's dates (cheapest = 15)
    + 10 pts stops (nonstop 10, one stop 5, unknown 5) + Google's own verdict (low +5, high -10)
    - 5 for one-way fares when ranked against round trips (half a trip)."""
    if disc is None:
        return None
    s = max(0.0, min(1.0, disc / 0.5)) * 70
    s += (1 - pct) * 15 if pct is not None else 7.5
    s += {0: 10, 1: 5}.get(stops, 5 if stops is None else 0)
    s += {"low": 5, "high": -10}.get(google_level or "", 0)
    s -= 0 if round_trip else 5
    return int(round(max(0, min(100, s))))


def label(disc, thr=0.33):
    """Short verdict shared by page, feed and app."""
    if disc is None:
        return "new"
    if disc >= thr:
        return "deal"
    if disc >= 0.15:
        return "good"
    if disc >= -0.05:
        return "normal"
    return "high"


def trend(series, min_points=3):
    """series: [(iso datetime, price)] oldest first, e.g. the cheapest price of each run.
    -> ('rising'|'falling'|'flat'|None, change per week as a fraction). Least-squares slope over time."""
    pts = [(dt.datetime.fromisoformat(t).timestamp() / 86400, p) for t, p in series if p]
    if len(pts) < min_points or pts[-1][0] - pts[0][0] < 2:
        return None, None
    n = len(pts)
    mx = sum(x for x, _ in pts) / n
    my = sum(y for _, y in pts) / n
    var = sum((x - mx) ** 2 for x, _ in pts)
    if not var or not my:
        return None, None
    slope = sum((x - mx) * (y - my) for x, y in pts) / var  # $ per day
    weekly = slope * 7 / my
    return ("rising" if weekly > 0.03 else "falling" if weekly < -0.03 else "flat"), round(weekly, 3)


def advice(days_out, disc, pct=None, trend_dir=None, domestic=True, google_level=None, thr=0.33):
    """'book' / 'watch' / 'wait' with a one-line reason. A rule-of-thumb hint, not a forecast.

    Rules of thumb (widely published booking-window studies): domestic fares are usually lowest 3 weeks to 3 months
    before departure, international 2 to 6 months; fares climb steeply in the last 2-3 weeks."""
    sweet = (21, 90) if domestic else (45, 180)
    if days_out is None or disc is None:
        return "watch", "Not enough price history yet"
    if disc >= thr or google_level == "low" and (pct is None or pct <= 0.1):
        return "book", "Unusually cheap for these dates. Book if they work for you"
    if days_out < 21:
        return "book", "Fares usually climb in the last 3 weeks before departure"
    if trend_dir == "rising" and disc >= 0:
        return "book", "Prices on this route have been rising"
    if disc < -0.05 and days_out > sweet[0]:
        return "wait", "Pricier than usual and there is still time; watch for a drop"
    if days_out > sweet[1]:
        return "wait", "Early: fares for these dates often drop closer to the booking window"
    if trend_dir == "falling":
        return "watch", "Prices have been falling; it may get cheaper"
    return "watch", "A fair price; worth watching for a dip"


WEEKEND_PATTERNS = (  # (leave weekday, return weekday, label); Monday = 0
    (4, 6, "Fri–Sun"), (3, 6, "Thu–Sun"), (4, 0, "Fri–Mon"), (3, 0, "Thu–Mon"), (5, 0, "Sat–Mon"))


def weekends(out_prices, back_prices, start=None, top=8):
    """Cheapest long-weekend trips from two one-way calendars ({date: price} out from home, {date: price} back home).
    One result per weekend (the cheapest pattern), best first."""
    best = {}
    for o, p_out in out_prices.items():
        d = D(o)
        if start and d < start:
            continue
        for lw, rw, name in WEEKEND_PATTERNS:
            if d.weekday() != lw:
                continue
            r = d + dt.timedelta(days=(rw - lw) % 7)
            p_back = back_prices.get(r.isoformat())
            if p_back is None:
                continue
            sat = d + dt.timedelta(days=(5 - d.weekday()) % 7)  # the weekend's Saturday identifies it
            tot = p_out + p_back
            if sat not in best or tot < best[sat]["price"]:
                best[sat] = {"out": o, "ret": r.isoformat(), "nights": (r - d).days, "pattern": name,
                             "price": tot, "legs": [p_out, p_back]}
    return sorted(best.values(), key=lambda w: (w["price"], w["out"]))[:top]


def weekend_trips(rows, start=None, top=8):
    """Cheapest long weekends from round-trip calendars: rows [(out, ret, price)] of single round-trip tickets.
    Keeps trips whose leave/return weekdays match WEEKEND_PATTERNS; one per weekend (the cheapest), best first."""
    best = {}
    for o, r, price in rows:
        if not r or not price:
            continue
        d, back = D(o), D(r)
        if start and d < start:
            continue
        name = next((n for lw, rw, n in WEEKEND_PATTERNS
                     if d.weekday() == lw and back.weekday() == rw and 0 < (back - d).days <= 4), None)
        if not name:
            continue
        sat = d + dt.timedelta(days=(5 - d.weekday()) % 7)  # the weekend's Saturday identifies it
        if sat not in best or price < best[sat]["price"]:
            best[sat] = {"out": o, "ret": r, "nights": (back - d).days, "pattern": name, "price": price}
    return sorted(best.values(), key=lambda w: (w["price"], w["out"]))[:top]


def month_best(rows):
    """rows: [(out, ret, price)] -> cheapest per calendar month, in month order."""
    best = {}
    for o, r, p in rows:
        m = o[:7]
        if m not in best or p < best[m][2]:
            best[m] = (o, r, p)
    return [{"month": m, "out": o, "ret": r, "price": p} for m, (o, r, p) in sorted(best.items())]


def downsample(series, n=30):
    """Keep at most n points (evenly spaced, always the last one) for sparklines."""
    if len(series) <= n:
        return list(series)
    step = (len(series) - 1) / (n - 1)
    return [series[round(i * step)] for i in range(n)]
