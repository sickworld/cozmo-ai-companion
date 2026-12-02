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

from .audio_input import OverflowGuard, input_device, input_stream
from .voice import NoSpeechDetected

MODEL = Path(__file__).resolve().parent.parent / ".models" / "vosk-model-small-de-0.15"
WAKE = re.compile(r"\b(?:hallo|hey)\s+(?:cozmo|cosmo|kosmo|kosmos|cosmos)\b", re.IGNORECASE)


class IdleTick(Exception):
    """Return control periodically for local status checks."""


class ExplorationStopped(Exception):
    """The stop word was heard while exploration was waiting."""


class PickupDetected(Exception):
    """The SDK reported that Cozmo was picked up."""


class PersonDetected(Exception):
    """Cozmo saw a face while waiting for the wake phrase."""


def strip_wake(text):
    text = WAKE.sub("", text, count=1).lstrip(" ,.!?;:-")
    return text if text.strip(" ,.!?;:-") else ""


class MicrophoneActivity:
    """Log coarse input health without storing ambient words or audio."""

    def __init__(self, clock=None, interval=15):
        self.clock = clock or time.monotonic
        self.interval = interval
        self.started = self.clock()
        self.peak = 0.0
        self.recognized = False

    def observe(self, block, recognized):
        samples = array("h")
        samples.frombytes(block)
        if sys.byteorder != "little":
            samples.byteswap()
        rms = math.sqrt(sum(x * x for x in samples) / max(1, len(samples)))
        self.peak = max(self.peak, rms)
        self.recognized = self.recognized or recognized
        now = self.clock()
        if now - self.started >= self.interval:
            text = "ja" if self.recognized else "nein"
            print(f"Mikrofon: Hörphasen aktiv; Signalspitze {self.peak:.0f}, lokale Textfragmente erkannt: {text}.", flush=True)
            self.started = now
            self.peak = 0.0
            self.recognized = False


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
        self.activity = MicrophoneActivity()
        try:
            device = sounddevice.query_devices(input_device(sounddevice), kind="input")
            print(f"Mikrofon: {device['name']}", flush=True)
        except Exception:
            # The stream provides the actual error if the selected device is unavailable.
            pass

    def listen(self, seconds, on_wake=None, idle_seconds=None, stop_exploration=False, on_idle_check=None):
        rate = 16000
        block_size = rate // 10
        threshold = int(os.environ.get("COSMOBOT_MIC_THRESHOLD", "140"))
        if not 1 <= threshold <= 32767:
            raise RuntimeError("COSMOBOT_MIC_THRESHOLD muss zwischen 1 und 32767 liegen.")
        recognizer = self.vosk.KaldiRecognizer(self.model, rate)
        if not hasattr(self, "activity"):
            self.activity = MicrophoneActivity()
        preroll = deque(maxlen=30)
        captured = None
        wake_only_likely = False
        post_wake_speech_blocks = 0
        silent = 0
        started = time.monotonic()
        overflows = OverflowGuard()
        with input_stream(self.sounddevice, rate, block_size) as stream:
            while True:
                data, overflow = stream.read(block_size)
                if overflow:
                    if captured is not None:
                        print("Mikrofonaufnahme unterbrochen. Bitte das Aktivierungswort und die Frage wiederholen.", file=sys.stderr, flush=True)
                        raise NoSpeechDetected("Mikrofonaufnahme unterbrochen.")
                    overflows.record()
                    # Do not join audio or recognition state across a missing block.
                    preroll.clear()
                    recognizer = self.vosk.KaldiRecognizer(self.model, rate)
                block = bytes(data)
                if captured is None:
                    if idle_seconds is not None and time.monotonic() - started >= idle_seconds:
                        if on_idle_check:
                            on_idle_check()
                        raise IdleTick()
                    preroll.append(block)
                    finished = recognizer.AcceptWaveform(block)
                    result = json.loads(recognizer.Result() if finished else recognizer.PartialResult())
                    recognized = result.get("text" if finished else "partial", "")
                    self.activity.observe(block, bool(recognized))
                    if stop_exploration and re.search(r"\b(?:stopp|stop)\b", recognized, re.IGNORECASE):
                        raise ExplorationStopped()
                    if WAKE.search(recognized):
                        captured = list(preroll)
                        wake_only_likely = not bool(strip_wake(recognized))
                        print("Aktiviert – ich höre zu …", flush=True)
                        if on_wake:
                            on_wake()
                    elif on_idle_check:
                        on_idle_check()
                    continue
                captured.append(block)
                samples = array("h")
                samples.frombytes(block)
                if sys.byteorder != "little":
                    samples.byteswap()
                rms = math.sqrt(sum(x * x for x in samples) / max(1, len(samples)))
                if rms >= threshold:
                    post_wake_speech_blocks += 1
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
        # This hint only controls an early acknowledgement. The complete audio
        # is still transcribed, so a missed local word cannot discard a command.
        recording.wake_only_likely = wake_only_likely and post_wake_speech_blocks <= 4
        return recording

    def listen_for_stop(self, stop_event, on_stop):
        """Detect the spoken stop word locally while Cozmo is talking."""
        rate = 16000
        block_size = rate // 10
        grammar = json.dumps(["stopp", "stop", "[unk]"], ensure_ascii=False)
        recognizer = self.vosk.KaldiRecognizer(self.model, rate, grammar)
        consecutive_matches = 0
        with input_stream(self.sounddevice, rate, block_size) as stream:
            print("Unterbrechung: Mikrofon aktiv; ich lausche auf 'Stopp'.", flush=True)
            while not stop_event.is_set():
                data, overflow = stream.read(block_size)
                if overflow:
                    raise RuntimeError("Mikrofonaufnahme überlastet.")
                finished = recognizer.AcceptWaveform(bytes(data))
                result = json.loads(recognizer.Result() if finished else recognizer.PartialResult())
                words = result.get("text" if finished else "partial", "").split()
                consecutive_matches = consecutive_matches + 1 if words in (["stopp"], ["stop"]) else 0
                if consecutive_matches and (finished or consecutive_matches >= 2):
                    print("Unterbrechung: 'Stopp' erkannt.", flush=True)
                    on_stop()
                    return

    def listen_for_exploration_interrupt(self, stop_event, on_interrupt):
        """Interrupt an autonomous action for the stop or wake word."""
        rate = 16000
        block_size = rate // 10
        recognizer = self.vosk.KaldiRecognizer(self.model, rate)
        # A separate, restricted decoder is better able to spot a short stop
        # word over Cozmo's speech. The general decoder still recognizes wake
        # phrases, including pronunciations that are absent from the model's
        # restricted-grammar vocabulary. Both consume the same microphone.
        stop_grammar = json.dumps(["stopp", "stop", "[unk]"], ensure_ascii=False)
        stop_recognizer = self.vosk.KaldiRecognizer(self.model, rate, stop_grammar)
        last_reason = None
        consecutive = 0
        stop_consecutive = 0
        with input_stream(self.sounddevice, rate, block_size) as stream:
            print("Unterbrechung: Mikrofon aktiv; ich lausche auf 'Stopp' und 'Hallo Cozmo'.", flush=True)
            while not stop_event.is_set():
                data, overflow = stream.read(block_size)
                if overflow:
                    raise RuntimeError("Mikrofonaufnahme überlastet.")
                block = bytes(data)
                finished = recognizer.AcceptWaveform(block)
                result = json.loads(recognizer.Result() if finished else recognizer.PartialResult())
                text = result.get("text" if finished else "partial", "")
                stop_finished = stop_recognizer.AcceptWaveform(block)
                stop_result = json.loads(stop_recognizer.Result() if stop_finished else stop_recognizer.PartialResult())
                stop_text = stop_result.get("text" if stop_finished else "partial", "")
                stop_match = bool(re.search(r"\b(?:stopp|stop)\b", stop_text, re.IGNORECASE))
                stop_consecutive = stop_consecutive + 1 if stop_match else 0
                reason = "stop" if re.search(r"\b(?:stopp|stop)\b", text, re.IGNORECASE) else ("wake" if WAKE.search(text) else None)
                consecutive = consecutive + 1 if reason and reason == last_reason else (1 if reason else 0)
                last_reason = reason
                if stop_match and (stop_finished or stop_consecutive >= 2):
                    reason = "stop"
                elif not reason or not (finished or consecutive >= 2):
                    continue
                if reason:
                    print("Unterbrechung: " + ("'Stopp'" if reason == "stop" else "Aktivierungswort") + " erkannt.", flush=True)
                    on_interrupt(reason)
                    return
