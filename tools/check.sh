#!/bin/sh
# Everything that can be checked without a phone or SerpApi searches.
set -eu
cd "$(dirname "$0")/.."
python3 -m py_compile server/flightdeals.py server/dealscore.py
python3 -m unittest discover -s server/tests -q
node --check app/src/main/assets/app.js
node --test app/src/test/js/app.test.js >/dev/null && echo "js tests OK"
