#!/bin/sh
cd "$(dirname "$0")" || exit 1
. ./select-microphone.sh
exec .venv/bin/python -m cosmobot --ki openai --roboter sdk --eingabe aktivierung --dauer 12
