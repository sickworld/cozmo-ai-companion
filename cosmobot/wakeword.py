"""Local wake-word listening. Only audio after activation is sent for transcription."""

from array import array
from collections import deque
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import wave

MODEL = Path(__file__).resolve().parent.parent / ".models" / "vosk-model-small-de-0.15"
WAKE = re.compile(r"\b(?:hallo|hey)\s+(?:cozmo|cosmo|kosmo|kosmos|cosmos)\b", re.IGNORECASE)


class IdleTick(Exception):
    """Return control periodically for local status checks."""


def strip_wake(text):
    text = WAKE.sub("", text, count=1).lstrip(" ,.!?;:-")
    return text if text.strip(" ,.!?;:-") else ""


class WakeListener:
    def __init__(self):
        try:
            import sounddevice
            import vosk
        except ImportError as exc:
            raise RuntimeError("Aktivierungswort nicht eingerichtet. Einmal ./setup-wakeword.sh ausführen.") from exc
        if not MODEL.is_dir():
            raise RuntimeError("Sprachmodell fehlt. Einmal ./setup-wakeword.sh ausführen.")
        self.sounddevice = sounddevice
        vosk.SetLogLevel(-1)
        self.model = vosk.Model(str(MODEL))
        self.vosk = vosk

    def listen(self, seconds, on_wake=None, idle_seconds=None):
        rate = 16000
        block_size = rate // 10
        threshold = int(os.environ.get("COSMOBOT_MIC_THRESHOLD", "140"))
        if not 1 <= threshold <= 32767:
            raise RuntimeError("COSMOBOT_MIC_THRESHOLD muss zwischen 1 und 32767 liegen.")
        recognizer = self.vosk.KaldiRecognizer(self.model, rate)
        preroll = deque(maxlen=30)
        captured = None
        silent = 0
        started = time.monotonic()
        with self.sounddevice.RawInputStream(samplerate=rate, blocksize=block_size, channels=1, dtype="int16") as stream:
            while True:
                data, overflow = stream.read(block_size)
                if overflow:
                    raise RuntimeError("Mikrofonaufnahme überlastet. Bitte erneut starten.")
                block = bytes(data)
                if captured is None:
                    if idle_seconds is not None and time.monotonic() - started >= idle_seconds:
                        raise IdleTick()
                    preroll.append(block)
                    finished = recognizer.AcceptWaveform(block)
                    result = json.loads(recognizer.Result() if finished else recognizer.PartialResult())
                    if WAKE.search(result.get("text" if finished else "partial", "")):
                        captured = list(preroll)
                        print("Aktiviert – ich höre zu …", flush=True)
                        if on_wake:
                            on_wake()
                    continue
                captured.append(block)
                samples = array("h")
                samples.frombytes(block)
                if sys.byteorder != "little":
                    samples.byteswap()
                rms = math.sqrt(sum(x * x for x in samples) / max(1, len(samples)))
                silent = silent + 1 if rms < threshold else 0
                if silent >= 12 or len(captured) >= seconds * 10 + len(preroll):
                    break
        recording = io.BytesIO()
        recording.name = "aufnahme.wav"
        with wave.open(recording, "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(rate)
            output.writeframes(b"".join(captured))
        recording.seek(0)
        return recording

    def listen_for_stop(self, stop_event, on_stop):
        """Detect the spoken stop word locally while Cozmo is talking."""
        rate = 16000
        block_size = rate // 10
        grammar = json.dumps(["stopp", "stop", "[unk]"], ensure_ascii=False)
        recognizer = self.vosk.KaldiRecognizer(self.model, rate, grammar)
        consecutive_matches = 0
        with self.sounddevice.RawInputStream(samplerate=rate, blocksize=block_size, channels=1, dtype="int16") as stream:
            while not stop_event.is_set():
                data, overflow = stream.read(block_size)
                if overflow:
                    raise RuntimeError("Mikrofonaufnahme überlastet.")
                finished = recognizer.AcceptWaveform(bytes(data))
                result = json.loads(recognizer.Result() if finished else recognizer.PartialResult())
                words = result.get("text" if finished else "partial", "").split()
                consecutive_matches = consecutive_matches + 1 if words in (["stopp"], ["stop"]) else 0
                if consecutive_matches and (finished or consecutive_matches >= 2):
                    on_stop()
                    return
