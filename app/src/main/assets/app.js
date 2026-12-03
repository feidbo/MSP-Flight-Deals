/* MSP Flight Deals UI: shared by the Android app (WebView + "App" bridge) and the web page (fetches deals.json).
   Pure helpers are exported at the bottom for `node --test` (app/src/test/js/). */
"use strict";

// ---------------------------------------------------------------- pure helpers
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const MONTH_LONG = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const WD = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const money = p => p == null || isNaN(p) ? "–" : "$" + Math.round(p).toLocaleString("en-US");
const parseDate = s => { const [y, m, d] = s.split("-").map(Number); return new Date(Date.UTC(y, m - 1, d)); };
const iso = d => d.toISOString().slice(0, 10);
const addDays = (s, n) => { const d = parseDate(s); d.setUTCDate(d.getUTCDate() + n); return iso(d); };
const daysBetween = (a, b) => Math.round((parseDate(b) - parseDate(a)) / 86400000);

function dates(a, b) {
  if (!a) return "";
  const [, m1, d1] = a.split("-").map(Number);
  if (!b) return `${MON[m1 - 1]} ${d1}`;
  const [, m2, d2] = b.split("-").map(Number);
  return `${MON[m1 - 1]} ${d1}–${m1 === m2 ? d2 : MON[m2 - 1] + " " + d2}`;
}

function longDate(s) {
  const d = parseDate(s);
  return `${WD[d.getUTCDay()]} ${MON[d.getUTCMonth()]} ${d.getUTCDate()}`;
}

function ago(isoTs, now = Date.now()) {
  const t = Date.parse(isoTs); if (isNaN(t)) return "";
  const m = Math.round((now - t) / 60000);
  if (m < 2) return "just now"; if (m < 60) return m + " min ago";
  const h = Math.round(m / 60); return h < 36 ? h + " h ago" : Math.round(h / 24) + " days ago";
}

function isStale(feed, now = Date.now()) {
  if (!feed || !feed.updated) return false;
  const t = Date.parse(feed.updated);
  return !isNaN(t) && now - t > (feed.stale_after_hours || 36) * 3600000;
}

/** Verdict for a discount (fraction below usual). Same thresholds as the server's dealscore.label. */
function level(drop, thr = 0.33) {
  if (drop == null) return {cls: "new", text: "New", icon: "✨"};
  if (drop >= thr) return {cls: "deal", text: "Deal", icon: "🔥"};
  if (drop >= 0.15) return {cls: "good", text: "Good price", icon: "👍"};
  if (drop >= -0.05) return {cls: "normal", text: "Typical", icon: "•"};
  return {cls: "high", text: "Pricey", icon: "↑"};
}

const pctText = d => d == null ? "no history yet" : d >= 0 ? `${Math.round(d * 100)}% below usual` : `${Math.round(-d * 100)}% above usual`;
const isRT = k => !!k && (k.startsWith("rt") || k.endsWith("_rt"));

function tripName(o, home = "MSP") {
  if (o.kind === "rtx") return "Round trip, 7–12 days";
  if (o.kind && /^rt\d+$/.test(o.kind)) return `Round trip, ${o.kind.slice(2)} days`;
  if (o.direction === "to_home" || o.kind === "ow_back") return `One way home to ${home}`;
  if (o.kind === "ow_out") return `One way from ${home}`;
  return isRT(o.kind) ? "Round trip" : "One way";
}

/** Only http(s) links may be opened or rendered (the feed is data from a server, never trusted as code). */
const safeUrl = u => typeof u === "string" && /^https?:\/\//i.test(u.trim()) ? u.trim() : "";

/** Google Flights SEARCH RESULTS link for exact dates: the same "tfs" encoding as the server's gf_link (and Google's
 * own result URLs). from/to: airport code(s) "MSP" / "JFK,LGA" or a Google place id "/m/02_286". nonstop adds Google's
 * "Nonstop only" filter (domestic prices are searched nonstop-only, so the page matches the price). */
function gfLink(from, to, out, ret, nonstop = false, currency = "USD") {
  const enc = new TextEncoder();
  const varint = n => { const b = []; do { let x = n & 0x7f; n >>>= 7; if (n) x |= 0x80; b.push(x); } while (n); return b; };
  const fld = (f, v) => typeof v === "number" ? [...varint(f << 3), ...varint(v)]
    : (v = typeof v === "string" ? [...enc.encode(v)] : v, [...varint(f << 3 | 2), ...varint(v.length), ...v]);
  const places = (f, p) => p.startsWith("/") ? fld(f, [...fld(1, 3), ...fld(2, p)])
    : p.split(",").flatMap(c => fld(f, [...fld(1, 1), ...fld(2, c.trim())]));
  const leg = (d, a, b) => fld(3, [...fld(2, d), ...(nonstop ? fld(5, 0) : []), ...places(13, a), ...places(14, b)]);
  const bytes = [...fld(1, 28), ...fld(2, 2), ...leg(out, from, to), ...(ret ? leg(ret, to, from) : []),
    ...fld(8, 1), ...fld(9, 1), ...fld(14, 1), ...fld(19, ret ? 1 : 2)];
  const tfs = btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  return "https://www.google.com/travel/flights?" + new URLSearchParams({tfs, tfu: "EgIIAQ", curr: currency, hl: "en", gl: "us"}).toString();
}

/** Search link for another date of a focus trip. Older feeds without ids: Google's text search for those dates. */
function tripLink(o, out, ret) {
  if (o.ids) return gfLink(o.ids.from, o.ids.to, out, ret, !!o.nonstop);
  const q = `Flights from ${o.q ? o.q.from : "MSP"} to ${o.q ? o.q.to : o.city} on ${out}` + (ret ? ` through ${ret}` : " one way");
  return "https://www.google.com/travel/flights?" + new URLSearchParams({q, hl: "en"}).toString();
}

