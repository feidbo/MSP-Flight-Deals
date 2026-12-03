// Run: node --test app/src/test/js/
const test = require("node:test");
const assert = require("node:assert/strict");
const A = require("../../main/assets/app.js");

test("dates and money", () => {
  assert.equal(A.dates("2027-01-19", "2027-01-26"), "Jan 19–26");
  assert.equal(A.dates("2027-01-29", "2027-02-03"), "Jan 29–Feb 3");
  assert.equal(A.dates("2027-03-04"), "Mar 4");
  assert.equal(A.dates(null), "");
  assert.equal(A.money(1041), "$1,041");
  assert.equal(A.money(null), "–");
  assert.equal(A.longDate("2027-01-17"), "Sun Jan 17");
  assert.equal(A.addDays("2027-02-27", 2), "2027-03-01");
  assert.equal(A.daysBetween("2027-01-17", "2027-01-26"), 9);
});

test("escaping", () => {
  assert.equal(A.esc(`<img src=x onerror="a">&'`), "&lt;img src=x onerror=&quot;a&quot;&gt;&amp;&#39;");
  assert.equal(A.esc(null), "");
});

test("levels match the server thresholds", () => {
  assert.equal(A.level(null).cls, "new");
  assert.equal(A.level(0.33).cls, "deal");
  assert.equal(A.level(0.2).cls, "good");
  assert.equal(A.level(0).cls, "normal");
  assert.equal(A.level(-0.2).cls, "high");
  assert.equal(A.pctText(0.234), "23% below usual");
  assert.equal(A.pctText(-0.1), "10% above usual");
});

test("staleness and ago", () => {
  const now = Date.parse("2026-12-03T12:00:00Z");
  assert.equal(A.isStale({updated: "2026-12-01T07:00:00Z", stale_after_hours: 36}, now), true);
  assert.equal(A.isStale({updated: "2026-12-03T07:00:00Z", stale_after_hours: 36}, now), false);
  assert.equal(A.isStale(null, now), false);
  assert.equal(A.ago("2026-12-03T11:30:00Z", now), "30 min ago");
  assert.equal(A.ago("2026-11-30T12:00:00Z", now), "3 days ago");
});

test("trip names", () => {
  assert.equal(A.tripName({kind: "rtx"}), "Round trip, 7–12 days");
  assert.equal(A.tripName({kind: "rt9"}), "Round trip, 9 days");
  assert.equal(A.tripName({kind: "ow_back", direction: "to_home"}, "MSP"), "One way home to MSP");
  assert.equal(A.tripName({kind: "explore_ow"}), "One way");
  assert.equal(A.tripName({kind: "explore_rt"}), "Round trip");
});

test("google flights links are search-result links, byte-identical to Google's own", () => {
  const tfs = l => new URL(l).searchParams.get("tfs");
  // tfs values copied from search_metadata.google_flights_url of real SerpApi google_flights searches
  assert.equal(tfs(A.gfLink("MSP", "AVL", "2027-05-31")), "CBwQAhoeEgoyMDI3LTA1LTMxagcIARIDTVNQcgcIARIDQVZMQAFIAXABmAEC");
  assert.equal(tfs(A.gfLink("MSP", "/m/02_286", "2027-01-21", "2027-02-02")),
    "CBwQAhokEgoyMDI3LTAxLTIxagcIARIDTVNQcg0IAxIJL20vMDJfMjg2GiQSCjIwMjctMDItMDJqDQgDEgkvbS8wMl8yODZyBwgBEgNNU1BAAUgBcAGYAQE");
  // nonstop: the server's link for the same trip (checked in a browser: opens results with "Nonstop" applied)
  assert.equal(tfs(A.gfLink("MSP", "/m/02_286", "2027-01-19", null, true)), "CBwQAhomEgoyMDI3LTAxLTE5KABqBwgBEgNNU1ByDQgDEgkvbS8wMl8yODZAAUgBcAGYAQI");
  assert.match(A.gfLink("MSP", "AVL", "2027-05-31"), /^https:\/\/www\.google\.com\/travel\/flights\?tfs=/);
  const nyc = {ids: {from: "MSP", to: "/m/02_286"}, nonstop: true, city: "New York"};
  assert.equal(A.tripLink(nyc, "2027-01-19"), A.gfLink("MSP", "/m/02_286", "2027-01-19", undefined, true));
  assert.match(A.tripLink({city: "Paris", q: {from: "MSP", to: "Paris"}}, "2027-01-19", "2027-01-28"), /2027-01-28/);  // old feed
});

test("open jaw names and share text", () => {
  const o = {openjaw: true, into: "Amsterdam", back: null, back_options: ["Paris", "London", "Rome"], price: 610, out: "2027-01-08", ret: "2027-01-17", drop: 0.4, link: "https://www.google.com/travel/flights?tfs=x"};
  assert.equal(A.ojName(o), "Into Amsterdam");
  assert.equal(A.ojName({...o, back: "Rome"}), "Amsterdam → Rome");
  const t = A.shareText({...o, back: "Rome"}, "MSP");
  assert.match(t, /Open jaw MSP → Amsterdam, home from Rome: \$610 one ticket/);
  assert.match(t, /40% below usual/);
});

