# MSP Flight Deals ✈️

A small, fun Android app + home-screen widget that shows cheap flights from Minneapolis–St. Paul (MSP):

* **Paris** and **New York**: the cheapest dates in the next 6 months, and how far below the usual price they are
* **Top 20 anywhere**: the destinations furthest below their own 30-day average price
* **Alerts**: a notification when a fare is 33%+ below normal, rated "low" by Google, and confirmed by a live price check
* **Widget** (4×2): best Paris price, best New York price and the #1 deal anywhere, colour-coded (green = 🔥 deal)

Tap any deal to open it in Google Flights, where you book. No Google Play services, no trackers, no ads; works on GrapheneOS.

## Install

1. Download the latest `MSP-Flight-Deals-*.apk` from [Releases](../../releases) on your phone.
2. Open it and allow your browser to install apps when Android asks.
3. Open **MSP Flight Deals** → **Settings**, enter the feed address (and username/password) you were given, tap **Save & refresh**.
4. Add the widget: long-press the home screen → **Widgets** → **MSP Flight Deals** → drag it onto the screen.

## How it works

The app only displays data; it doesn't search for flights itself. A server runs `server/flightdeals.py` once a day.
That script uses [SerpApi](https://serpapi.com) (Google Flights data) and writes a `deals.json` feed. The app downloads that feed about every hour.
The feed is not public; ask whoever runs the server for the address.

* `app/` — Android app (Java, no third-party libraries). The screen is a local page (`app/src/main/assets/app.html`); the widget, hourly refresh and notifications are native.
* `server/` — the deal finder (Python 3, standard library only) and an example config.

## Build

Requires JDK 17 and the Android SDK (platform 35, build-tools 35).

```
./gradlew assembleRelease -PkeystoreProps=/path/to/keystore.properties   # signed
./gradlew assembleDebug                                                 # debug build
```

`keystore.properties` contains `storeFile`, `storePassword`, `keyAlias`, `keyPassword` (PKCS12 keystore). Never commit it.

## License

GPL-3.0, see [LICENSE](LICENSE).