/** Calendar blob -> [{date, price, nights, ret, drop}] (only days with a price). */
function calendarDays(cal) {
  if (!cal || !cal.price) return [];
  const out = [];
  cal.price.forEach((p, i) => {
    if (p == null) return;
    const date = addDays(cal.start, i);
    const nights = cal.nights ? cal.nights[i] : null;
    out.push({date, price: p, nights, ret: nights != null ? addDays(date, nights) : null, drop: cal.drop ? cal.drop[i] : null});
  });
  return out;
}

/** Heat bucket 1 (cheapest fifth) .. 5 (priciest fifth) for each price. */
function heatBuckets(prices) {
  const s = prices.filter(p => p != null).slice().sort((a, b) => a - b);
  if (!s.length) return () => 0;
  const q = f => s[Math.floor(f * (s.length - 1))];
  const cuts = [q(0.2), q(0.4), q(0.6), q(0.8)];
  return p => p == null ? 0 : 1 + cuts.filter(c => p > c).length;
}

/** Months covered by a list of days, in order: [{key: "2027-01", year, month, days: [...]}]. */
function byMonth(days) {
  const m = new Map();
  for (const d of days) {
    const k = d.date.slice(0, 7);
    if (!m.has(k)) m.set(k, {key: k, year: +k.slice(0, 4), month: +k.slice(5, 7) - 1, days: []});
    m.get(k).days.push(d);
  }
  return [...m.values()];
}

/** SVG polyline points for a sparkline of [[label, price], ...]. */
function sparkPoints(series, w = 120, h = 32, pad = 3) {
  const ys = (series || []).map(s => s[1]).filter(v => v != null);
  if (ys.length < 2) return "";
  const lo = Math.min(...ys), hi = Math.max(...ys), span = hi - lo || 1;
  return ys.map((y, i) => `${(pad + i * (w - 2 * pad) / (ys.length - 1)).toFixed(1)},${(h - pad - (y - lo) * (h - 2 * pad) / span).toFixed(1)}`).join(" ");
}

/** Filter + sort an Explore list. opts: {q, trip: all|rt|ow, month: "" | "2027-01", sort: score|price|date, region: all|us|abroad} */
function exploreList(rows, opts) {
  const q = (opts.q || "").trim().toLowerCase();
  let list = rows.filter(o => {
    if (opts.region === "us" && o.country !== "United States") return false;
    if (opts.region === "abroad" && o.country === "United States") return false;
    if (opts.trip === "rt" && !isRT(o.kind)) return false;
    if (opts.trip === "ow" && isRT(o.kind)) return false;
    if (opts.month && !(o.out || "").startsWith(opts.month)) return false;
    if (q && !`${o.city} ${o.country} ${o.code}`.toLowerCase().includes(q)) return false;
    return true;
  });
  const by = {
    score: (a, b) => (b.score ?? -1) - (a.score ?? -1) || a.price - b.price,
    price: (a, b) => a.price - b.price,
    date: (a, b) => (a.out || "").localeCompare(b.out || "") || a.price - b.price,
  }[opts.sort] || ((a, b) => 0);
  return list.slice().sort(by);
}

/** Merge anywhere + international (deduped by airport code). */
function allDestinations(feed) {
  const seen = new Set(), out = [];
  for (const o of [...(feed.anywhere || []), ...(feed.international || [])]) {
    if (seen.has(o.code)) continue;
    seen.add(o.code); out.push(o);
  }
  return out;
}

/** The single best thing to show first: highest deal score among focus routes and Explore destinations. */
function spotlight(feed) {
  const cands = [];
  for (const o of feed.focus || []) if (o.score != null && o.direction !== "to_home") cands.push({type: "focus", o, score: o.score + (o.mistake ? 10 : 0)});
  for (const o of allDestinations(feed)) if (o.score != null) cands.push({type: "explore", o, score: o.score});
  cands.sort((a, b) => b.score - a.score);
  return cands[0] || null;
}

/** City cards: entries grouped by city; the hero is the best-scoring round trip (falls back to anything). */
function cityGroups(feed) {
  const groups = [];
  const byCity = new Map();
  for (const o of feed.focus || []) {
    if (!byCity.has(o.city)) { byCity.set(o.city, []); groups.push(o.city); }
    byCity.get(o.city).push(o);
  }
  return groups.map(city => {
    const list = byCity.get(city).slice();
    const rank = o => (isRT(o.kind) ? 1000 : 0) + (o.score ?? -1);
    list.sort((a, b) => rank(b) - rank(a));
    return {city, hero: list[0], others: list.slice(1)};
  });
}

/** mspdeals://feed?url=... link that configures the Android app in one tap. */
function setupLink(feedUrl) {
  return "mspdeals://feed?url=" + encodeURIComponent(feedUrl);
}

/** Open-jaw trip -> "Amsterdam → Rome", or "Into Amsterdam" while the return city is not known yet. */
function ojName(o) {
  return o.back ? `${o.into} → ${o.back}` : `Into ${o.into}`;
}

function shareText(o, home = "MSP") {
  if (o.openjaw) {
    const pct = o.drop != null && o.drop > 0 ? ` (${Math.round(o.drop * 100)}% below usual)` : "";
    return `✈️ Open jaw ${home} → ${o.into}, home from ${o.back || "another city"}: ${money(o.price)} one ticket ${dates(o.out, o.ret)}${pct}\n${o.link || ""}`.trim();
  }
  const where = o.city + (o.country && o.country !== "United States" ? `, ${o.country}` : "");
  const trip = o.ret ? `round trip ${dates(o.out, o.ret)}` : `one way ${dates(o.out)}`;
  const pct = o.drop != null && o.drop > 0 ? ` (${Math.round(o.drop * 100)}% below usual)` : "";
  return `✈️ ${home} → ${where}: ${money(o.price)} ${trip}${pct}\n${o.link || ""}`.trim();
}