test("calendar decoding, months and heat buckets", () => {
  const cal = {start: "2027-01-30", price: [100, null, 300, 400, 500], nights: [9, null, 9, 9, 9], drop: [0.4, null, 0, -0.1, -0.3]};
  const days = A.calendarDays(cal);
  assert.equal(days.length, 4);
  assert.deepEqual(days[0], {date: "2027-01-30", price: 100, nights: 9, ret: "2027-02-08", drop: 0.4});
  assert.deepEqual(A.byMonth(days).map(m => [m.key, m.days.length]), [["2027-01", 1], ["2027-02", 3]]);
  const b = A.heatBuckets([100, 200, 300, 400, 500]);
  assert.equal(b(100), 1);
  assert.equal(b(500), 5);
  assert.equal(b(null), 0);
  assert.equal(A.heatBuckets([])(5), 0);
  assert.deepEqual(A.calendarDays(null), []);
});

test("sparkline", () => {
  assert.equal(A.sparkPoints([["a", 1]]), "");
  const pts = A.sparkPoints([["a", 10], ["b", 20], ["c", 10]], 120, 32, 3).split(" ");
  assert.equal(pts.length, 3);
  assert.equal(pts[1], "60.0,3.0");  // highest price at the top
});

const rows = [
  {city: "Denver", country: "United States", code: "DEN", kind: "explore_rt", out: "2027-01-07", price: 50, score: 66},
  {city: "Cancún", country: "Mexico", code: "CUN", kind: "explore_ow", out: "2027-02-07", price: 300, score: 80},
  {city: "Austin", country: "United States", code: "AUS", kind: "explore_ow", out: "2027-01-13", price: 74, score: null},
];

test("explore filters and sorts", () => {
  const f = o => A.exploreList(rows, {q: "", trip: "all", month: "", sort: "score", region: "all", ...o}).map(r => r.code);
  assert.deepEqual(f({}), ["CUN", "DEN", "AUS"]);
  assert.deepEqual(f({sort: "price"}), ["DEN", "AUS", "CUN"]);
  assert.deepEqual(f({sort: "date"}), ["DEN", "AUS", "CUN"]);
  assert.deepEqual(f({region: "abroad"}), ["CUN"]);
  assert.deepEqual(f({region: "us", trip: "ow"}), ["AUS"]);
  assert.deepEqual(f({month: "2027-02"}), ["CUN"]);
  assert.deepEqual(f({q: "mex"}), ["CUN"]);
  assert.deepEqual(f({q: " den "}), ["DEN"]);
  assert.deepEqual(f({q: "zzz"}), []);
});

test("destinations dedupe, spotlight and city groups", () => {
  const feed = {
    anywhere: rows, international: [rows[1]],
    focus: [
      {city: "New York", kind: "ow_out", direction: "from_home", score: 66},
      {city: "New York", kind: "rtx", direction: "from_home", score: 52},
      {city: "New York", kind: "ow_back", direction: "to_home", score: 99},
      {city: "Paris", kind: "rt9", direction: "from_home", score: 28, mistake: false},
    ],
  };
  assert.equal(A.allDestinations(feed).length, 3);
  const sp = A.spotlight(feed);
  assert.equal(sp.o.code, "CUN");  // 80 beats NYC one way 66; the one-way-home leg (99) is not a trip on its own
  const g = A.cityGroups(feed);
  assert.deepEqual(g.map(x => x.city), ["New York", "Paris"]);
  assert.equal(g[0].hero.kind, "rtx");  // round trip preferred as the card's headline
  assert.equal(g[0].others.length, 2);
  feed.focus[0].mistake = true; feed.focus[0].score = 75;
  assert.equal(A.spotlight(feed).o.kind, "ow_out");  // mistake fares get a boost
  assert.equal(A.spotlight({}), null);
});

test("share text and setup link", () => {
  const t = A.shareText({city: "Cancún", country: "Mexico", price: 300, out: "2027-02-07", ret: "2027-02-13", drop: 0.35, link: "https://x"}, "MSP");
  assert.equal(t, "✈️ MSP → Cancún, Mexico: $300 round trip Feb 7–13 (35% below usual)\nhttps://x");
  assert.equal(A.setupLink("https://a.b/c d/deals.json"), "mspdeals://feed?url=https%3A%2F%2Fa.b%2Fc%20d%2Fdeals.json");
});

test("only http(s) links are allowed", () => {
  assert.equal(A.safeUrl("https://www.google.com/travel"), "https://www.google.com/travel");
  assert.equal(A.safeUrl(" http://x "), "http://x");
  assert.equal(A.safeUrl("javascript:alert(1)"), "");
  assert.equal(A.safeUrl("JaVaScRiPt:alert(1)"), "");
  assert.equal(A.safeUrl("data:text/html,x"), "");
  assert.equal(A.safeUrl(null), "");
});
