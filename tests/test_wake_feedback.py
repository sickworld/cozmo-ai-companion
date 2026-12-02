import io
import json
import struct
import sys
import threading
import time
import unittest
import wave
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cosmobot.__main__ import main, react_to_interrupted_speech, transcribe_wake
from cosmobot.sdk_robot import SDKRobot
from cosmobot.sdk_worker import serve, show_interrupted_face
from cosmobot.voice import NoSpeechDetected, _play_ready_cue, record_wav
from cosmobot.wakeword import MicrophoneActivity, WakeListener


class WakeFeedbackTests(unittest.TestCase):
    def test_microphone_diagnostics_report_level_and_recognition_without_words(self):
        now = [0.0]
        activity = MicrophoneActivity(clock=lambda: now[0], interval=15)
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            activity.observe(b"\xe8\x03" * 10, True)
            now[0] = 15.0
            activity.observe(b"\x00\x00" * 10, False)
            now[0] = 30.0
            activity.observe(b"\x00\x00" * 10, False)
        self.assertIn("Signalspitze 1000, lokale Textfragmente erkannt: ja", output.getvalue())
        self.assertIn("Signalspitze 0, lokale Textfragmente erkannt: nein", output.getvalue())

    def test_speech_monitor_detects_stop_with_keyword_decoder_when_general_misses_it(self):
        class Stream:
            def __init__(self, **kwargs):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def read(self, size):
                return b"\x00\x00" * size, False

        general = SimpleNamespace(AcceptWaveform=lambda block: False, PartialResult=lambda: '{"partial":""}')
        targeted = SimpleNamespace(AcceptWaveform=lambda block: False,
                                   PartialResult=lambda: '{"partial":"[unk] stopp"}')
        factory = Mock(side_effect=[general, targeted])
        listener = WakeListener.__new__(WakeListener)
        listener.sounddevice = SimpleNamespace(RawInputStream=Stream)
        listener.vosk = SimpleNamespace(KaldiRecognizer=factory)
        listener.model = object()
        heard = []
        with patch("sys.stdout", new_callable=io.StringIO):
            listener.listen_for_exploration_interrupt(threading.Event(), heard.append)
        self.assertEqual(heard, ["stop"])
        self.assertEqual(json.loads(factory.call_args_list[1].args[2]), ["stopp", "stop", "[unk]"])

    def test_speech_monitor_ignores_a_single_unstable_stop_partial(self):
        stop_event = threading.Event()
        class Stream:
            def __init__(self, **kwargs):
                self.reads = 0
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def read(self, size):
                self.reads += 1
                if self.reads == 3:
                    stop_event.set()
                return b"\x00\x00" * size, False

        general = SimpleNamespace(AcceptWaveform=lambda block: False, PartialResult=lambda: '{"partial":""}')
        partials = iter(['{"partial":"[unk] stopp"}', '{"partial":"[unk]"}', '{"partial":""}'])
        targeted = SimpleNamespace(AcceptWaveform=lambda block: False, PartialResult=lambda: next(partials))
        listener = WakeListener.__new__(WakeListener)
        listener.sounddevice = SimpleNamespace(RawInputStream=Stream)
        listener.vosk = SimpleNamespace(KaldiRecognizer=Mock(side_effect=[general, targeted]))
        listener.model = object()
        heard = []
        with patch("sys.stdout", new_callable=io.StringIO):
            listener.listen_for_exploration_interrupt(stop_event, heard.append)
        self.assertEqual(heard, [])

    def wake_recording(self, recognized, post_speech):
        speech = struct.pack("<h", 1000) * 1600
        silence = b"\x00\x00" * 1600

        class Stream:
            def __init__(self, **kwargs):
                self.blocks = iter([speech] + [speech] * post_speech + [silence] * 12)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def read(self, size):
                return next(self.blocks), False

        recognizer = SimpleNamespace(AcceptWaveform=lambda block: False,
                                     PartialResult=lambda: json.dumps({"partial": recognized}))
        listener = WakeListener.__new__(WakeListener)
        listener.sounddevice = SimpleNamespace(RawInputStream=Stream)
        listener.vosk = SimpleNamespace(KaldiRecognizer=lambda *args: recognizer)
        listener.model = object()
        with patch("sys.stdout", new_callable=io.StringIO):
            return listener.listen(12)

    def test_wake_only_hint_does_not_replace_the_full_recording(self):
        recording = self.wake_recording("hallo cozmo", 1)
        self.assertTrue(recording.wake_only_likely)
        with wave.open(recording, "rb") as audio:
            self.assertGreater(audio.getnframes(), 0)
        self.assertFalse(self.wake_recording("hallo cozmo", 6).wake_only_likely)
        self.assertFalse(self.wake_recording("hallo cozmo wie geht es dir", 0).wake_only_likely)

    def test_wake_acknowledgement_and_transcription_overlap(self):
        started = threading.Event()
        acknowledged = threading.Event()
        recording = io.BytesIO(b"audio")
        recording.wake_only_likely = True

        def recognize(client, audio):
            started.set()
            self.assertTrue(acknowledged.wait(2))
            return "Hallo Cozmo"

        def say(text):
            self.assertTrue(started.wait(2))
            acknowledged.set()
            return False

        robot = SimpleNamespace(say=say, say_acknowledgement=say)
        with patch("cosmobot.__main__.transcribe_recording", side_effect=recognize), \
             patch("sys.stdout", new_callable=io.StringIO):
            text, _, spoken, interrupted = transcribe_wake(object(), recording, robot)
        self.assertEqual(text, "")
        self.assertTrue(spoken)
        self.assertFalse(interrupted)

    def test_early_acknowledgement_never_discards_a_direct_question(self):
        recording = io.BytesIO(b"audio")
        recording.wake_only_likely = True
        spoken = []
        robot = SimpleNamespace(say=lambda text: spoken.append(text), say_acknowledgement=lambda text: spoken.append(text))
        with patch("cosmobot.__main__.transcribe_recording", return_value="Hey Cozmo, wie geht es dir?"), \
             patch("sys.stdout", new_callable=io.StringIO):
            text, _, acknowledged, _ = transcribe_wake(object(), recording, robot)
        self.assertEqual(text, "wie geht es dir?")
        self.assertTrue(acknowledged)
        self.assertEqual(spoken, ["Ja?"])

    def test_direct_command_does_not_receive_a_speculative_acknowledgement(self):
        recording = io.BytesIO(b"audio")
        recording.wake_only_likely = False
        robot = SimpleNamespace(say=Mock(), say_acknowledgement=Mock())
        with patch("cosmobot.__main__.transcribe_recording", return_value="Hey Cozmo, fahr vor"):
            text, _, acknowledged, _ = transcribe_wake(object(), recording, robot)
        self.assertEqual(text, "fahr vor")
        self.assertFalse(acknowledged)
        robot.say_acknowledgement.assert_not_called()

    def ready_stream(self, speech_after_cue):
        opened = threading.Event()
        cue_read = threading.Event()
        cue_completed = threading.Event()
        ready = threading.Event()
        speech = struct.pack("<h", 1000) * 1600
        silence = b"\x00\x00" * 1600

        class Stream:
            def __init__(self, **kwargs):
                self.after_ready = iter(([speech] * 3 if speech_after_cue else []) + [silence] * 30)
            def __enter__(self):
                opened.set()
                return self
            def __exit__(self, *args):
                pass
            def read(self, size):
                if not ready.is_set():
                    cue_read.set()
                    time.sleep(0.01)
                    return speech, False
                return next(self.after_ready), False

        def cue():
            self.assertTrue(opened.is_set())
            self.assertTrue(cue_read.wait(2))
            cue_completed.set()
            return True

        def on_ready():
            self.assertTrue(cue_completed.is_set())
            ready.set()

        return SimpleNamespace(RawInputStream=Stream), cue, on_ready, speech

    def test_ready_cue_finishes_after_mic_opens_and_speech_is_recorded(self):
        sounddevice, cue, on_ready, speech = self.ready_stream(True)
        with record_wav(6, sounddevice, wait_seconds=2, ready_cue=cue, on_ready=on_ready) as recording, \
             wave.open(recording, "rb") as audio:
            recorded = audio.readframes(audio.getnframes())
        self.assertIn(speech * 3, recorded)

    def test_ready_cue_alone_does_not_trigger_speech_detection(self):
        sounddevice, cue, on_ready, _ = self.ready_stream(False)
        with self.assertRaises(NoSpeechDetected):
            record_wav(6, sounddevice, wait_seconds=1, ready_cue=cue, on_ready=on_ready)

    def test_failed_robot_cue_uses_mac_fallback(self):
        with patch("cosmobot.voice.subprocess.run") as run, patch("sys.stdout", new_callable=io.StringIO):
            _play_ready_cue(lambda: False)
        self.assertEqual(run.call_args.args[0][0], "/usr/bin/afplay")

    def test_robot_ready_cue_reports_success_after_playback(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            _play_ready_cue(lambda: True)
        self.assertIn("Cozmo hat den Bereitschaftston abgespielt", output.getvalue())

    def test_followup_passes_robot_ready_cue_to_the_open_microphone(self):
        robot = SimpleNamespace(say=Mock(return_value=None), listening_cue=lambda: True)
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[io.BytesIO(b"audio"), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hallo Cozmo"), \
             patch("cosmobot.__main__.transcribe", return_value="") as transcribe, \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertIs(transcribe.call_args.kwargs["ready_cue"], robot.listening_cue)

    def test_ready_cue_transport_failure_does_not_open_followup_recording(self):
        class Stream:
            def __init__(self, **kwargs):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def read(self, size):
                return b"\x00\x00" * size, False
        def cue():
            raise RuntimeError("connection lost")
        on_ready = Mock()
        with self.assertRaises(RuntimeError):
            record_wav(6, SimpleNamespace(RawInputStream=Stream), wait_seconds=1, ready_cue=cue, on_ready=on_ready)
        on_ready.assert_not_called()

    def test_sdk_ready_cue_plays_ascending_two_note_signal_in_parallel(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)
        robot = SimpleNamespace(is_picked_up=False, is_falling=False,
                                play_song=lambda notes, **kwargs: (calls.append((notes, kwargs)) or action))
        song = SimpleNamespace(NoteDurations=SimpleNamespace(Quarter="quarter"), NoteTypes=SimpleNamespace(G2="G2", C3="C3"),
                               SongNote=lambda pitch, duration: (pitch, duration))
        output = io.StringIO()
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(song=song), "cozmo.song": song}), \
             patch("sys.stdin", io.StringIO('{"type":"listening_cue"}\n{"type":"close"}\n')), \
             patch("cosmobot.sdk_worker.protocol_output", output):
            serve(robot)
        responses = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertTrue(responses[1]["played"])
        self.assertEqual(calls, [([("G2", "quarter"), ("C3", "quarter")], {"in_parallel": True})])

    def test_sdk_ready_cue_timeout_is_aborted_and_reported_for_fallback(self):
        aborted = Mock()
        action = SimpleNamespace(is_running=True, abort=aborted, wait_for_completed=Mock(side_effect=TimeoutError()))
        robot = SimpleNamespace(is_picked_up=False, is_falling=False, play_song=lambda *args, **kwargs: action)
        song = SimpleNamespace(NoteDurations=SimpleNamespace(Quarter="quarter"), NoteTypes=SimpleNamespace(G2="G2", C3="C3"),
                               SongNote=lambda pitch, duration: (pitch, duration))
        output = io.StringIO()
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(song=song), "cozmo.song": song}), \
             patch("sys.stdin", io.StringIO('{"type":"listening_cue"}\n{"type":"close"}\n')), \
             patch("sys.stderr", new_callable=io.StringIO), patch("cosmobot.sdk_worker.protocol_output", output):
            serve(robot)
        responses = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertFalse(responses[1]["played"])
        aborted.assert_called_once()

    def test_interruption_face_uses_only_the_display(self):
        action = SimpleNamespace(wait_for_completed=Mock(), is_running=False, has_failed=False)
        robot = SimpleNamespace(display_oled_face_image=Mock(return_value=action))
        oled = SimpleNamespace(convert_image_to_screen_data=lambda image: b"face")
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(oled_face=oled), "cozmo.oled_face": oled}):
            self.assertTrue(show_interrupted_face(robot))
        robot.display_oled_face_image.assert_called_once_with(b"face", 700, in_parallel=True)
        action.wait_for_completed.assert_called_once_with(timeout=3)

    def test_interruption_face_timeout_aborts_and_waits_for_release(self):
        action = SimpleNamespace(wait_for_completed=Mock(side_effect=[TimeoutError(), None]),
                                 is_running=True, abort=Mock(), has_failed=False)
        robot = SimpleNamespace(display_oled_face_image=Mock(return_value=action))
        oled = SimpleNamespace(convert_image_to_screen_data=lambda image: b"face")
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(oled_face=oled), "cozmo.oled_face": oled}), \
             self.assertRaises(TimeoutError):
            show_interrupted_face(robot)
        action.abort.assert_called_once()
        self.assertEqual(action.wait_for_completed.call_count, 2)

    def test_worker_finishes_interruption_face_before_acknowledgement(self):
        state = {"face_busy": False}
        calls = []
        def finish_face(timeout):
            calls.append("face_done")
            state["face_busy"] = False
        def display(*args, **kwargs):
            calls.append("face_start")
            state["face_busy"] = True
            return SimpleNamespace(wait_for_completed=finish_face, is_running=False, has_failed=False)
        def say(*args, **kwargs):
            if state["face_busy"]:
                raise RuntimeError("RobotBusy")
            calls.append("say")
            return SimpleNamespace(wait_for_completed=lambda timeout: None, has_failed=False)
        robot = SimpleNamespace(display_oled_face_image=display, say_text=say)
        oled = SimpleNamespace(convert_image_to_screen_data=lambda image: b"face")
        output = io.StringIO()
        requests = '{"type":"interrupted_face"}\n{"type":"say","text":"Ja?"}\n{"type":"close"}\n'
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(oled_face=oled), "cozmo.oled_face": oled}), \
             patch("sys.stdin", io.StringIO(requests)), patch("cosmobot.sdk_worker.protocol_output", output):
            serve(robot)
        responses = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertTrue(responses[1]["shown"])
        self.assertTrue(responses[2]["ok"])
        self.assertEqual(calls, ["face_start", "face_done", "say"])

    def test_only_a_voice_interrupt_triggers_angry_expression(self):
        robot = SimpleNamespace(interruption_reaction=Mock(return_value=True))
        with patch("sys.stdout", new_callable=io.StringIO):
            for reason in ("wake", "stop", "pickup", "monitor_error", None):
                react_to_interrupted_speech(robot, reason)
        self.assertEqual(robot.interruption_reaction.call_count, 2)

    def test_sdk_cue_and_interruption_reaction_use_separate_commands(self):
        robot = SDKRobot(SimpleNamespace())
        robot.command = Mock(side_effect=[{"played": True}, {"shown": True}])
        self.assertTrue(robot.listening_cue())
        self.assertTrue(robot.interruption_reaction())
        self.assertEqual(robot.command.call_args_list[0].args[0], {"type": "listening_cue"})
        self.assertEqual(robot.command.call_args_list[1].args[0], {"type": "interrupted_face"})


if __name__ == "__main__":
    unittest.main()
