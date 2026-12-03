"""Unit tests for the deal maths. Run: python3 -m unittest discover -s server/tests"""
import datetime as dt
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import dealscore as ds  # noqa: E402


def days(start, prices):
    d = dt.date.fromisoformat(start)
    return [((d + dt.timedelta(days=i)).isoformat(), p) for i, p in enumerate(prices)]


class SeasonTest(unittest.TestCase):
    def test_january_is_compared_with_january_not_christmas(self):
        # 3 weeks of $1500 holiday fares, then 8 weeks of ~$250 January/February fares
        pts = days("2026-12-10", [1500] * 21 + [250 + (i % 5) * 10 for i in range(56)])
        s = ds.Season(pts)
        typ, n = s.typical("2027-01-25")
        self.assertAlmostEqual(typ, 270, delta=15)
        self.assertGreaterEqual(n, 30)
        # an ordinary $250 January fare is NOT a deal against its season...
        self.assertLess(ds.discount(250, typ), 0.15)
        # ...while the whole-calendar mean would have called it ~50% off
        mean = sum(p for _, p in pts) / len(pts)
        self.assertGreater(ds.discount(250, mean), 0.4)

    def test_fallback_to_route_median_when_window_is_thin(self):
        s = ds.Season(days("2027-01-01", [100, 200, 300]), min_points=8)
        self.assertEqual(s.typical("2027-01-02"), (200, 3))

    def test_empty(self):
        s = ds.Season([])
        self.assertEqual(s.typical("2027-01-01"), (None, 0))
        self.assertIsNone(ds.discount(100, None))

    def test_ignores_missing_prices(self):
        s = ds.Season([("2027-01-01", None), ("2027-01-02", 100), (None, 50)], min_points=1)
        self.assertEqual(s.typical("2027-01-01"), (100, 1))


class ScoreTest(unittest.TestCase):
    def test_bounds_and_order(self):
        self.assertEqual(ds.deal_score(0.9, 0.0, 0, "low"), 100)
        self.assertEqual(ds.deal_score(-1, 1.0, 3, "high"), 0)
        self.assertIsNone(ds.deal_score(None))
        nonstop = ds.deal_score(0.3, 0.1, 0)
        two_stops = ds.deal_score(0.3, 0.1, 2)
        self.assertGreater(nonstop, two_stops)
        self.assertGreater(ds.deal_score(0.4, 0.5, 1), ds.deal_score(0.2, 0.5, 1))
        self.assertGreater(ds.deal_score(0.3, round_trip=True), ds.deal_score(0.3, round_trip=False))

    def test_labels(self):
        self.assertEqual(ds.label(None), "new")
        self.assertEqual(ds.label(0.40), "deal")
        self.assertEqual(ds.label(0.20), "good")
        self.assertEqual(ds.label(0.0), "normal")
        self.assertEqual(ds.label(-0.2), "high")

    def test_mistake(self):
        self.assertTrue(ds.is_mistake(0.6))
        self.assertFalse(ds.is_mistake(0.4))
        self.assertFalse(ds.is_mistake(None))
        self.assertFalse(ds.is_mistake(0.6, google_typical_low=100, price=90))  # Google's range says it's normal-ish
        self.assertTrue(ds.is_mistake(0.6, google_typical_low=300, price=120))

    def test_percentile(self):
        self.assertEqual(ds.percentile_rank(1, [1, 2, 3, 4]), 0)
        self.assertEqual(ds.percentile_rank(4, [1, 2, 3, 4]), 0.75)
        self.assertIsNone(ds.percentile_rank(1, []))