if (typeof module !== "undefined") {
  module.exports = {safeUrl, esc, money, dates, longDate, ago, isStale, level, pctText, isRT, tripName, gfLink, tripLink, calendarDays, heatBuckets,
    byMonth, sparkPoints, exploreList, allDestinations, spotlight, cityGroups, setupLink, shareText, addDays, daysBetween, ojName};
}

// ---------------------------------------------------------------- UI (browser only)
if (typeof document !== "undefined") (function () {
  const $ = s => document.querySelector(s);
  const $$ = s => [...document.querySelectorAll(s)];
  const hasApp = typeof App !== "undefined";
  const web = !hasApp;
  let feed = null, offline = false, loading = true, loadError = "";

  const store = {
    get(k, d) { try { const v = localStorage.getItem("mspdeals." + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("mspdeals." + k, JSON.stringify(v)); } catch (e) { /* storage off */ } },
  };
  const ui = Object.assign({tab: "today", city: null, calKind: null, region: "all", trip: "all", sort: "score", month: "", q: ""}, store.get("ui", {}));
  const save = () => { const {q, ...keep} = ui; store.set("ui", keep); };

  const CITY = {DEN: "🏔️", SLC: "🏔️", BZN: "🏔️", JAC: "🏔️", MSY: "🎷", LAX: "🌴", SAN: "🌴", MIA: "🏖️", FLL: "🏖️", TPA: "🏖️", RSW: "🏖️", MCO: "🎢", LAS: "🎰",
    SEA: "☕", PDX: "🌲", EUG: "🌲", ATL: "🍑", AUS: "🎸", BNA: "🎸", MEM: "🎸", PHX: "🌵", TUS: "🌵", CHS: "🌳", SAV: "🌳", SFO: "🌉", BOS: "🦞", PIT: "🌉",
    ORD: "🌭", MDW: "🌭", JFK: "🗽", LGA: "🗽", EWR: "🗽", HNL: "🌺", OGG: "🌺", KOA: "🌺", ANC: "🐻", SAT: "🤠", DFW: "🤠", IAH: "🤠", HOU: "🤠",
    DCA: "🏛️", IAD: "🏛️", PHL: "🔔", AVL: "⛰️", CLT: "🏁", DTW: "🚗"};
  const COUNTRY = {France: "🇫🇷", Mexico: "🇲🇽", Canada: "🇨🇦", Iceland: "🇮🇸", Norway: "🇳🇴", Sweden: "🇸🇪", Denmark: "🇩🇰", Finland: "🇫🇮", Netherlands: "🇳🇱",
    "United Kingdom": "🇬🇧", Ireland: "🇮🇪", Spain: "🇪🇸", Portugal: "🇵🇹", Italy: "🇮🇹", Germany: "🇩🇪", Switzerland: "🇨🇭", Austria: "🇦🇹", Belgium: "🇧🇪",
    Greece: "🇬🇷", Japan: "🇯🇵", "South Korea": "🇰🇷", Thailand: "🇹🇭", Bahamas: "🇧🇸", Jamaica: "🇯🇲", "Costa Rica": "🇨🇷", "Dominican Republic": "🇩🇴",
    "Puerto Rico": "🇵🇷", Aruba: "🇦🇼", Colombia: "🇨🇴", Peru: "🇵🇪", Brazil: "🇧🇷", Argentina: "🇦🇷", Belize: "🇧🇿", Guatemala: "🇬🇹", "United States": "🇺🇸"};
  const FOCUS_EMO = {Paris: "🇫🇷", "New York": "🗽"};
  const emo = (code, country) => CITY[code] || COUNTRY[country] || "✈️";
  const thr = () => (feed && feed.threshold) || 0.33;
  const home = () => (feed && feed.home) || "MSP";
  const badge = d => { const l = level(d, thr()); return `<span class="badge ${l.cls}">${l.icon} ${l.text}</span>`; };

  // registry of things the detail sheet can open (avoids stuffing JSON into attributes)
  let reg = [];
  const ref = o => { reg.push(o); return reg.length - 1; };

  // ------------------------------------------------------------ data
  function readApp() {
    try { const raw = App.data(); return raw ? JSON.parse(raw) : null; } catch (e) { return null; }
  }

  async function load(force) {
    if (hasApp) {
      feed = readApp();
      loading = false;
      loadError = feed ? "" : (App.lastError() || "");
      render();
      if (force) App.refresh();
      return;
    }
    loading = !feed; render();
    try {
      const r = await fetch("deals.json", {cache: "no-cache"});
      if (!r.ok) throw new Error(r.status === 401 ? "This feed needs a password" : r.status === 404 ? "No deals published here yet" : r.status === 429 ? "Too many refreshes; wait a minute" : `Server answered HTTP ${r.status}`);
      const f = await r.json();
      if (!f.focus) throw new Error("That isn't a deals feed");
      feed = f; offline = false; loadError = "";
      store.set("feed", f);
      if (force) toast("✅ Up to date");
    } catch (e) {
      const saved = store.get("feed", null);
      if (saved) { feed = saved; offline = true; } else loadError = e.message || "Couldn't load deals";
      if (force) toast("⚠️ " + (e.message || "Couldn't load deals"));
    }
    loading = false; $("#hdr").classList.remove("busy"); render();
  }

  window.onRefreshed = err => {   // called by the Android app after a refresh
    $("#hdr").classList.remove("busy");
    feed = readApp(); loadError = feed ? "" : err; render();
    toast(err ? "⚠️ " + err : "✅ Up to date");
  };

  function refresh() {
    $("#hdr").classList.add("busy");
    if (hasApp) App.refresh(); else load(true);
  }

  // ------------------------------------------------------------ pieces
  function meter(drop) {
    const scale = 0.6, w = Math.max(0, Math.min(1, (drop || 0) / scale)) * 100;
    const cls = drop == null ? "" : drop >= thr() ? "deal" : drop < 0 ? "high" : "";
    return `<div class="meter ${cls}" aria-hidden="true"><i style="width:${drop < 0 ? 100 : w}%"></i><b style="left:${thr() / scale * 100}%"></b></div>`;
  }

  function spark(series, label) {
    const pts = (series || []).length >= 3 ? sparkPoints(series) : "";
    if (!pts) return "";
    return `<svg class="spark" viewBox="0 0 120 32" role="img" aria-label="${esc(label)}"><polyline points="${pts}"/></svg>`;
  }

  const ADV = {book: ["✅", "Book"], watch: ["👀", "Watch"], wait: ["⏳", "Wait"]};
  function adviceChip(a) {
    if (!a) return "";
    const [i, t] = ADV[a.code] || ["", a.code];
    return `<div class="advice ${esc(a.code)}"><b>${i} ${t}</b><span>${esc(a.text)}</span></div>`;
  }

  function trendLine(o) {
    const t = o.trend || {};
    const bits = [];
    if (o.prev && o.prev.price !== o.price) {
      const diff = o.price - o.prev.price;
      bits.push(`<span class="${diff < 0 ? "down" : "up"}">${diff < 0 ? "▼" : "▲"} ${money(Math.abs(diff))} since ${esc(dates(o.prev.run.slice(0, 10)))}</span>`);
    }
    if (t.dir) bits.push({rising: "Prices rising", falling: "Prices falling", flat: "Prices steady"}[t.dir] + (t.weekly ? ` (${t.weekly > 0 ? "+" : ""}${Math.round(t.weekly * 100)}%/wk)` : ""));
    if (!bits.length && t.series && t.series.length < 3) bits.push("Trend after a few more days of prices");
    return bits.join(" · ");
  }

  function googleLine(g) {
    if (!g) return "";
    const typ = g.typical ? ` · typically ${money(g.typical[0])}–${money(g.typical[1])}` : "";
    return `<div class="google">Google says <b>${esc(g.level || "?")}</b>${typ} <span class="sub">(checked ${esc(ago(g.checked))})</span></div>`;
  }

  function item(o, rank) {
    const l = level(o.drop, thr());
    const stops = o.stops == null ? "" : o.stops === 0 ? " · nonstop" : ` · ${o.stops} stop${o.stops > 1 ? "s" : ""}`;
    const alt = (o.alt || [])[0];
    const where = esc(o.city) + (o.country && o.country !== "United States" ? `<span class="country">, ${esc(o.country)}</span>` : "");
    return `<button class="item" data-ref="${ref(o)}" aria-label="${esc(`${o.city}: ${money(o.price)} ${isRT(o.kind) ? "round trip" : "one way"} ${dates(o.out, o.ret)}, ${pctText(o.drop)}`)}">
      ${rank ? `<span class="rank">${rank}</span>` : ""}<span class="emo" aria-hidden="true">${emo(o.code, o.country)}</span>
      <span class="mid"><span class="name">${where}</span>
      <span class="d">${isRT(o.kind) ? "Round trip" : "One way"} · ${esc(dates(o.out, o.ret))}${esc(o.airline ? " · " + o.airline : "")}${stops}</span>
      ${alt ? `<span class="d alt">${isRT(alt.kind) ? "Round trip" : "One way"} ${money(alt.price)}</span>` : ""}</span>
      <span class="right"><span class="p">${money(o.price)}</span><span class="badge ${l.cls}">${o.drop == null ? "New" : o.drop >= 0 ? Math.round(o.drop * 100) + "% off" : "+" + Math.round(-o.drop * 100) + "%"}</span></span></button>`;
  }

  function ojItem(o) {
    const l = level(o.drop, thr());
    const x = {...o, city: o.into, kind: "oj1", openjaw: true};
    return `<button class="item" data-ref="${ref(x)}" aria-label="${esc(`Open jaw ${ojName(o)}: ${money(o.price)} ${dates(o.out, o.ret)}, ${pctText(o.drop)}`)}">
      <span class="emo" aria-hidden="true">🔀</span>
      <span class="mid"><span class="name">${esc(ojName(o))}</span>
      <span class="d">One ticket · ${esc(dates(o.out, o.ret))}${esc(o.airlines && o.airlines.length ? " · " + o.airlines.join(", ") : "")}</span>
      ${o.back ? "" : `<span class="d alt">Home from 1 of ${(o.back_options || []).length} cities</span>`}</span>
      <span class="right"><span class="p">${money(o.price)}</span><span class="badge ${l.cls}">${o.drop == null ? "New" : o.drop >= 0 ? Math.round(o.drop * 100) + "% off" : "+" + Math.round(-o.drop * 100) + "%"}</span></span></button>`;
  }

  function cityCard(g) {
    const o = g.hero;
    return `<article class="hero ${o.label === "deal" ? "is-deal" : ""}">
      ${o.mistake ? `<div class="mistake" role="note">⚡ Possible mistake fare: unusually far below normal. These often vanish within hours; book refundable or within 24 h free-cancel rules.</div>` : ""}
      <button class="hero-main" data-ref="${ref(o)}" aria-label="${esc(`${g.city}: ${money(o.price)}, ${tripName(o, home())}, ${dates(o.out, o.ret)}, ${pctText(o.drop)}`)}">
        <span class="top"><span class="emo" aria-hidden="true">${FOCUS_EMO[g.city] || "✈️"}</span>
          <span><span class="city">${esc(g.city)}</span>${badge(o.drop)}</span>
          <span class="price">${money(o.price)}</span></span>
        <span class="what">${esc(tripName(o, home()))} · ${esc(dates(o.out, o.ret))}</span>
        ${meter(o.drop)}
        <span class="row"><span>${esc(pctText(o.drop))}</span><span>usually ${money(o.typical ?? o.avg)}</span></span>
      </button>
      ${adviceChip(o.advice)}
      ${googleLine(o.google)}
      <div class="trend">${spark(o.trend && o.trend.series, `Cheapest ${g.city} price over time`)}<span>${trendLine(o)}</span></div>
      ${o.value ? `<button class="chip" data-ref="${ref({...o, ...o.value, prev: null})}"><span class="t">Best value vs. its season<br><span class="sub">${esc(dates(o.value.out, o.value.ret))} · ${esc(pctText(o.value.drop))}</span></span><span class="p">${money(o.value.price)}</span></button>` : ""}
      ${g.others.length ? `<div class="chips">${g.others.map(x => `<button class="chip" data-ref="${ref(x)}">
        <span class="t">${esc(tripName(x, home()))}<br><span class="sub">${esc(dates(x.out, x.ret))} · ${esc(pctText(x.drop))}</span></span>
        <span class="p">${money(x.price)}</span></button>`).join("")}</div>` : ""}
      <button class="btn wide" data-cal="${esc(g.city)}">📅 See every date</button>
    </article>`;
  }

  function weekendCard(w) {
    const l = level(w.drop, thr());
    return `<button class="wk" data-ref="${ref({...w, kind: w.kind || "rtx", direction: "from_home", weekend: true})}" aria-label="${esc(`${w.city} ${w.pattern} ${dates(w.out, w.ret)}: ${money(w.price)}`)}">
      <span class="wk-p">${money(w.price)}</span><span class="wk-d">${esc(w.pattern)}</span><span class="wk-dates">${esc(dates(w.out, w.ret))}</span>
      ${w.drop != null && w.drop >= 0.1 ? `<span class="badge ${l.cls}">${Math.round(w.drop * 100)}% off</span>` : ""}</button>`;
  }

  // ------------------------------------------------------------ tabs
  function renderToday() {
    const el = $("#t-today");
    const groups = cityGroups(feed);
    const sp = spotlight(feed);
    let h = "";
    if (sp && sp.score >= 50) {
      const o = sp.o, name = sp.type === "focus" ? o.city : o.city + (o.country && o.country !== "United States" ? ", " + o.country : "");
      h += `<button class="spot" data-ref="${ref(o)}"><span class="spot-k">⭐ Best deal right now</span>
        <span class="spot-row"><span class="spot-name">${sp.type === "focus" ? FOCUS_EMO[o.city] || "✈️" : emo(o.code, o.country)} ${esc(name)}</span><span class="spot-p">${money(o.price)}</span></span>
        <span class="spot-s">${esc(sp.type === "focus" ? tripName(o, home()) : isRT(o.kind) ? "Round trip" : "One way")} · ${esc(dates(o.out, o.ret))} · ${esc(pctText(o.drop))}</span></button>`;
    }
    h += `<div class="cards">${groups.map(cityCard).join("")}</div>`;
    const wk = feed.weekends || [];
    if (wk.length) {
      h += `<h2>🗽 Cheapest long weekends in ${esc(wk[0].city)}</h2><p class="sub pad">${wk[0].legs ? "Two one-way tickets" : "Round-trip tickets"}, priced from the daily calendars. Tap one to check it.</p>
        <div class="wks">${wk.map(weekendCard).join("")}</div>`;
    }
    const oj = feed.open_jaw || [];
    if (oj.length) {
      h += `<h2>🔀 Open jaw: into one city, home from another</h2><p class="sub pad">One ticket, ${oj[0].ret ? daysBetween(oj[0].out, oj[0].ret) : 9} days. 5 cities checked each day (the other 5 the next day); getting between the two cities is up to you.</p>
        <div class="tops">${oj.slice(0, 5).map(ojItem).join("")}</div>`;
    }
    const top = allDestinations(feed).sort((a, b) => (b.score ?? -1) - (a.score ?? -1)).slice(0, 3);
    if (top.length) {
      h += `<h2>🏆 Top deals anywhere</h2><div class="tops">` + top.map((o, i) => item(o, i + 1)).join("") + `</div>` +
        `<p class="center"><button class="btn" data-goto="explore">See all ${allDestinations(feed).length} destinations →</button></p>`;
    }
    el.innerHTML = h;
  }

  function renderCalendar() {
    const el = $("#t-cal");
    const groups = cityGroups(feed);
    if (!groups.length) { el.innerHTML = `<div class="empty">No calendars yet.</div>`; return; }
    if (!groups.find(g => g.city === ui.city)) ui.city = groups[0].city;
    const g = groups.find(x => x.city === ui.city);
    const entries = [g.hero, ...g.others].filter(o => o.calendar);
    let cur = entries.find(o => o.kind === ui.calKind) || entries[0];
    if (!cur) { el.innerHTML = `<div class="empty">No calendar for ${esc(ui.city)} yet.</div>`; return; }
    ui.calKind = cur.kind;
    const days = calendarDays(cur.calendar);
    const bucket = heatBuckets(days.map(d => d.price));
    const cheapest = Math.min(...days.map(d => d.price));
    let h = `<div class="seg" role="tablist" aria-label="City">${groups.map(x => `<button role="tab" aria-selected="${x.city === g.city}" data-city="${esc(x.city)}">${FOCUS_EMO[x.city] || "✈️"} ${esc(x.city)}</button>`).join("")}</div>`;
    if (entries.length > 1) h += `<div class="seg small" role="tablist" aria-label="Trip type">${entries.map(x => `<button role="tab" aria-selected="${x.kind === cur.kind}" data-kind="${esc(x.kind)}">${esc(tripName(x, home()))}</button>`).join("")}</div>`;
    h += `<p class="sub pad">Cheapest fare for each departure day${cur.kind === "rtx" ? " (best return 7–12 days later)" : isRT(cur.kind) ? `, ${cur.kind.slice(2)}-day trips` : ""}. Green = cheap for this route, red = expensive. Tap a day.</p>
      <div class="legend" aria-hidden="true"><span class="h1"></span><span class="h2"></span><span class="h3"></span><span class="h4"></span><span class="h5"></span><em>cheap → pricey</em></div>
      <div class="months">`;
    for (const m of byMonth(days)) {
      const first = new Date(Date.UTC(m.year, m.month, 1)).getUTCDay();
      const len = new Date(Date.UTC(m.year, m.month + 1, 0)).getUTCDate();
      const map = new Map(m.days.map(d => [d.date, d]));
      const min = Math.min(...m.days.map(d => d.price));
      h += `<section class="month"><h3>${MONTH_LONG[m.month]} ${m.year} <span class="sub">from ${money(min)}</span></h3><div class="grid" role="grid">
        ${WD.map(w => `<span class="wd" aria-hidden="true">${w[0]}</span>`).join("")}${"<span></span>".repeat(first)}`;
      for (let day = 1; day <= len; day++) {
        const date = `${m.key}-${String(day).padStart(2, "0")}`, d = map.get(date);
        if (!d) { h += `<span class="day none" aria-hidden="true">${day}</span>`; continue; }
        const o = {...cur, out: d.date, ret: d.ret, price: d.price, drop: d.drop, typical: d.drop != null ? d.price / (1 - d.drop) : null,
          link: tripLink(cur, d.date, d.ret), prev: null, value: null, advice: null, google: null, mistake: false};
        h += `<button class="day h${bucket(d.price)}${d.price === cheapest ? " best" : ""}" data-ref="${ref(o)}" aria-label="${esc(`${longDate(d.date)}: ${money(d.price)}${d.ret ? `, back ${longDate(d.ret)}` : ""}, ${pctText(d.drop)}`)}">
          <span class="dn">${day}</span><span class="dp">${Math.round(d.price)}</span></button>`;
      }
      h += `</div></section>`;
    }
    h += `</div>`;
    if (cur.months && cur.months.length) {
      h += `<h2>Cheapest by month</h2><div class="mlist">${cur.months.map(m => {
        const o = {...cur, out: m.out, ret: m.ret, price: m.price, drop: null, link: tripLink(cur, m.out, m.ret), prev: null, value: null, advice: null, google: null, mistake: false};
        return `<button class="mrow" data-ref="${ref(o)}"><span>${MONTH_LONG[+m.month.slice(5) - 1]}</span><span class="sub">${esc(dates(m.out, m.ret))}</span><b>${money(m.price)}</b></button>`;
      }).join("")}</div>`;
    }
    el.innerHTML = h;
  }

  function renderExplore() {
    const el = $("#explist");
    const rows = allDestinations(feed);
    // trip-type buttons only when the feed has one-way trips (the server sends round trips only by default)
    const hasOW = rows.some(o => !isRT(o.kind) || (o.alt || []).some(a => !isRT(a.kind)));
    $$("[data-trip], .trip-gap").forEach(b => { b.style.display = hasOW ? "" : "none"; });
    if (!hasOW && ui.trip !== "all") ui.trip = "all";
    const months = [...new Set(rows.map(o => (o.out || "").slice(0, 7)).filter(Boolean))].sort();
    $("#f-month").innerHTML = `<option value="">Any month</option>` + months.map(m => `<option value="${m}" ${ui.month === m ? "selected" : ""}>${MONTH_LONG[+m.slice(5) - 1]} ${m.slice(0, 4)}</option>`).join("");
    const list = exploreList(rows, ui);
    $("#f-count").textContent = `${list.length} of ${rows.length} destinations`;
    el.innerHTML = list.map((o, i) => item(o, i + 1)).join("") || (rows.length
      ? `<div class="empty"><div class="big">🔎</div>Nothing matches.<br><button class="btn" id="f-clear">Clear filters</button></div>`
      : `<div class="empty"><div class="big">🌎</div>No destinations yet. They appear after the next "anywhere" scan.</div>`);
  }

  function alertCard(a) {
    return `<button class="alert${a.expired ? " expired" : ""}" ${safeUrl(a.link) ? `data-link="${esc(safeUrl(a.link))}"` : ""}>
      <span class="ti">${esc(a.title.replace(/: \$[\d,]+.*$/, ""))}</span>
      <span class="al-row">${a.price ? `<span class="p">${money(a.price)}</span>` : ""}<span class="sub">${esc(a.out ? dates(a.out, a.ret) : "")} · ${esc(ago(a.ts))}</span></span>
      <span class="al-text">${esc(a.text)}</span></button>`;
  }

  function renderAlerts() {
    const el = $("#t-alerts");
    const a = feed.alerts || [], live = a.filter(x => !x.expired), old = a.filter(x => x.expired);
    el.innerHTML = `<h2>🔔 Alerts</h2><p class="sub pad">Sent when a fare is ${Math.round(thr() * 100)}%+ below usual, Google rates it "low", and a live check confirms the price.</p>` +
      (live.map(alertCard).join("") || `<div class="empty"><div class="big">🕊️</div>No current alerts. They appear when a fare drops ${Math.round(thr() * 100)}%+ below normal.</div>`) +
      (old.length ? `<details class="past"><summary>Past trips (${old.length})</summary>${old.map(alertCard).join("")}</details>` : "");
  }

  function renderSettings() {
    $("#app-settings").hidden = web;
    $("#web-settings").hidden = !web;
    if (web) {
      const url = new URL("deals.json", location.href).href;
      const apk = feed && feed.links && feed.links.apk;
      $("#web-settings").innerHTML = `<h2>📱 Android app</h2>
        <p class="small">The same deals with a home-screen widget and notifications.</p>
        ${apk ? `<p><a class="btn primary wide" href="${esc(apk)}">⬇️ Download the app (APK)</a></p>` : ""}
        <p><a class="btn wide" href="${esc(setupLink(url))}">⚙️ Already installed? Tap to connect it to this feed</a></p>
        <p class="small">Or paste this address into the app's settings: <code>${esc(url)}</code> <button class="btn" id="copy-url">Copy</button></p>
        ${feed && feed.links && feed.links.table ? `<h2>📋 All the numbers</h2><p><a class="btn wide" href="${esc(feed.links.table)}">Open the detailed table</a></p>` : ""}
        <h2>⌨️ Keyboard</h2><p class="small"><kbd>1</kbd>–<kbd>5</kbd> switch tabs · <kbd>/</kbd> search destinations · <kbd>r</kbd> refresh · <kbd>Esc</kbd> close</p>`;
    } else loadSettings();
  }

  function loadSettings() {
    const s = JSON.parse(App.settings());
    $("#s-url").value = s.url || ""; $("#s-user").value = s.user || "";
    $("#s-pass").placeholder = s.hasPass ? "•••••• (unchanged)" : "";
    $("#s-notify").checked = s.notify !== false;
    $("#s-info").textContent = `Version ${s.version || "?"}`;
  }

  function banner() {
    const b = $("#banner");
    let msg = "";
    if (feed && offline) msg = `📴 Offline: showing prices saved ${ago(feed.updated)}.`;
    else if (feed && isStale(feed)) msg = `⏰ These prices are from ${ago(feed.updated)}; the server may have stopped updating. Check live prices before booking.`;
    else if (feed && hasApp && App.lastError()) msg = `⚠️ ${App.lastError()}. Showing saved prices.`;
    b.textContent = msg; b.hidden = !msg;
    $("#updated").textContent = feed ? `Updated ${ago(feed.updated)} · from ${feed.home_name || home()}` : "";
  }

  function skeleton() {
    return `<div class="skel" aria-busy="true" aria-label="Loading deals"><div></div><div></div><div class="short"></div><div class="short"></div></div>`;
  }

  function emptyState() {
    const err = loadError || (hasApp ? App.lastError() : "");
    return `<div class="empty"><div class="big">🛫</div><p>${esc(err || "No deals loaded yet.")}</p>
      ${hasApp ? `<button class="btn primary" data-goto="set">Open settings</button>` : `<button class="btn primary" id="retry">Try again</button>`}</div>`;
  }

  function render() {
    reg = [];
    banner();
    const main = ["today", "cal", "alerts"];
    if (!feed) {
      const h = loading ? skeleton() : emptyState();
      main.forEach(t => { $("#t-" + t).innerHTML = h; });
      $("#explist").innerHTML = h; $("#f-count").textContent = "";
    } else {
      renderToday(); renderCalendar(); renderExplore(); renderAlerts();
    }
    renderSettings();
    show(ui.tab, true);
  }

  // ------------------------------------------------------------ detail sheet
  let lastFocus = null;
  function openSheet(o) {
    lastFocus = document.activeElement;
    const isFocus = !!o.q || o.weekend;
    const name = o.city + (o.country && o.country !== "United States" ? ", " + o.country : "");
    const route = o.openjaw ? `${home()} → ${o.into} … ${o.back || "another city"} → ${home()}`
      : o.direction === "to_home" ? `${name} → ${home()}` : `${home()} → ${name}`;
    const trip = o.openjaw ? "Open jaw, one ticket (multi-city)" : isFocus ? tripName(o, home()) : isRT(o.kind) ? "Round trip" : "One way";
    const nights = o.ret ? daysBetween(o.out, o.ret) : null;
    const rows = [
      ["Dates", `${longDate(o.out)}${o.ret ? ` → ${longDate(o.ret)} (${nights} night${nights === 1 ? "" : "s"})` : ""}`],
      ["Trip", trip + (o.weekend ? ` · ${o.pattern}` : "")],
      o.openjaw ? ["Home from", o.back || `The cheapest of: ${(o.back_options || []).join(", ")} (Google Flights shows which)`] : null,
      o.openjaw && o.summary ? ["Out", o.summary] : null,
      o.openjaw && o.back_summary ? ["Back", o.back_summary] : null,
      o.openjaw ? ["Note", "Getting between the two cities (train or a short flight) is up to you."] : null,
      o.legs ? ["Tickets", `Out ${money(o.legs[0])} + back ${money(o.legs[1])} (two one-way tickets)`] : null,
      ["Usually", (o.typical ?? o.avg) ? `${money(o.typical ?? o.avg)} · ${pctText(o.drop)}` : "Not enough history yet"],
      o.airline ? ["Airline", o.airline + (o.stops == null ? "" : o.stops === 0 ? " · nonstop" : ` · ${o.stops} stop${o.stops > 1 ? "s" : ""}`)] : null,
      o.duration ? ["Flight time", `${Math.floor(o.duration / 60)} h ${String(o.duration % 60).padStart(2, "0")} min`] : null,
      ...(o.alt || []).map(a => ["Also", `${isRT(a.kind) ? "Round trip" : "One way"} ${money(a.price)} · ${dates(a.out, a.ret)}`]),
      o.google ? ["Google", `${o.google.level || "?"}${o.google.typical ? ` · typically ${money(o.google.typical[0])}–${money(o.google.typical[1])}` : ""}`] : null,
      o.nonstop ? ["Stops", "Nonstop only: searched with Google's nonstop filter, so no layovers"]
        : o.domestic || o.weekend ? ["Note", `Live checks only accept layovers up to ${((feed.domestic_max_layover_min || 150) / 60)} h; this list price may include longer ones.`] : null,
    ].filter(Boolean);
    $("#sheet-body").innerHTML = `<p class="sheet-route">${esc(route)}</p><p class="sheet-price">${money(o.price)} ${badge(o.drop)}</p>
      ${o.mistake ? `<div class="mistake">⚡ Possible mistake fare: book fast, ideally refundable.</div>` : ""}
      ${o.advice ? adviceChip(o.advice) : ""}
      <dl>${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
      <p class="small">Prices change quickly. Google Flights shows the live price and where to book.</p>
      <div class="sheet-actions">${safeUrl(o.link) ? `<a class="btn primary" href="${esc(safeUrl(o.link))}" data-link="${esc(safeUrl(o.link))}" target="_blank" rel="noopener">Open in Google Flights ↗</a>` : ""}
      <button class="btn" id="share">Share</button></div>`;
    $("#share").onclick = () => share({...o, link: o.link});
    const sh = $("#sheet");
    sh.hidden = false; requestAnimationFrame(() => sh.classList.add("on"));
    $("#sheet-close").focus();
  }
  function closeSheet() {
    const sh = $("#sheet");
    sh.classList.remove("on"); setTimeout(() => { sh.hidden = true; }, 200);
    if (lastFocus) lastFocus.focus();
  }

  async function share(o) {
    const text = shareText(o, home());
    if (hasApp && App.share) { App.share(text); return; }
    if (navigator.share) { try { await navigator.share({text}); return; } catch (e) { if (e.name === "AbortError") return; } }
    try { await navigator.clipboard.writeText(text); toast("📋 Copied. Paste it anywhere."); } catch (e) { toast("Couldn't share on this device"); }
  }

  // ------------------------------------------------------------ navigation & events
  function show(t, quiet) {
    if (!$("#t-" + t)) t = "today";
    ui.tab = t; save();
    $$(".tab").forEach(x => { x.hidden = x.id !== "t-" + t; });
    $$("nav button").forEach(x => { const on = x.dataset.t === t; x.classList.toggle("on", on); if (on) x.setAttribute("aria-current", "page"); else x.removeAttribute("aria-current"); });
    if (!quiet) window.scrollTo(0, 0);
  }

  function open(url) {
    url = safeUrl(url);
    if (!url) return;
    if (hasApp) App.open(url); else window.open(url, "_blank", "noopener");
  }

  let toastT;
  function toast(msg) { const t = $("#toast"); t.textContent = msg; t.classList.add("on"); clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove("on"), 3000); }

  document.addEventListener("click", e => {
    const t = e.target;
    if (t.closest("#sheet-close") || t.id === "sheet") { closeSheet(); return; }
    const go = t.closest("[data-goto]"); if (go) { show(go.dataset.goto); return; }
    const nb = t.closest("nav button"); if (nb) { show(nb.dataset.t); return; }
    const cal = t.closest("[data-cal]"); if (cal) { ui.city = cal.dataset.cal; ui.calKind = null; renderCalendar(); show("cal"); return; }
    const c = t.closest("[data-city]"); if (c) { ui.city = c.dataset.city; ui.calKind = null; save(); renderCalendar(); return; }
    const k = t.closest("[data-kind]"); if (k) { ui.calKind = k.dataset.kind; save(); renderCalendar(); return; }
    const r = t.closest("[data-ref]"); if (r) { openSheet(reg[+r.dataset.ref]); return; }
    const l = t.closest("[data-link]"); if (l) { e.preventDefault(); open(l.dataset.link); return; }
    if (t.closest("#retry")) { load(true); return; }
    if (t.closest("#f-clear")) { Object.assign(ui, {q: "", trip: "all", month: "", region: "all"}); syncFilters(); renderExplore(); save(); return; }
    if (t.closest("#copy-url")) { navigator.clipboard.writeText(new URL("deals.json", location.href).href).then(() => toast("📋 Copied"), () => toast("Couldn't copy")); return; }
    const reg2 = t.closest("[data-region]"); if (reg2) { ui.region = reg2.dataset.region; syncFilters(); renderExplore(); save(); return; }
    const tr = t.closest("[data-trip]"); if (tr) { ui.trip = tr.dataset.trip; syncFilters(); renderExplore(); save(); return; }
  });

  function syncFilters() {
    $$("[data-region]").forEach(b => b.setAttribute("aria-pressed", b.dataset.region === ui.region));
    $$("[data-trip]").forEach(b => b.setAttribute("aria-pressed", b.dataset.trip === ui.trip));
    $("#f-q").value = ui.q || ""; $("#f-sort").value = ui.sort; $("#f-month").value = ui.month || "";
  }
  $("#f-q").addEventListener("input", e => { ui.q = e.target.value; renderExplore(); });
  $("#f-sort").addEventListener("change", e => { ui.sort = e.target.value; save(); renderExplore(); });
  $("#f-month").addEventListener("change", e => { ui.month = e.target.value; save(); renderExplore(); });
  $("#rf").onclick = refresh;

  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !$("#sheet").hidden) { closeSheet(); return; }
    if (e.target.matches("input, select, textarea") || e.ctrlKey || e.metaKey || e.altKey) return;
    const tabs = ["today", "cal", "explore", "alerts", "set"];
    if (/^[1-5]$/.test(e.key)) { show(tabs[+e.key - 1]); e.preventDefault(); }
    else if (e.key === "/") { show("explore"); $("#f-q").focus(); e.preventDefault(); }
    else if (e.key === "r") refresh();
  });

  if (hasApp) {
    $("#s-save").onclick = () => {
      const s = {url: $("#s-url").value.trim(), user: $("#s-user").value.trim(), notify: $("#s-notify").checked};
      if ($("#s-pass").value) s.pass = $("#s-pass").value;
      if (!s.user) s.pass = "";
      App.saveSettings(JSON.stringify(s));
      $("#s-pass").value = ""; loadSettings(); toast("Saved. Loading deals…"); refresh();
    };
    // pull to refresh
    let y0 = null;
    addEventListener("touchstart", e => { y0 = scrollY === 0 && $("#sheet").hidden ? e.touches[0].clientY : null; }, {passive: true});
    addEventListener("touchmove", e => { if (y0 == null) return; const d = e.touches[0].clientY - y0; $("#pull").style.height = Math.min(40, Math.max(0, d / 3)) + "px"; $("#pull").textContent = d > 110 ? "↻ Release to refresh" : "↓ Pull to refresh"; }, {passive: true});
    addEventListener("touchend", e => { if (y0 == null) return; const d = e.changedTouches[0].clientY - y0; $("#pull").style.height = 0; y0 = null; if (d > 110) refresh(); });
  }

  syncFilters();
  load(false);
  if (hasApp && !feed && !JSON.parse(App.settings()).url) show("set");
})();
