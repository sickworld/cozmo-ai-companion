#!/bin/sh
set -eu
cd "$(dirname "$0")"
.venv/bin/python -m pip install 'vosk==0.3.43'
mkdir -p .models
if [ ! -d .models/vosk-model-small-de-0.15 ]; then
    archive=$(mktemp "${TMPDIR:-/tmp}/cozmo-vosk.XXXXXX")
    trap 'rm -f "$archive"' EXIT HUP INT TERM
    curl -fL --retry 2 -o "$archive" https://alphacephei.com/vosk/models/vosk-model-small-de-0.15.zip
    unzip -q "$archive" -d .models
fi
echo 'Aktivierungswort eingerichtet. Starte Cozmo mit ./start.sh.'
