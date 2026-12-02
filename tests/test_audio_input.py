import io
import os
import struct
import unittest
import wave
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch

from cosmobot.audio_input import input_device
from cosmobot.voice import NoSpeechDetected, record_wav
from cosmobot.wakeword import WakeListener


SILENCE = b"\x00\x00" * 1600
OLD_AUDIO = struct.pack("<h", 100) * 1600
FRESH_AUDIO = struct.pack("<h", 200) * 1600
WAKE_AUDIO = struct.pack("<h", 2000) * 1600


class AudioStream:
    def __init__(self, blocks, **kwargs):
        self.blocks = iter(blocks)
        self.settings = kwargs

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, size):
        return next(self.blocks)


class Recognizer:
    def __init__(self):
        self.current = b""

    def AcceptWaveform(self, block):
        self.current = block
        return True

    def Result(self):
        return '{"text": "hallo cozmo"}' if self.current == WAKE_AUDIO else '{"text": ""}'


class AudioOverflowTests(unittest.TestCase):
    def make_listener(self, blocks):
        recognizers = []
        settings = []

        def make_recognizer(*args):
            recognizers.append(Recognizer())
            return recognizers[-1]

        def make_stream(**kwargs):
            settings.append(kwargs)
            return AudioStream(blocks, **kwargs)

        listener = WakeListener.__new__(WakeListener)
        listener.sounddevice = SimpleNamespace(RawInputStream=make_stream)
        listener.vosk = SimpleNamespace(KaldiRecognizer=make_recognizer)
        listener.model = object()
        return listener, recognizers, settings

    def test_waiting_recovers_from_one_overflow_and_drops_stale_preroll(self):
        blocks = [(OLD_AUDIO, False), (FRESH_AUDIO, True), (WAKE_AUDIO, False)] + [(SILENCE, False)] * 12
        listener, recognizers, settings = self.make_listener(blocks)
        with redirect_stderr(io.StringIO()) as errors, listener.listen(6) as result, wave.open(result, "rb") as recording:
            recorded = recording.readframes(recording.getnframes())
        self.assertEqual(len(recognizers), 2)
        self.assertEqual(recorded, FRESH_AUDIO + WAKE_AUDIO + SILENCE * 12)
        self.assertIn("höre weiter", errors.getvalue())
        self.assertEqual(settings[0]["latency"], 0.1)

    def test_selects_builtin_macbook_input_without_changing_system_default(self):
        devices = [{"name": "Wireless headset", "max_input_channels": 1},
                   {"name": "MacBook Pro-Mikrofon", "max_input_channels": 1}]
        sounddevice = SimpleNamespace(query_devices=lambda: devices)
        with patch.dict(os.environ, {"COSMOBOT_MIC_DEVICE": ""}):
            self.assertEqual(input_device(sounddevice), 1)
        with patch.dict(os.environ, {"COSMOBOT_MIC_DEVICE": "Wireless headset"}):
            self.assertEqual(input_device(sounddevice), "Wireless headset")
        with patch.dict(os.environ, {"COSMOBOT_MIC_DEVICE": "0"}):
            self.assertEqual(input_device(sounddevice), 0)
        with patch.dict(os.environ, {"COSMOBOT_MIC_DEVICE": "system"}):
            self.assertIsNone(input_device(sounddevice))

    def test_overflow_after_wake_discards_the_incomplete_question(self):
        listener, _, _ = self.make_listener([(WAKE_AUDIO, False), (FRESH_AUDIO, True)])
        with redirect_stderr(io.StringIO()), self.assertRaises(NoSpeechDetected):
            listener.listen(6)

    def test_continuous_overflows_report_an_actionable_error(self):
        listener, _, _ = self.make_listener([(SILENCE, True)] * 5)
        with redirect_stderr(io.StringIO()), self.assertRaisesRegex(RuntimeError, "wiederholt Audiodaten"):
            listener.listen(6)

    def test_followup_recovers_from_overflow_before_speech(self):
        blocks = [(OLD_AUDIO, False), (FRESH_AUDIO, True), (WAKE_AUDIO, False), (WAKE_AUDIO, False)] + [(SILENCE, False)] * 12
        device = SimpleNamespace(RawInputStream=lambda **kwargs: AudioStream(blocks, **kwargs))
        with redirect_stderr(io.StringIO()), record_wav(6, device, wait_seconds=4) as result, wave.open(result, "rb") as recording:
            recorded = recording.readframes(recording.getnframes())
        self.assertEqual(recorded, FRESH_AUDIO + WAKE_AUDIO * 2 + SILENCE * 12)

    def test_followup_discards_utterance_if_overflow_occurs_during_speech(self):
        blocks = [(WAKE_AUDIO, False), (WAKE_AUDIO, False), (FRESH_AUDIO, True)]
        device = SimpleNamespace(RawInputStream=lambda **kwargs: AudioStream(blocks, **kwargs))
        with redirect_stderr(io.StringIO()), self.assertRaises(NoSpeechDetected):
            record_wav(6, device, wait_seconds=4)


if __name__ == "__main__":
    unittest.main()
