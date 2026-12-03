"""End-to-end: a paced run on an empty install with canned SerpApi answers (no network, no searches spent).
Run: python3 -m unittest discover -s server/tests"""
import datetime as dt
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import urllib.parse

SERVER = pathlib.Path(__file__).resolve().parents[1]
NOW = dt.datetime(2026, 12, 1, 7, 0)


def dates(n=180):
    return [(NOW.date() + dt.timedelta(days=i)).isoformat() for i in range(1, n + 1)]


def tfs(link):
    """Decoded Google Flights 'tfs' blob of a search link (bytes)."""
    import base64
    q = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
    t = q["tfs"][0]
    return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))


def calendar(price_of, ret_days=None):
    rows = []
    for d in dates():
        row = {"outbound_date": d, "price": price_of(d)}
        if ret_days:
            row["return_date"] = (dt.date.fromisoformat(d) + dt.timedelta(days=ret_days)).isoformat()
        rows.append(row)
    return {"search_metadata": {"status": "Success"}, "prices": rows}


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = pathlib.Path(tempfile.mkdtemp(prefix="flightdeals-test-"))
        home, fake = cls.tmp / "home", cls.tmp / "fake"
        for d in (home / "data", home / "www" / "app", fake):
            d.mkdir(parents=True)
        cfg = json.loads((SERVER / "config.example.json").read_text())
        (home / "config.json").write_text(json.dumps(cfg))
        (home / "www" / "app" / "MSP-Flight-Deals-1.10.apk").write_bytes(b"x")
        (home / "www" / "app" / "MSP-Flight-Deals-1.9.apk").write_bytes(b"x")
        w = lambda name, obj: (fake / name).write_text(json.dumps(obj))
        w("account.json", {"total_searches_left": 300, "plan_renewal_date": "2027-01-01"})
        # NYC 7-day round trips: ~$290, one mistake-looking $70 on Jan 20; 3-day round trips (weekends): ~$230
        w("google_flights_calendar-_m_02_286-7.json", calendar(lambda d: 70 if d == "2027-01-20" else 280 + (int(d[-2:]) % 3) * 10, ret_days=7))
        w("google_flights_calendar-_m_02_286-3.json", calendar(lambda d: 200 + (int(d[-2:]) % 5) * 10, ret_days=3))
        w("google_flights_calendar-_m_05qtj.json", calendar(lambda d: 1100 + int(d[-2:]) * 3, ret_days=9))
        w("google_travel_explore.json", {"search_metadata": {"status": "Success"}, "destinations": [
            {"name": "Denver", "country": "United States", "destination_airport": {"code": "DEN"}, "flight_price": 50,
             "start_date": "2027-01-07", "end_date": "2027-01-13", "airline": "Frontier", "number_of_stops": 0, "link": "https://example.com/den"},
            {"name": "Cancún", "country": "Mexico", "destination_airport": {"code": "CUN"}, "flight_price": 300,
             "start_date": "2027-02-07", "end_date": "2027-02-13", "airline": "Sun Country", "number_of_stops": 0},
            {"name": "Orlando", "country": "United States", "destination_airport": {"code": "MCO"}, "flight_price": 45,
             "start_date": "2027-01-09", "end_date": "2027-01-15", "airline": "Spirit", "number_of_stops": 1}]})
        w("google_flights.json", {"search_metadata": {"status": "Success", "google_flights_url": "https://example.com/gf"},
                                  "best_flights": [{"price": 42, "layovers": [{"duration": 80}], "flights": [
                                      {"airline": "Delta", "departure_airport": {"id": "MSP", "time": "2027-01-20 06:00"},
                                       "arrival_airport": {"id": "DTW", "time": "2027-01-20 08:40"}},
                                      {"airline": "Delta", "departure_airport": {"id": "DTW", "time": "2027-01-20 10:00"},
                                       "arrival_airport": {"id": "LGA", "time": "2027-01-20 11:50"}}]}],
                                  "price_insights": {"price_level": "low", "typical_price_range": [120, 200],
                                                     "price_history": [[1764000000, 150], [1764500000, 60]]}})
        leg = lambda a, b, t: {"airline": "Icelandair", "departure_airport": {"id": a, "time": t + " 19:30"}, "arrival_airport": {"id": b, "time": t + " 23:30"}}
        w("google_flights-multi.json", {"search_metadata": {"status": "Success", "google_flights_url": "https://www.google.com/travel/flights?tfs=multi"},
                                        "best_flights": [{"price": 610 + 10 * i, "departure_token": "tok", "flights": [leg("MSP", "KEF", "2026-12-25"), leg("KEF", c, "2026-12-26")]}
                                                         for i, c in enumerate(["AMS", "CDG", "LHR", "DUB", "KEF", "FCO", "CPH", "FRA", "MUC", "MAD"])]})
        w("google_flights-multi-token.json", {"search_metadata": {"status": "Success"},
                                              "best_flights": [{"price": 610, "flights": [leg("AMS", "KEF", "2027-01-03"), leg("KEF", "MSP", "2027-01-03")]}]})
        cls.env = {**os.environ, "FLIGHTDEALS_HOME": str(home), "FLIGHTDEALS_FAKE": str(fake), "FLIGHTDEALS_NOW": NOW.isoformat()}
        cls.run_out = cls.script("--no-alerts")
        cls.home = home
        cls.feed = json.loads((home / "www" / "deals.json").read_text())

    @classmethod
    def script(cls, *args):
        r = subprocess.run([sys.executable, str(SERVER / "flightdeals.py"), *args], env=cls.env, capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def db(self, sql):
        con = sqlite3.connect(self.home / "data" / "flightdeals.db")
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()

    def test_paced_run_spends_its_share_only(self):
        # 300 left / 31 days -> 9 allowed: Paris 1 + NYC 2 round-trip calendars + anywhere 1 (round trips only),
        # + 1 open-jaw check, then one live check: the $70 NYC 7-day round trip
        self.assertIn("paced: 300 searches left", self.run_out)
        self.assertEqual(self.db("SELECT COUNT(*) FROM searches")[0][0], 6)
        self.assertEqual(self.db("SELECT COUNT(*) FROM searches WHERE engine='google_travel_explore'")[0][0], 1)
        self.assertEqual([k for (k,) in self.db("SELECT key FROM alerts")], ["/m/02_286|rt7|2027-01-20|2027-01-27"])
        self.assertLessEqual(self.db("SELECT COUNT(*) FROM searches")[0][0], 300 // 31)

    def test_mistake_fare_found_verified_and_suppressed_alert_not_published(self):
        self.assertIn("ALERT (suppressed)", self.run_out)
        self.assertEqual(self.db("SELECT DISTINCT sent FROM alerts"), [(0,)])
        self.assertEqual(self.feed["alerts"], [])
        self.assertIn("longest layover 1 h 20 min", self.db("SELECT text FROM alerts")[0][0])

    def test_feed_v2_focus(self):
        f = self.feed
        self.assertEqual(f["version"], 2)
        self.assertEqual(f["links"]["apk"], "app/MSP-Flight-Deals-1.10.apk")  # numeric version order, not text order
        self.assertEqual(sorted(x["kind"] for x in f["focus"]), ["rt3", "rt7", "rt9"])  # round-trip tickets only
        out = next(x for x in f["focus"] if x["kind"] == "rt7")
        self.assertEqual((out["out"], out["ret"], out["price"], out["label"]), ("2027-01-20", "2027-01-27", 70, "deal"))
        self.assertTrue(out["mistake"])
        self.assertEqual(out["advice"]["code"], "book")
        self.assertEqual(out["google"]["level"], "low")
        self.assertGreater(out["typical"], 250)
        cal = out["calendar"]
        self.assertEqual(cal["start"], "2026-12-02")
        self.assertEqual(cal["price"][(dt.date(2027, 1, 20) - dt.date(2026, 12, 2)).days], 70)
        self.assertTrue(out["link"].startswith("https://www.google.com/travel/flights?tfs="))
        self.assertIn(b"2027-01-20", tfs(out["link"]))
        self.assertIn(b"2027-01-27", tfs(out["link"]))
        self.assertIn(b"/m/02_286", tfs(out["link"]))
        self.assertIn(b"(\x00", tfs(out["link"]))  # field 5 = 0: Google's 'Nonstop only' filter (domestic)
        self.assertTrue(out["nonstop"])
        paris = next(x for x in f["focus"] if x["city"] == "Paris")
        self.assertTrue(all(m["month"][5:] in ("01", "02") for m in paris["months"]))  # Paris limited to Jan-Feb
        self.assertEqual(paris["calendar"]["nights"][0], 9)
        self.assertNotIn(b"(\x00", tfs(paris["link"]))  # international: no stop filter

    def test_domestic_calendars_nonstop_only(self):
        params = [json.loads(p) for (p,) in self.db("SELECT params FROM searches WHERE engine='google_flights_calendar'")]
        nyc = [p for p in params if "/m/02_286" in (p.get("arrival_id"), p.get("departure_id"))]
        paris = [p for p in params if "/m/05qtj" in (p.get("arrival_id"), p.get("departure_id"))]
        self.assertTrue(nyc and all(p.get("stops") == 1 for p in nyc))
        self.assertTrue(paris and all("stops" not in p for p in paris))
        self.assertTrue(all(p.get("type") == 1 for p in params))  # no one-way searches at all
        self.assertEqual(self.db("SELECT COUNT(*) FROM obs WHERE route='/m/02_286' AND COALESCE(json_extract(meta, '$.nonstop'), 0) <> 1"), [(0,)])
        live = [json.loads(p) for (p,) in self.db("SELECT params FROM searches WHERE engine='google_flights'") if json.loads(p).get("type") != 3]
        self.assertTrue(live and all(p.get("layover_duration") == "0,150" for p in live))

    def test_every_link_is_a_flight_search(self):
        f = self.feed
        links = [x["link"] for k in ("focus", "anywhere", "international", "weekends") for x in f[k]]
        links += [a["link"] for k in ("anywhere", "international") for x in f[k] for a in x.get("alt", [])]
        self.assertTrue(links)
        for link in links:
            self.assertTrue(link.startswith("https://www.google.com/travel/flights?tfs="), link)
        self.assertNotIn("travel/explore", (self.home / "www" / "table.html").read_text())

    def test_feed_weekends_and_explore(self):
        f = self.feed
        self.assertTrue(f["weekends"])
        for w in f["weekends"]:  # single round-trip tickets from the 3-day calendar: Thu-Sun or Fri-Mon
            self.assertEqual(w["kind"], "rt3")
            self.assertIn(w["pattern"], ("Thu–Sun", "Fri–Mon"))
            self.assertNotIn("legs", w)
            self.assertIn(dt.date.fromisoformat(w["out"]).weekday(), (3, 4))
        self.assertEqual(len({(dt.date.fromisoformat(w["out"]) + dt.timedelta(days=(5 - dt.date.fromisoformat(w["out"]).weekday()) % 7))
                              for w in f["weekends"]}), len(f["weekends"]))  # one per weekend
        self.assertEqual({a["code"] for a in f["anywhere"]}, {"DEN", "CUN"})  # MCO hidden: domestic with a stop (layover unknown)
        self.assertEqual([a["code"] for a in f["international"]], ["CUN"])
        self.assertTrue(all(a["kind"] == "explore_rt" and not a["alt"] for a in f["anywhere"]))  # round trips only

    def test_old_unchecked_layover_and_one_way_alerts_hidden(self):
        con = sqlite3.connect(self.home / "data" / "flightdeals.db")
        old = "✈ Miami, United States: $58 — 36% below average\nMSP → Miami, United States, round trip\nFrontier, 1 stop(s)\nTap to open in Google Flights."
        ok = "✈ Denver, United States: $39 — 53% below average\nMSP → Denver, United States, round trip\nFrontier, nonstop\nTap to open in Google Flights."
        ow = "✈ Charleston, United States: $99 — 34% below average\nMSP → Charleston, United States, one way\nSun Country, nonstop\nTap to open in Google Flights."
        oj = "✈ Open jaw Amsterdam (AMS) → Stockholm (ARN): $672 — 46% below a round trip\nMSP → Amsterdam\nTap to open in Google Flights."
        con.executemany("INSERT INTO alerts VALUES (?,?,?,?,1)", [("MIA|explore_rt|2027-02-23|2027-03-01", 58, "2026-11-30T23:17:01", old),
                                                                  ("DEN|explore_rt|2027-01-09|2027-01-15", 39, "2026-11-30T23:15:12", ok),
                                                                  ("CHS|explore_ow|2027-04-11|None", 99, "2026-11-30T23:15:13", ow),
                                                                  ("oj|AMS>ARN|2027-04-12|2027-04-21", 672, "2026-11-30T23:15:14", oj)])
        con.commit()
        con.close()
        try:
            self.script("--page")
            titles = [a["title"] for a in json.loads((self.home / "www" / "deals.json").read_text())["alerts"]]
            self.assertTrue(any("Denver" in x for x in titles))
            self.assertTrue(any("Open jaw" in x for x in titles))
            self.assertFalse(any("Miami" in x for x in titles))  # layover never checked
            self.assertFalse(any("Charleston" in x for x in titles))  # one way
            self.assertEqual(self.db("SELECT COUNT(*) FROM alerts WHERE key LIKE 'MIA|%'"), [(1,)])  # kept, only hidden
        finally:
            con = sqlite3.connect(self.home / "data" / "flightdeals.db")
            con.execute("DELETE FROM alerts WHERE ts LIKE '2026-11-30%'")
            con.commit()
            con.close()
            self.script("--page")

    def test_open_jaw_check(self):
        multi = [json.loads(p) for (p,) in self.db("SELECT params FROM searches WHERE engine='google_flights'") if json.loads(p).get("type") == 3]
        self.assertEqual(len(multi), 1)  # no deal yet (no usual price), so no return-city lookup
        legs = json.loads(multi[0]["multi_city_json"])
        into, back = legs[0]["arrival_id"].split(","), legs[1]["departure_id"].split(",")
        self.assertEqual(legs[0]["departure_id"], "MSP")
        self.assertEqual(into, ["AMS", "CDG", "LHR", "DUB", "KEF"])  # 1st check: first half of the list
        self.assertEqual(back, ["FCO", "CPH", "FRA", "MUC", "MAD"])
        self.assertEqual(legs[1]["arrival_id"], "MSP")
        out, ret = dt.date.fromisoformat(legs[0]["date"]), dt.date.fromisoformat(legs[1]["date"])
        self.assertEqual((out.weekday(), (ret - out).days), (4, 9))  # Friday, 9 days
        self.assertGreaterEqual((out - NOW.date()).days, 21)
        self.assertGreater(out, dt.date(2027, 1, 3))  # Christmas weeks skipped
        oj = self.feed["open_jaw"]
        # one search priced all 5 'into' cities; results into the return-half cities are ignored (not an open jaw)
        self.assertEqual([(o["into_code"], o["price"]) for o in oj], [("AMS", 610), ("CDG", 620), ("LHR", 630), ("DUB", 640), ("KEF", 650)])
        self.assertEqual((oj[0]["into"], oj[0]["back"], len(oj[0]["back_options"])), ("Amsterdam", None, 5))
        self.assertTrue(oj[0]["link"].startswith("https://www.google.com/travel/flights?tfs="))

    def test_open_jaw_split_rotation(self):
        code = "import json, flightdeals as F; print(json.dumps([F.ojs_plan(n) for n in range(60)]))"
        r = subprocess.run([sys.executable, "-c", code], cwd=SERVER, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        plans = json.loads(r.stdout.strip().splitlines()[-1])
        pairs = set()
        for into, back, out, ret in plans:
            self.assertEqual((len(into), len(back)), (5, 5))
            self.assertEqual(set(into) | set(back), set(plans[0][0]) | set(plans[0][1]))  # all 10 cities every time
            self.assertFalse(set(into) & set(back))  # never overlapping -> always a real open jaw
            pairs |= {(a, b) for a in into for b in back}
        self.assertEqual(plans[1][0], plans[0][1])  # the next check flies into the other half
        for into, back, out, ret in plans:  # never a trip touching Dec 20 - Jan 3 (test "today" is Dec 1)
            self.assertTrue(ret < "2026-12-20" or out > "2027-01-03", (out, ret))
        self.assertEqual(plans[0][2], "2027-01-08")  # Dec 25 and Jan 1 skipped
        self.assertEqual(len(pairs), 90)  # within 60 checks every into/home-from pair of the 10 cities is covered

    def test_open_jaw_rotation_and_deal_alert(self):
        # copy of the install, the next day, with 5 earlier Rome prices at ~$1,000 (from 2 checks)
        home = self.tmp / "home2"
        shutil.copytree(self.home, home)
        con = sqlite3.connect(home / "data" / "flightdeals.db")
        con.executemany("INSERT INTO obs VALUES (?,?,?,?,?,?,?,?,?)",
                        [(f"2026-11-{20 + i % 2}T07:00", "ojscan", "FCO>*", "Rome", "oj1", f"2027-03-0{i + 1}", "2027-03-14", 1000 + i, "{}")
                         for i in range(5)]  # 2 earlier checks -> today is the 4th check (odd: the other half)
                        + [("2026-11-21T07:00", "ojscan", "FCO>*", "Rome", "oj1", "2026-12-25", "2027-01-03", 400 + i, "{}") for i in range(6)])
        con.commit()
        con.close()
        env = {**self.env, "FLIGHTDEALS_HOME": str(home), "FLIGHTDEALS_NOW": (NOW + dt.timedelta(days=1)).isoformat()}
        r = subprocess.run([sys.executable, str(SERVER / "flightdeals.py"), "--no-alerts"], env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        con = sqlite3.connect(home / "data" / "flightdeals.db")
        multi = [json.loads(p) for (p,) in con.execute("SELECT params FROM searches WHERE engine='google_flights' AND ts>=?", (NOW.date().isoformat(),))
                 if json.loads(p).get("type") == 3]
        legs = json.loads(multi[-2]["multi_city_json"])
        self.assertEqual(legs[0]["arrival_id"], "FCO,CPH,FRA,MUC,MAD")  # rotated to the other half
        self.assertEqual(legs[1]["departure_id"], "AMS,CDG,LHR,DUB,KEF")
        self.assertEqual(multi[-1].get("departure_token"), "tok")  # Rome deal -> 1 more search for the return city
        alert = con.execute("SELECT key, text FROM alerts WHERE key LIKE 'oj|%'").fetchone()
        row = con.execute("SELECT route, json_extract(meta, '$.back') FROM obs WHERE scope='ojscan' AND run>=? AND route LIKE 'FCO>%'",
                          ((NOW + dt.timedelta(days=1)).date().isoformat(),)).fetchone()
        n_alerts = con.execute("SELECT COUNT(*) FROM alerts WHERE key LIKE 'oj|%'").fetchone()[0]
        con.close()
        self.assertEqual(n_alerts, 1)  # Copenhagen, Frankfurt... have no usual price yet: no alert for them
        self.assertTrue(alert[0].startswith("oj|FCO>AMS|"))
        self.assertEqual(row, ("FCO>AMS", "AMS"))  # the stored check now names the return city too
        self.assertIn("home from Amsterdam", alert[1])
        self.assertIn("one ticket", alert[1])
        self.assertIn("usually about $1002 into Rome", alert[1])

    def test_old_any_stops_prices_are_ignored(self):
        # a New York price saved before the nonstop rule (no nonstop flag), cheaper than anything: never shown
        con = sqlite3.connect(self.home / "data" / "flightdeals.db")
        con.execute("INSERT INTO obs VALUES ('2026-12-01T08:00','focus','/m/02_286','New York (JFK/LGA/EWR)','rt7','2027-01-21','2027-01-28',9,'{}')")
        con.commit()
        con.close()
        try:
            self.script("--page")
            feed = json.loads((self.home / "www" / "deals.json").read_text())
            out = next(x for x in feed["focus"] if x["kind"] == "rt7")
            self.assertEqual(out["price"], 70)
        finally:
            con = sqlite3.connect(self.home / "data" / "flightdeals.db")
            con.execute("DELETE FROM obs WHERE price=9")
            con.commit()
            con.close()
            self.script("--page")

    def test_page_only_is_free_and_idempotent(self):
        before = self.db("SELECT COUNT(*) FROM searches")[0][0]
        self.script("--page")
        self.assertEqual(self.db("SELECT COUNT(*) FROM searches")[0][0], before)
        self.assertTrue((self.home / "www" / "table.html").read_text().startswith("<!doctype html>"))


if __name__ == "__main__":
    unittest.main()
