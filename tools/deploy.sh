#!/bin/sh
# Deploy this checkout to the live server folder. Backs up first, spends no SerpApi searches.
#   sh tools/deploy.sh            (run from the repo, as the user that owns /srv/apps/flightdeals)
# Undo: copy the files from the printed backup folder back (see IMPROVEMENTS.md).
set -eu
REPO=$(cd "$(dirname "$0")/.." && pwd)
LIVE=${FLIGHTDEALS_HOME:-/srv/apps/flightdeals}
STAMP=$(date +%Y%m%d-%H%M%S)
BK="$LIVE/backup-$STAMP"

echo "1/5 checks"
sh "$REPO/tools/check.sh"

echo "2/5 backup -> $BK"
mkdir -p "$BK"
cp -p "$LIVE/flightdeals.py" "$LIVE/config.json" "$BK/"
[ -f "$LIVE/dealscore.py" ] && cp -p "$LIVE/dealscore.py" "$BK/"
[ -f "$LIVE/www/index.html" ] && cp -p "$LIVE/www/index.html" "$BK/index.html"
sqlite3 "$LIVE/data/flightdeals.db" ".backup '$BK/flightdeals.db'"

echo "3/5 server code"
install -m 775 "$REPO/server/flightdeals.py" "$LIVE/flightdeals.py"
install -m 664 "$REPO/server/dealscore.py" "$LIVE/dealscore.py"

echo "4/5 web app (same UI as the Android app)"
install -m 664 "$REPO/app/src/main/assets/app.html" "$LIVE/www/index.html"
install -m 664 "$REPO/app/src/main/assets/app.js" "$LIVE/www/app.js"
APK="$REPO/app/build/outputs/apk/release/app-release.apk"
if [ -f "$APK" ]; then
  VER=$(sed -n 's/.*versionName "\(.*\)".*/\1/p' "$REPO/app/build.gradle")
  [ -f "$LIVE/www/app/MSP-Flight-Deals-$VER.apk" ] || install -m 664 "$APK" "$LIVE/www/app/MSP-Flight-Deals-$VER.apk"
fi

echo "5/5 rebuild page + feed from stored prices (no searches)"
python3 "$LIVE/flightdeals.py" --page
echo "done. Backup: $BK"
