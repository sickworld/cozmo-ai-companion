"""Push-to-talk recording and transcription using the Mac microphone."""

import io
import math
import os
import sys
import wave
from array import array
from collections import deque

from .audio_input import OverflowGuard, input_stream


class NoSpeechDetected(RuntimeError):
    pass


def record_wav(seconds, sounddevice, sample_rate=16000, wait_seconds=None, on_ready=None):
    # Read short blocks and stop after a pause, while respecting the maximum duration.
    block_size = sample_rate // 10
    blocks = []
    heard_speech = False
    silent_blocks = 0
    speech_blocks = 0
    peak_rms = 0
    recent_activity = deque(maxlen=3)
    threshold = int(os.environ.get("COSMOBOT_MIC_THRESHOLD", "140"))
    if not 1 <= threshold <= 32767:
        raise RuntimeError("COSMOBOT_MIC_THRESHOLD muss zwischen 1 und 32767 liegen.")
    overflows = OverflowGuard()
    with input_stream(sounddevice, sample_rate, block_size) as stream:
        if on_ready:
            on_ready()
        max_blocks = math.ceil((seconds + (wait_seconds or 0)) * 10)
        for index in range(max_blocks):
            data, overflowed = stream.read(block_size)
            if overflowed:
                if heard_speech:
                    print("Mikrofonaufnahme unterbrochen. Bitte wiederholen.", file=sys.stderr, flush=True)
                    raise NoSpeechDetected("Mikrofonaufnahme unterbrochen.")
                overflows.record()
                blocks.clear()
                recent_activity.clear()
            block = bytes(data)
            blocks.append(block)
            samples = array("h")
            samples.frombytes(block)
            if sys.byteorder != "little":
                samples.byteswap()
            rms = math.sqrt(sum(sample * sample for sample in samples) / max(1, len(samples)))
            peak_rms = max(peak_rms, rms)
            recent_activity.append(rms >= threshold)
            if not heard_speech and sum(recent_activity) >= 2:
                heard_speech = True
            if heard_speech:
                silent_blocks = 0 if rms >= threshold else silent_blocks + 1
                if silent_blocks >= 12:
                    break
            if heard_speech:
                speech_blocks += 1
                if wait_seconds is not None and speech_blocks >= math.ceil(seconds * 10):
                    break
            elif wait_seconds is not None and index + 1 >= math.ceil(wait_seconds * 10):
                break
    if os.environ.get("COSMOBOT_MIC_DEBUG") == "1":
        print(f"Mikrofon: Spitzenpegel {peak_rms:.0f}, Schwelle {threshold}, Sprache {'erkannt' if heard_speech else 'nicht erkannt'}.", flush=True)
    if not heard_speech:
        raise NoSpeechDetected("Keine Sprache erkannt. Bitte Mikrofon und Eingangspegel prüfen.")
    result = io.BytesIO()
    result.name = "aufnahme.wav"
    with wave.open(result, "wb") as recording:
        recording.setnchannels(1)
        recording.setsampwidth(2)
        recording.setframerate(sample_rate)
        recording.writeframes(b"".join(blocks))
    result.seek(0)
    return result


def transcribe(client, seconds, announce=True, wait_seconds=None):
    try:
        import sounddevice
    except ImportError as exc:
        raise RuntimeError("Das Paket sounddevice fehlt. Installiere die Projektabhängigkeiten.") from exc
    if announce:
        print(f"Ich höre zu (höchstens {seconds} Sekunden) …")
    on_ready = (lambda: print("Ich höre jetzt zu …", flush=True)) if wait_seconds is not None else None
    with record_wav(seconds, sounddevice, wait_seconds=wait_seconds, on_ready=on_ready) as recording:
        if wait_seconds is not None:
            print("Aufnahme beendet. Sprache wird erkannt …", flush=True)
        return transcribe_recording(client, recording)


def transcribe_recording(client, recording):
    result = client.audio.transcriptions.create(model="gpt-transcribe", file=recording, language="de")
    return result.text.strip()
