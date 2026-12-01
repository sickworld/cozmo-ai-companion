#!/bin/sh
cd "$(dirname "$0")" || exit 1
exec .venv/bin/python -m cosmobot --ki openai --roboter cozmo --eingabe sprache --dauer 12
