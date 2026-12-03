# MSP Flight Deals ✈️

A small, fun Android app + home-screen widget that shows cheap flights from Minneapolis–St. Paul (MSP):

* **Today**: the best deal right now, then **Paris** and **New York** cards: cheapest dates, how far below the usual price
  *for that time of year* they are, a Book / Watch / Wait hint, the price trend and Google's own verdict when known
* **Calendar**: every departure day for the next 6 months, colour-coded cheap → pricey; tap a day to open it in Google Flights
* **Cheapest long weekends** in New York (Thu/Fri → Sun/Mon)
* **Explore**: the top destinations anywhere from MSP (USA and abroad), searchable and sortable, one line per place
* **Alerts**: a notification when a fare is 33%+ below normal, rated "low" by Google, and confirmed by a live price check;
  ⚡ marks possible mistake fares
* **Widget** (4×2): best Paris price, best New York price and the best deal anywhere, colour-coded (green = 🔥 deal)
* **Share** any deal; the same screens also work as a web page (iPhone, desktop)

Tap any deal to open it in Google Flights, where you book. No Google Play services, no trackers, no ads; works on GrapheneOS.

## Install

1. Download the latest `MSP-Flight-Deals-*.apk` from [Releases](../../releases) on your phone.
2. Open it and allow your browser to install apps when Android asks.
3. Tap the setup link you were given (`mspdeals://feed?url=…`, also on the web page under **More**), or open
   **MSP Flight Deals** → **More**, enter the feed address you were given, tap **Save & refresh**.
4. Add the widget: long-press the home screen → **Widgets** → **MSP Flight Deals** → drag it onto the screen.

## How it works

The app only displays data; it doesn't search for flights itself. A server runs `server/flightdeals.py` once a day.
That script uses [SerpApi](https://serpapi.com) (Google Flights data) and writes a `deals.json` feed. The app downloads that feed about every hour.
The feed is not public; ask whoever runs the server for the address.

* `app/` — Android app (Java, no third-party libraries). The screen is a local page (`app/src/main/assets/app.html` +
  `app.js`), which the server also publishes as its web page; the widget, hourly refresh and notifications are native.
* `server/flightdeals.py` — the deal finder (Python 3, standard library only); `server/dealscore.py` — the deal maths
  (seasonal median baseline, deal score, trend, book/wait hint, weekends); `server/config.example.json`.
* `tools/check.sh` runs all tests; `tools/deploy.sh` backs up and deploys to the server folder.

Deal maths in one paragraph: each date is compared with the **median** price of departures within ±3 weeks of it
(same route and trip type, last 30 days of prices), so January is judged against January, not against Christmas.
Explore destinations are compared with their own median over earlier scans.

## Test

```
sh tools/check.sh      # Python unit + end-to-end tests (canned SerpApi answers, no searches spent), JS unit tests
```

## Build

Requires JDK 17 and the Android SDK (platform 35, build-tools 35).

```
./gradlew assembleRelease -PkeystoreProps=/path/to/keystore.properties   # signed
./gradlew assembleDebug                                                 # debug build
```

`keystore.properties` contains `storeFile`, `storePassword`, `keyAlias`, `keyPassword` (PKCS12 keystore). Never commit it.

## License

GPL-3.0, see [LICENSE](LICENSE).