class TrendTest(unittest.TestCase):
    def test_directions(self):
        t0 = dt.datetime(2026, 11, 1)
        up = [((t0 + dt.timedelta(days=i)).isoformat(), 100 + 3 * i) for i in range(10)]
        down = [((t0 + dt.timedelta(days=i)).isoformat(), 200 - 3 * i) for i in range(10)]
        flat = [((t0 + dt.timedelta(days=i)).isoformat(), 150 + (i % 2)) for i in range(10)]
        self.assertEqual(ds.trend(up)[0], "rising")
        self.assertEqual(ds.trend(down)[0], "falling")
        self.assertEqual(ds.trend(flat)[0], "flat")

    def test_not_enough(self):
        self.assertEqual(ds.trend([("2026-12-01T07:00", 100), ("2026-12-01T08:00", 90)]), (None, None))
        self.assertEqual(ds.trend([("2026-12-01T07:00", 100)] * 5), (None, None))  # all at one moment


class AdviceTest(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(ds.advice(60, 0.4)[0], "book")
        self.assertEqual(ds.advice(10, 0.0)[0], "book")
        self.assertEqual(ds.advice(60, 0.05, trend_dir="rising")[0], "book")
        self.assertEqual(ds.advice(60, -0.2)[0], "wait")
        self.assertEqual(ds.advice(150, 0.05)[0], "wait")  # domestic, too early
        self.assertEqual(ds.advice(150, 0.05, domestic=False)[0], "watch")
        self.assertEqual(ds.advice(60, 0.05, google_level="low", pct=0.05)[0], "book")
        self.assertEqual(ds.advice(None, 0.1)[0], "watch")


class WeekendTest(unittest.TestCase):
    def test_finds_cheapest_pattern_per_weekend(self):
        # 2027-01-07 is a Thursday
        out = {"2027-01-07": 50, "2027-01-08": 90, "2027-01-14": 200, "2027-01-15": 100}
        back = {"2027-01-10": 60, "2027-01-11": 40, "2027-01-17": 100, "2027-01-18": 120}
        w = ds.weekends(out, back)
        self.assertEqual(len(w), 2)
        first = w[0]
        self.assertEqual((first["out"], first["ret"], first["price"], first["pattern"]), ("2027-01-07", "2027-01-11", 90, "Thu–Mon"))
        self.assertEqual(first["nights"], 4)
        self.assertEqual(w[1]["price"], 200)  # Fri 15 -> Sun 17

    def test_start_filter_and_top(self):
        out = {"2027-01-08": 10}
        back = {"2027-01-10": 10}
        self.assertEqual(ds.weekends(out, back, start=dt.date(2027, 1, 9)), [])
        self.assertEqual(len(ds.weekends(out, back, top=0)), 0)


class MiscTest(unittest.TestCase):
    def test_month_best(self):
        rows = [("2027-01-05", "2027-01-12", 300), ("2027-01-20", "2027-01-27", 250), ("2027-02-01", None, 400)]
        self.assertEqual([m["price"] for m in ds.month_best(rows)], [250, 400])

    def test_weekend_trips_from_round_trip_tickets(self):
        rows = [("2027-01-14", "2027-01-17", 250),   # Thu-Sun
                ("2027-01-15", "2027-01-18", 199),   # Fri-Mon, same weekend, cheaper -> kept
                ("2027-01-16", "2027-01-19", 99),    # Sat-Tue: not a weekend pattern
                ("2027-01-21", "2027-01-24", 230),   # next weekend Thu-Sun
                ("2027-01-12", "2027-01-15", 50)]    # Tue-Fri: no
        w = ds.weekend_trips(rows)
        self.assertEqual([(x["out"], x["pattern"], x["price"], x["nights"]) for x in w],
                         [("2027-01-15", "Fri–Mon", 199, 3), ("2027-01-21", "Thu–Sun", 230, 3)])
        self.assertEqual(ds.weekend_trips(rows, start=ds.D("2027-01-20")), [w[1]])

    def test_downsample(self):
        s = list(range(100))
        d = ds.downsample(s, 10)
        self.assertEqual(len(d), 10)
        self.assertEqual(d[0], 0)
        self.assertEqual(d[-1], 99)
        self.assertEqual(ds.downsample([1, 2], 10), [1, 2])


if __name__ == "__main__":
    unittest.main()
