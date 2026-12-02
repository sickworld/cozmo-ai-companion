"""Shared microphone buffering and overflow diagnostics."""

from collections import deque
import os
import re
import sys
import time


# Give the recognizer time to process occasional slow blocks. Actual latency is
# chosen by the operating system and may differ from this request.
INPUT_LATENCY = 0.1


def input_device(sounddevice):
    """Use an explicitly selected input, otherwise prefer a built-in MacBook mic."""
    configured = os.environ.get("COSMOBOT_MIC_DEVICE", "").strip()
    if configured:
        if configured.casefold() == "system":
            return None
        return int(configured) if configured.isdecimal() else configured
    if not hasattr(sounddevice, "query_devices"):
        return None
    for index, device in enumerate(sounddevice.query_devices()):
        if device["max_input_channels"] and re.search(r"macbook.*(?:mikrofon|microphone)", device["name"], re.IGNORECASE):
            return index
    return None


def input_stream(sounddevice, sample_rate, block_size):
    settings = {"samplerate": sample_rate, "blocksize": block_size, "channels": 1,
                "dtype": "int16", "latency": INPUT_LATENCY}
    selected = input_device(sounddevice)
    if selected is not None:
        settings["device"] = selected
    return sounddevice.RawInputStream(**settings)


class OverflowGuard:
    def __init__(self):
        self.recent = deque()
        self.warned = False

    def record(self):
        now = time.monotonic()
        self.recent.append(now)
        while self.recent and now - self.recent[0] > 10:
            self.recent.popleft()
        if len(self.recent) >= 5:
            raise RuntimeError("Das Mikrofon verliert wiederholt Audiodaten. Bitte Eingabegerät und Systemauslastung prüfen und erneut starten.")
        if not self.warned:
            print("Mikrofon kurz überlastet; ich höre weiter zu. Ein Teil der Sprache könnte verloren gegangen sein.", file=sys.stderr, flush=True)
            self.warned = True
