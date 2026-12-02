import io
import math
import os
import queue
from pathlib import Path
import tempfile
import shutil
import struct
import sys
import threading
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cosmobot.conversation import OpenAIConversation, get_api_key
from cosmobot.commands import capability_command, enrollment_name_reply
from cosmobot.diagnostic import create_tone
from cosmobot.memory import Memory
from cosmobot.movement import movement_command
from cosmobot.personality import Personality
from cosmobot.robot import CozmoRobot, pad_audio, prioritize_audio, raise_pitch, speech_text
from cosmobot.sdk_worker import MotionControl, MovementStopped, SDKDisconnected, dock_robot, explore_step, find_charger, idle_step, look_after_movement, move_robot, robot_capability, serve, split_text
from cosmobot.voice import NoSpeechDetected, record_wav
from cosmobot.wakeword import ExplorationStopped, IdleTick, PersonDetected, WAKE, WakeListener, strip_wake
from cosmobot.__main__ import BatteryTracker, choose_idle_action, choose_idle_wait, listen_for_wake, main


class Responses:
    def __init__(self):
        self.calls = []
        self.answer = "Hallo!"

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(output_text=self.answer)


class ConversationTests(unittest.TestCase):
    def test_explicit_commands_do_not_activate_camera_for_general_chat(self):
        self.assertEqual(capability_command("Was siehst du gerade?"), ("vision", None))
        self.assertEqual(capability_command("Wie viel Akku hast du?"), ("battery", None))
        self.assertEqual(capability_command("Lerne mein Gesicht als Alex"), ("enroll", "Alex"))
        self.assertEqual(capability_command("Gesicht scannen."), ("identify", None))
        self.assertEqual(capability_command("Scanne mein Gesicht"), ("identify", None))
        self.assertEqual(capability_command("Scan mein Gesicht."), ("identify", None))
        self.assertEqual(enrollment_name_reply("Gesicht als Alex."), "Alex")
        self.assertEqual(enrollment_name_reply("Alex."), "Alex")
        self.assertIsNone(enrollment_name_reply("Ja."))
        self.assertIsNone(enrollment_name_reply("Wie geht es dir?"))
        self.assertEqual(capability_command("Wie funktioniert eine Kamera?"), (None, None))
        self.assertEqual(capability_command("Erzähl mir was über Batterien"), (None, None))

    def test_local_memory_requires_explicit_save_and_can_be_cleared(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "notes.json"
            memory = Memory(path)
            self.assertIsNone(memory.handle("Ich mag Kaffee"))
            self.assertFalse(path.exists())
            self.assertEqual(memory.handle("Merk dir, ich mag Kaffee."), "Das merke ich mir.")
            self.assertEqual(memory.read(), ["ich mag Kaffee"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertIn("ich mag Kaffee", memory.handle("Was hast du dir gemerkt?"))
            self.assertIn("gelöscht", memory.handle("Vergiss alles, was du dir gemerkt hast"))
            self.assertEqual(memory.read(), [])

    def test_image_is_sent_once_and_not_kept_in_history(self):
        responses = Responses()
        conversation = OpenAIConversation(SimpleNamespace(responses=responses))
        self.assertEqual(conversation.describe_image("ZmFrZQ==", "Was siehst du?"), "Hallo!")
        request = responses.calls[0]
        self.assertFalse(request["store"])
        self.assertEqual(request["input"][0]["content"][1]["image_url"], "data:image/jpeg;base64,ZmFrZQ==")
        self.assertNotIn("ZmFrZQ==", str(conversation.history))

    def test_battery_and_face_response_use_robot_state(self):
        robot = SimpleNamespace(battery_voltage=3.4, is_charging=False, is_on_charger=False,
                                world=SimpleNamespace(visible_faces=[SimpleNamespace(name="Alex")]))
        battery = robot_capability(robot, "battery")
        self.assertTrue(battery["low"])
        self.assertEqual(battery["voltage"], 3.4)
        self.assertFalse(battery["charging"])
        self.assertFalse(battery["on_charger"])
        robot.battery_voltage = None
        self.assertIsNone(robot_capability(robot, "battery")["voltage"])
        self.assertIn("Alex", robot_capability(robot, "identify")["message"])
        robot.world.visible_faces.append(SimpleNamespace(name="Andere"))
        self.assertIn("allein", robot_capability(robot, "identify")["message"])

    def test_existing_face_is_not_silently_overwritten(self):
        face = SimpleNamespace(name="Alex")
        robot = SimpleNamespace(world=SimpleNamespace(visible_faces=[face]))
        self.assertIn("bereits", robot_capability(robot, "enroll", "Alex")["message"])

    def test_face_enrollment_is_explicit_and_confirmation_requires_recognition(self):
        face = SimpleNamespace(name="")

        def enroll(name):
            return SimpleNamespace(wait_for_completed=lambda timeout: setattr(face, "name", name))

        face.name_face = enroll
        robot = SimpleNamespace(world=SimpleNamespace(visible_faces=[face]))
        self.assertIn("gelernt", robot_capability(robot, "enroll", "Alex")["message"])
        self.assertIn("Alex", robot_capability(robot, "identify")["message"])

    def test_face_name_reply_follows_explicit_enrollment_request(self):
        calls = []

        def capability(name, value=None):
            calls.append((name, value))
            return {"message": "Gesicht gespeichert.", "low": False}

        robot = SimpleNamespace(say=lambda text: False, capability=capability)
        conversation = OpenAIConversation(SimpleNamespace(responses=Responses()))
        with patch("builtins.input", side_effect=["Lern mein Gesicht kennen", "Gesicht als Alex", "/ende"]), \
             patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk"]), 0)
        self.assertIn(("enroll", "Alex"), calls)

    def test_look_never_turns_robot_on_charger(self):
        face = SimpleNamespace(name="Alex")
        robot = SimpleNamespace(world=SimpleNamespace(visible_faces=[face]), is_on_charger=True)
        result = robot_capability(robot, "auto_look")
        self.assertFalse(result["looked"])
        self.assertEqual(result["name"], "Alex")

    def test_explicit_face_search_raises_head_and_uses_recent_observation(self):
        calls = []
        action = SimpleNamespace(has_failed=False, wait_for_completed=lambda timeout: None)
        face = SimpleNamespace(name="Alex", time_since_last_seen=0.1)
        world = SimpleNamespace(visible_faces=[], wait_for_observed_face=lambda **kwargs: face)
        robot = SimpleNamespace(world=world, is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_carrying_block=False,
                                set_lift_height=lambda height: (calls.append(("lift", height)), action)[1],
                                set_head_angle=lambda angle: (calls.append(("head", angle)), action)[1])
        module = SimpleNamespace(MAX_HEAD_ANGLE="up")
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(robot=module), "cozmo.robot": module}):
            self.assertIn("Alex", robot_capability(robot, "identify")["message"])
        self.assertEqual(calls, [("lift", 0.0), ("head", "up")])

    def test_motion_stop_prevents_any_later_motor_command(self):
        calls = []
        robot = SimpleNamespace(abort_all_actions=lambda: calls.append("abort"), stop_all_motors=lambda: calls.append("stop"))
        control = MotionControl()
        control.stop(robot)
        with self.assertRaises(MovementStopped):
            control.start(lambda: calls.append("drive"))
        self.assertEqual(calls, ["abort", "stop"])

    def test_motion_stop_during_reverse_docking_never_restarts_wheels(self):
        class Angle:
            def __init__(self, value):
                self.radians = value

        class Pose:
            def __init__(self, x, y, z, angle_z=None, origin_id=1):
                self.position = SimpleNamespace(x=x, y=y)
                self.rotation = SimpleNamespace(angle_z=angle_z or Angle(0))
                self.origin_id = origin_id

            def is_comparable(self, other):
                return self.origin_id == other.origin_id

        class Action:
            is_running = False
            has_failed = False

            def wait_for_completed(self, timeout):
                pass

        started = threading.Event()
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, pose=Pose(-200, 0, 0), stops=0, drives=0)
        robot.world = SimpleNamespace(charger=SimpleNamespace(pose=Pose(0, 0, 0)))

        def go(target):
            robot.pose = target
            return Action()

        def turn(angle, speed):
            robot.pose.rotation.angle_z = Angle(math.pi)
            return Action()

        def drive(left, right):
            robot.drives += 1
            started.set()

        def stop():
            robot.stops += 1

        robot.go_to_pose = go
        robot.turn_in_place = turn
        robot.drive_wheel_motors = drive
        robot.stop_all_motors = stop
        robot.abort_all_actions = lambda: None
        control = MotionControl()
        outcome = []

        def run():
            try:
                dock_robot(robot, control)
            except MovementStopped:
                outcome.append("stopped")

        util = SimpleNamespace(Pose=Pose, degrees=lambda n: Angle(math.radians(n)))
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.find_charger", return_value=robot.world.charger):
            thread = threading.Thread(target=run)
            thread.start()
            self.assertTrue(started.wait(3))
            control.stop(robot)
            thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome, ["stopped"])
        self.assertEqual(robot.drives, 1)
        self.assertGreaterEqual(robot.stops, 1)

    def test_idle_battery_warning_is_spoken_only_once_until_battery_recovers(self):
        responses = Responses()
        conversation = OpenAIConversation(SimpleNamespace(responses=responses))
        listener = SimpleNamespace(listen=Mock(side_effect=[IdleTick(), IdleTick(), KeyboardInterrupt()]))
        spoken = []
        robot = SimpleNamespace(say=spoken.append, capability=lambda name: {"low": True})
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=listener), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(len(spoken), 1)
        self.assertIn("Akku ist niedrig", spoken[0])

    def test_battery_is_logged_on_start_and_during_idle(self):
        battery_readings = [
            {"low": False, "voltage": 3.91, "charging": True, "on_charger": True},
            {"low": False, "voltage": 3.80, "charging": False, "on_charger": False},
        ]
        robot = SimpleNamespace(say=lambda text: None, capability=Mock(side_effect=battery_readings))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick(), KeyboardInterrupt()]), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertIn("Akku: 3,91 V (lädt); höchster Messwert seit Start: 3,91 V.", output.getvalue())
        self.assertIn("Akku: 3,80 V (nicht auf Ladestation); höchster Messwert seit Start: 3,91 V.", output.getvalue())

    def test_battery_maximum_tracks_valid_samples_only_and_resets_per_session(self):
        tracker = BatteryTracker()
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            tracker.log({"voltage": 3.8})
            tracker.observe({"voltage": 4.12})
            tracker.log({"voltage": 3.7, "low": True})
            tracker.log({"voltage": None})
            tracker.observe({"voltage": float("nan")})
            tracker.log({"voltage": 4.21, "charging": True})
        self.assertIn("höchster Messwert seit Start: 3,80 V", output.getvalue())
        self.assertIn("Akku: 3,70 V (nicht auf Ladestation, niedrig); höchster Messwert seit Start: 4,12 V.", output.getvalue())
        self.assertIn("Messwert nicht verfügbar (höchster Messwert seit Start: 4,12 V)", output.getvalue())
        self.assertIn("Akku: 4,21 V (lädt); höchster Messwert seit Start: 4,21 V.", output.getvalue())
        self.assertIsNone(BatteryTracker().highest)

    def test_explicit_battery_question_contributes_to_logged_session_maximum(self):
        readings = iter([3.8, 4.12, 3.9, 3.7])

        def capability(name, value=None):
            self.assertEqual(name, "battery")
            return {"voltage": next(readings), "low": False, "message": "Hier ist mein Akkustand."}

        robot = SimpleNamespace(say=lambda text: None, capability=capability)
        conversation = SimpleNamespace(client=object())
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[io.BytesIO(b"audio"), IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hey Cozmo, wie viel Akku hast du?"), \
             patch("cosmobot.__main__.transcribe", return_value=""), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertIn("Akku: 3,70 V (nicht auf Ladestation); höchster Messwert seit Start: 4,12 V.", output.getvalue())

    def test_camera_is_opened_only_for_requested_snapshot_and_closed(self):
        from PIL import Image
        camera = SimpleNamespace(image_stream_enabled=False)
        world = SimpleNamespace(wait_for=lambda event, timeout: SimpleNamespace(image=SimpleNamespace(raw_image=Image.new("RGB", (2, 2)))))
        robot = SimpleNamespace(camera=camera, world=world)
        module = SimpleNamespace(EvtNewCameraImage=object())
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(world=module), "cozmo.world": module}):
            result = robot_capability(robot, "vision")
        self.assertTrue(result["image"])
        self.assertFalse(camera.image_stream_enabled)

    def test_sdk_interrupt_stops_motion_and_prevents_new_actions(self):
        class Input:
            def __init__(self):
                self.lines = queue.Queue()

            def __iter__(self):
                return self

            def __next__(self):
                item = self.lines.get(timeout=3)
                if item is None:
                    raise StopIteration
                return item

        started = threading.Event()
        finished = threading.Event()

        class Action:
            is_running = True
            has_failed = False

            def wait_for_completed(self, timeout):
                started.set()
                if not finished.wait(2):
                    raise RuntimeError("motion was not interrupted")
                self.has_failed = True

        class Robot:
            is_on_charger = False
            is_picked_up = False
            is_falling = False
            is_cliff_detected = False

            def __init__(self):
                self.stopped = 0

            def drive_straight(self, distance, speed, should_play_anim):
                return Action()

            def abort_all_actions(self):
                finished.set()

            def stop_all_motors(self):
                self.stopped += 1

        robot = Robot()
        stream = Input()
        output = io.StringIO()
        util = SimpleNamespace(degrees=lambda n: n, distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("sys.stdin", stream), patch("cosmobot.sdk_worker.protocol_output", output):
            worker = threading.Thread(target=serve, args=(robot,))
            worker.start()
            stream.lines.put('{"type":"move","direction":"forward"}\n')
            self.assertTrue(started.wait(2))
            stream.lines.put('{"type":"interrupt"}\n')
            self.assertTrue(finished.wait(2))
            stream.lines.put('{"type":"close"}\n')
            stream.lines.put(None)
            worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertGreaterEqual(robot.stopped, 1)
        self.assertIn('"interrupted": true', output.getvalue())
        self.assertIn('Angehalten.', output.getvalue())

    def test_picking_up_stops_running_motion_and_queues_one_reaction(self):
        class Input:
            def __init__(self):
                self.lines = queue.Queue()
            def __iter__(self):
                return self
            def __next__(self):
                item = self.lines.get(timeout=3)
                if item is None:
                    raise StopIteration
                return item

        started = threading.Event()
        stopped = threading.Event()

        class Action:
            is_running = True
            has_failed = False
            def wait_for_completed(self, timeout):
                started.set()
                if not stopped.wait(2):
                    raise RuntimeError("motion was not stopped")
                self.has_failed = True

        class Robot:
            is_on_charger = is_falling = is_cliff_detected = False
            is_picked_up = False
            def drive_straight(self, *args, **kwargs):
                return Action()
            def abort_all_actions(self):
                stopped.set()
            def stop_all_motors(self):
                pass

        robot = Robot()
        stream = Input()
        output = io.StringIO()
        util = SimpleNamespace(degrees=lambda n: n, distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("sys.stdin", stream), patch("cosmobot.sdk_worker.protocol_output", output):
            worker = threading.Thread(target=serve, args=(robot,))
            worker.start()
            stream.lines.put('{"type":"move","direction":"forward"}\n')
            self.assertTrue(started.wait(2))
            robot.is_picked_up = True
            self.assertTrue(stopped.wait(2))
            stream.lines.put('{"type":"pickup_poll"}\n')
            stream.lines.put('{"type":"pickup_poll"}\n')
            stream.lines.put('{"type":"close"}\n')
            stream.lines.put(None)
            worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        responses = [__import__("json").loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(responses[1]["interrupt_reason"], "pickup")
        self.assertTrue(responses[1]["interrupted"])
        self.assertTrue(responses[2]["pickup"])
        self.assertFalse(responses[3]["pickup"])

    def test_sdk_interrupt_aborts_current_speech_without_speaking_later_chunks(self):
        class Input:
            def __init__(self):
                self.lines = queue.Queue()

            def __iter__(self):
                return self

            def __next__(self):
                item = self.lines.get(timeout=3)
                if item is None:
                    raise StopIteration
                return item

        started = threading.Event()
        finished = threading.Event()

        class Action:
            is_running = True
            has_failed = False

            def wait_for_completed(self, timeout):
                started.set()
                if not finished.wait(2):
                    raise RuntimeError("speech was not interrupted")

            def abort(self):
                self.is_running = False
                self.has_failed = True
                finished.set()

        class Robot:
            def __init__(self):
                self.calls = 0

            def say_text(self, text, use_cozmo_voice, duration_scalar):
                self.calls += 1
                return Action()

        robot = Robot()
        stream = Input()
        output = io.StringIO()
        with patch("sys.stdin", stream), patch("cosmobot.sdk_worker.protocol_output", output):
            worker = threading.Thread(target=serve, args=(robot,))
            worker.start()
            stream.lines.put(__import__("json").dumps({"type": "say", "text": "Hallo " * 100}) + "\n")
            self.assertTrue(started.wait(2))
            stream.lines.put('{"type":"interrupt"}\n')
            self.assertTrue(finished.wait(2))
            stream.lines.put('{"type":"close"}\n')
            stream.lines.put(None)
            worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(robot.calls, 1)
        self.assertIn('"interrupted": true', output.getvalue())

    def test_joke_pause_can_be_interrupted_before_laughter_starts(self):
        class Input:
            def __init__(self):
                self.lines = queue.Queue()
                self.last = None
                self.interrupt_processed = threading.Event()

            def __iter__(self):
                return self

            def __next__(self):
                if self.last == '{"type":"interrupt"}\n':
                    self.interrupt_processed.set()
                item = self.lines.get(timeout=3)
                if item is None:
                    raise StopIteration
                self.last = item
                return item

        pause_started = threading.Event()
        release_pause = threading.Event()
        robot = SimpleNamespace(say_text=Mock())
        stream = Input()
        output = io.StringIO()
        original_sleep = __import__("time").sleep

        def wait_during_pause(seconds):
            pause_started.set()
            release_pause.wait(2)
            original_sleep(seconds)

        with patch("sys.stdin", stream), patch("cosmobot.sdk_worker.protocol_output", output), \
             patch("cosmobot.sdk_worker.time.sleep", side_effect=wait_during_pause):
            worker = threading.Thread(target=serve, args=(robot,))
            worker.start()
            stream.lines.put('{"type":"say","text":"Ha ha ha","delay":0.6}\n')
            self.assertTrue(pause_started.wait(2))
            stream.lines.put('{"type":"interrupt"}\n')
            self.assertTrue(stream.interrupt_processed.wait(2))
            release_pause.set()
            stream.lines.put('{"type":"close"}\n')
            stream.lines.put(None)
            worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        robot.say_text.assert_not_called()
        self.assertIn('"interrupted": true', output.getvalue())

    def test_stop_word_is_recognized_locally(self):
        class Stream:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, size):
                return b"\x00\x00" * size, False

        class Recognizer:
            def __init__(self, *args):
                pass

            def AcceptWaveform(self, block):
                return True

            def Result(self):
                return '{"text": "stopp"}'

        listener = WakeListener.__new__(WakeListener)
        listener.sounddevice = SimpleNamespace(RawInputStream=Stream)
        listener.vosk = SimpleNamespace(KaldiRecognizer=Recognizer)
        listener.model = object()
        heard = []
        listener.listen_for_stop(threading.Event(), lambda: heard.append(True))
        self.assertEqual(heard, [True])

    def test_partial_stop_word_interrupts_without_waiting_for_robot_to_stop_talking(self):
        class Stream:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, size):
                return b"\x00\x00" * size, False

        class Recognizer:
            def __init__(self, *args):
                pass

            def AcceptWaveform(self, block):
                return False

            def PartialResult(self):
                return '{"partial": "stopp"}'

        listener = WakeListener.__new__(WakeListener)
        listener.sounddevice = SimpleNamespace(RawInputStream=Stream)
        listener.vosk = SimpleNamespace(KaldiRecognizer=Recognizer)
        listener.model = object()
        heard = []
        listener.listen_for_stop(threading.Event(), lambda: heard.append(True))
        self.assertEqual(heard, [True])

    def test_only_explicit_movement_commands_are_recognized(self):
        for text, expected in [("fahr ein Stück vor", "forward"), ("Fahr zurück!", "backward"),
                               ("Dreh dich nach rechts", "right"), ("bitte dreh dich", "left"),
                               ("Links.", "left"), ("nach rechts", "right"),
                               ("Ja, fahr nach links.", "forward_left"), ("fahr rechts", "forward_right"),
                               ("fahr zum Dock", "dock"), ("fahr zur Station", "dock"), ("Fahrt zur Station.", "dock"), ("fahr zur Ladestation", "dock"), ("fahr nach Hause", "dock"),
                               ("dreh dich einmal im Kreis", "spin"), ("tanz und beatboxe", "dance"), ("beatboxen und tanzen", "dance"),
                               ("Stampf mal", "stamp"), ("Stampfmal.", "stamp"), ("bitte Stampfmal!", "stamp"), ("bitte stampf vor Wut", "stamp"),
                               ("High Five!", "highfive"), ("gib mir ein Highfive", "highfive"), ("bitte high-five", "highfive"), ("Fistbump", "highfive"), ("Gib mir einen Fist Bump", "highfive"),
                               ("Streck dich", "stretch"), ("wipp mal", "rock"),
                               ("Kannst du mal bitte beatboxen und tanzen?", "dance"),
                               ("könntest du bitte mal tanzen und beatboxen?", "dance"),
                               ("Und tanzen.", "dance"), ("Ja, bitte tanzen.", "dance"),
                               ("Sing ein Kinderlied", "song"), ("Kannst du mir ein Lied singen?", "song"),
                               ("Sing mir ein Lied", "song"), ("Spiel alle meine Entchen", "song"),
                               ("Gabel runter", "lift_down"), ("mach die Gabel runter", "lift_down"),
                               ("zur Ladestation", "dock"), ("zum Dock", "dock"), ("ab nach Hause", "dock"),
                               ("verzieh dich", "dock"), ("Verpiss dich!", "dock"), ("hau ab", "dock"),
                               ("lass mich in Ruhe", "dock"), ("geh schlafen", "dock"), ("geh auf die Ladestation", "dock")]:
            self.assertEqual(movement_command(text), expected)
        for text in ["fahr nicht vor", "kannst du fahren", "dreh dich nicht nach rechts",
                     "wenn ich es sage, fahr vor", "fahr vor und dann zurück", "fahr 5 Meter vor", "fahr nicht zum Dock",
                     "sag nicht verzieh dich", "verzieh dich nicht", "kannst du mal bitte nicht tanzen",
                     "kannst du mal bitte erklären, wie man tanzt?", "ja, bitte nicht tanzen", "gabel nicht runter",
                     "sing kein Kinderlied", "sing nicht", "stampf nicht", "stampfmal nicht", "stampfmale", "wenn ich es sage, stampfmal", "kein High Five", "High Five nicht", "streck dich nicht", "fahr nicht nach links", "links oder rechts"]:
            self.assertIsNone(movement_command(text))

    def test_directional_drive_turns_then_moves_forward(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False, is_cliff_detected=False,
                                turn_in_place=lambda angle, speed: (calls.append(("turn", angle)), action)[1],
                                drive_straight=lambda distance, speed, **kwargs: (calls.append(("drive", distance)), action)[1])
        util = SimpleNamespace(degrees=lambda n: n, distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertIn("links", move_robot(robot, "forward_left"))
            self.assertIn("rechts", move_robot(robot, "forward_right"))
        self.assertEqual(calls, [("turn", 90), ("drive", 50), ("turn", -90), ("drive", 50)])

    def test_directional_drive_does_not_move_forward_if_turn_fails_or_location_becomes_unsafe(self):
        calls = []
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False, is_cliff_detected=False,
                                drive_straight=lambda *args, **kwargs: calls.append("drive"))
        failed = SimpleNamespace(is_running=False, has_failed=True, wait_for_completed=lambda timeout: None)
        robot.turn_in_place = lambda *args, **kwargs: failed
        util = SimpleNamespace(degrees=lambda n: n, distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertIn("nicht vorgefahren", move_robot(robot, "forward_left"))
            robot.turn_in_place = lambda *args, **kwargs: SimpleNamespace(
                is_running=False, has_failed=False,
                wait_for_completed=lambda timeout: setattr(robot, "is_cliff_detected", True))
            self.assertIn("Sicherheitsgründen", move_robot(robot, "forward_left"))
        self.assertEqual(calls, [])

    def test_directional_drive_does_not_move_forward_after_stop(self):
        control = MotionControl()
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False,
                                 wait_for_completed=lambda timeout: control.mark_stopped())
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False, is_cliff_detected=False,
                                turn_in_place=lambda *args, **kwargs: action,
                                drive_straight=lambda *args, **kwargs: calls.append("drive"))
        util = SimpleNamespace(degrees=lambda n: n, distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            with self.assertRaises(MovementStopped):
                move_robot(robot, "forward_left", control)
        self.assertEqual(calls, [])

    def test_return_look_turns_back_then_toward_newly_visible_face(self):
        calls = []
        face = object()
        world = SimpleNamespace(visible_faces=[])
        action = SimpleNamespace(is_running=False, has_failed=False)
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, battery_voltage=3.8, world=world)

        def turn(angle, speed):
            calls.append(("turn", angle))
            world.visible_faces = [face]
            return action

        robot.turn_in_place = turn
        robot.turn_towards_face = lambda found: (calls.append(("face", found)), action)[1]
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.time.sleep"):
            result = look_after_movement(robot, MotionControl(), -90)
        self.assertIn("erkannten Person", result["message"])
        self.assertEqual(calls, [("turn", -90), ("face", face)])

    def test_return_look_uses_visible_face_and_skips_unsafe_or_multiple_faces(self):
        calls = []
        face = object()
        action = SimpleNamespace(is_running=False, has_failed=False)
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, battery_voltage=3.8,
                                world=SimpleNamespace(visible_faces=[face]),
                                turn_towards_face=lambda found: (calls.append(("face", found)), action)[1],
                                turn_in_place=lambda *args, **kwargs: self.fail("must not turn back when face is visible"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            look_after_movement(robot, MotionControl(), 90)
            robot.world.visible_faces = [face, object()]
            self.assertIn("Mehrere", look_after_movement(robot, MotionControl(), 90)["message"])
            robot.world.visible_faces = [face]
            robot.is_cliff_detected = True
            self.assertIn("Ausgelassen", look_after_movement(robot, MotionControl(), 90)["message"])
        self.assertEqual(calls, [("face", face)])

    def test_return_look_reports_when_no_face_is_found(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False)
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, battery_voltage=3.8,
                                world=SimpleNamespace(visible_faces=[]),
                                turn_in_place=lambda angle, speed: (calls.append(angle), action)[1])
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.time.sleep"):
            result = look_after_movement(robot, MotionControl(), -90)
        self.assertIn("Kein einzelnes Gesicht", result["message"])
        self.assertEqual(calls, [-90])

    def test_return_look_stops_without_a_second_motion_after_voice_stop(self):
        calls = []
        control = MotionControl()

        class Action:
            is_running = True
            has_failed = False
            def abort(self):
                calls.append("abort")
                self.is_running = False

        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, battery_voltage=3.8,
                                world=SimpleNamespace(visible_faces=[]),
                                turn_in_place=lambda angle, speed: (calls.append("turn"), Action())[1],
                                turn_towards_face=lambda face: calls.append("face"),
                                stop_all_motors=lambda: calls.append("stop"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.time.sleep", side_effect=lambda delay: control.mark_stopped()):
            with self.assertRaises(MovementStopped):
                look_after_movement(robot, control, -90)
        self.assertEqual(calls, ["turn", "abort", "stop"])

    def test_worker_reports_confirmed_success_or_failure_for_planned_movements(self):
        class Robot:
            is_on_charger = is_picked_up = is_falling = is_cliff_detected = False

            def __init__(self):
                self.fail = False

            def drive_straight(self, *args, **kwargs):
                action = SimpleNamespace(is_running=False, has_failed=self.fail, wait_for_completed=lambda timeout: None)
                self.fail = True
                return action

        util = SimpleNamespace(degrees=lambda n: n, distance_mm=lambda n: n, speed_mmps=lambda n: n)
        stream = io.StringIO('{"type":"move","direction":"forward"}\n{"type":"move","direction":"forward"}\n{"type":"close"}\n')
        output = io.StringIO()
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("sys.stdin", stream), patch("cosmobot.sdk_worker.protocol_output", output):
            serve(Robot())
        responses = [__import__("json").loads(line) for line in output.getvalue().splitlines()]
        self.assertTrue(responses[1]["completed"])
        self.assertFalse(responses[2]["completed"])

    def test_stamping_uses_face_head_and_lift_without_driving(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False)
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=3.8,
                                drive_straight=lambda *args, **kwargs: self.fail("stamping must not drive"),
                                play_anim_trigger=lambda trigger, **kwargs: (calls.append(("face", kwargs)), action)[1],
                                set_lift_height=lambda height, **kwargs: (calls.append(("lift", height)), action)[1],
                                set_head_angle=lambda angle, **kwargs: (calls.append(("head", angle)), action)[1])
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="frustrated"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util, anim=anim), "cozmo.util": util, "cozmo.anim": anim}):
            self.assertIn("gestampft", idle_step(robot, MotionControl(), "stamp")["message"])
            robot.is_on_charger = True
            self.assertIn("ausgelassen", idle_step(robot, MotionControl(), "stamp")["message"])
        self.assertEqual(calls[0], ("face", {"ignore_body_track": True, "ignore_head_track": True, "ignore_lift_track": True}))
        self.assertEqual([x[1] for x in calls if x[0] == "lift"], [1.0, 0.0, 1.0, 0.0])
        self.assertEqual([x[1] for x in calls if x[0] == "head"], [25, 5, 25, 5])

    def test_stretching_and_arm_gesture_use_the_lift_without_driving(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False)
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=3.8,
                                drive_straight=lambda *args, **kwargs: self.fail("stretching must not drive"),
                                play_anim_trigger=lambda trigger, **kwargs: action,
                                set_lift_height=lambda height, **kwargs: (calls.append((height, kwargs["max_speed"])), action)[1],
                                set_head_angle=lambda *args, **kwargs: action)
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabCurious="curious"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util, anim=anim), "cozmo.util": util, "cozmo.anim": anim}):
            self.assertIn("gestreckt", idle_step(robot, MotionControl(), "stretch")["message"])
            self.assertIn("Gabel bewegt", idle_step(robot, MotionControl(), "arm")["message"])
            robot.is_carrying_block = True
            self.assertIn("ausgelassen", idle_step(robot, MotionControl(), "stretch")["message"])
        self.assertEqual(calls, [(0.0, 0.8), (1.0, 0.8), (0.3, 0.8), (1.0, 1.4), (0.0, 1.4)])

    def test_rocking_returns_as_short_alternating_movements_off_charger(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False)
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=3.8,
                                drive_straight=lambda distance, speed, **kwargs: (calls.append(distance), action)[1])
        util = SimpleNamespace(distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertIn("gewippt", idle_step(robot, MotionControl(), "rock")["message"])
            robot.is_on_charger = True
            self.assertIn("ausgelassen", idle_step(robot, MotionControl(), "rock")["message"])
        self.assertEqual(calls, [10, -10, 10, -10])

    def test_rocking_stops_at_detected_cliff(self):
        calls = []
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=3.8,
                                stop_all_motors=lambda: calls.append("stop"))

        class Action:
            is_running = True
            def abort(self):
                calls.append("abort")
                self.is_running = False

        def drive(distance, speed, **kwargs):
            calls.append(distance)
            robot.is_cliff_detected = True
            return Action()

        robot.drive_straight = drive
        util = SimpleNamespace(distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertTrue(idle_step(robot, MotionControl(), "rock")["failed"])
        self.assertEqual(calls, [10, "abort", "stop"])

    def test_rocking_does_not_start_another_step_after_stop(self):
        calls = []
        control = MotionControl()
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=3.8)

        class Action:
            has_failed = False
            @property
            def is_running(self):
                control.mark_stopped()
                return False

        robot.drive_straight = lambda distance, speed, **kwargs: (calls.append(distance), Action())[1]
        util = SimpleNamespace(distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            with self.assertRaises(MovementStopped):
                idle_step(robot, control, "rock")
        self.assertEqual(calls, [10])

    def test_stamping_aborts_on_detected_cliff(self):
        calls = []
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=3.8,
                                stop_all_motors=lambda: calls.append("stop"))

        class Action:
            is_running = True
            def abort(self):
                calls.append("abort")
                self.is_running = False

        def lift(height, **kwargs):
            calls.append("lift")
            robot.is_cliff_detected = True
            return Action()

        robot.play_anim_trigger = lambda *args, **kwargs: SimpleNamespace(is_running=False, has_failed=False)
        robot.set_lift_height = lift
        util = SimpleNamespace(degrees=lambda n: n)
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="frustrated"))
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util, anim=anim), "cozmo.util": util, "cozmo.anim": anim}):
            self.assertTrue(idle_step(robot, MotionControl(), "stamp")["failed"])
        self.assertEqual(calls, ["lift", "abort", "stop"])

    def test_stamping_retries_a_locked_head_track_after_the_lift(self):
        calls = []
        success = SimpleNamespace(is_running=False, has_failed=False)
        locked = SimpleNamespace(is_running=False, has_failed=True, failure_reason=("tracks_locked", "locked"))
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=3.8,
                                play_anim_trigger=lambda *args, **kwargs: success,
                                set_lift_height=lambda *args, **kwargs: success)

        def head(angle, **kwargs):
            parallel = kwargs.get("in_parallel", False)
            calls.append((angle, parallel))
            return locked if parallel else success

        robot.set_head_angle = head
        util = SimpleNamespace(degrees=lambda n: n)
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="frustrated"))
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util, anim=anim), "cozmo.util": util, "cozmo.anim": anim}):
            self.assertIn("gestampft", idle_step(robot, MotionControl(), "stamp")["message"])
        self.assertEqual(calls, [(25, True), (25, False), (5, True), (5, False)] * 2)

    def test_stamping_does_not_start_another_step_after_stop(self):
        control = MotionControl()
        calls = []
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=3.8)

        class Action:
            has_failed = False
            @property
            def is_running(self):
                control.mark_stopped()
                return False

        robot.play_anim_trigger = lambda *args, **kwargs: (calls.append("face"), Action())[1]
        robot.set_lift_height = lambda *args, **kwargs: calls.append("lift")
        util = SimpleNamespace(degrees=lambda n: n)
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="frustrated"))
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util, anim=anim), "cozmo.util": util, "cozmo.anim": anim}):
            with self.assertRaises(MovementStopped):
                idle_step(robot, control, "stamp")
        self.assertEqual(calls, ["face"])

    def test_childrens_song_plays_melody_with_head_and_lift_and_retries_locked_track(self):
        calls = []

        class Action:
            is_running = False

            def __init__(self, locked=False):
                self.has_failed = locked
                self.failure_reason = ("tracks_locked", "locked") if locked else (None, None)

            def wait_for_completed(self, timeout):
                pass

        class Robot:
            is_on_charger = is_picked_up = is_falling = is_cliff_detected = False

            def play_song(self, notes):
                calls.append(("song", notes))
                return Action()

            def set_lift_height(self, height, **kwargs):
                calls.append(("lift", height, kwargs))
                return Action()

            def set_head_angle(self, angle, **kwargs):
                calls.append(("head", angle, kwargs))
                return Action(locked=kwargs.get("in_parallel", False))

        notes = SimpleNamespace(**{name: name for name in ("C2", "D2", "E2", "F2", "G2", "A2")})
        durations = SimpleNamespace(Quarter="quarter", Half="half", Whole="whole")
        song = SimpleNamespace(NoteTypes=notes, NoteDurations=durations, SongNote=lambda pitch, duration: (pitch, duration))
        util = SimpleNamespace(degrees=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util, song=song), "cozmo.util": util, "cozmo.song": song}):
            self.assertIn("Entchen", move_robot(Robot(), "song"))
        self.assertEqual(len([call for call in calls if call[0] == "song"]), 5)
        self.assertEqual([call[1] for call in calls if call[0] == "lift"], [1.0, 0.0, 1.0, 0.0, 1.0])
        self.assertEqual([call[1] for call in calls if call[0] == "head" and not call[2].get("in_parallel")], [30, 0, 30, 0, 30])

    def test_childrens_song_stops_without_starting_another_phrase(self):
        control = MotionControl()
        calls = []

        class Robot:
            is_on_charger = is_picked_up = is_falling = is_cliff_detected = False

            def play_song(self, notes):
                calls.append("song")
                return SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: control.mark_stopped())

            def set_lift_height(self, height, **kwargs):
                calls.append("lift")
                return SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)

            def set_head_angle(self, angle, **kwargs):
                calls.append("head")
                return SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)

        notes = SimpleNamespace(**{name: name for name in ("C2", "D2", "E2", "F2", "G2", "A2")})
        durations = SimpleNamespace(Quarter=1, Half=2, Whole=4)
        song = SimpleNamespace(NoteTypes=notes, NoteDurations=durations, SongNote=lambda pitch, duration: (pitch, duration))
        util = SimpleNamespace(degrees=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util, song=song), "cozmo.util": util, "cozmo.song": song}):
            with self.assertRaises(MovementStopped):
                move_robot(Robot(), "song", control)
        self.assertEqual(calls, ["song", "lift", "head"])

    def test_docking_requires_a_visible_nearby_charger_and_stops_motors(self):
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, world=SimpleNamespace(charger=None))
        with patch("cosmobot.sdk_worker.find_charger", return_value=None):
            self.assertIn("nicht gefunden", dock_robot(robot))
        robot.is_on_charger = True
        self.assertIn("schon", dock_robot(robot))
        robot.is_on_charger = False
        pose = SimpleNamespace(position=SimpleNamespace(x=600, y=0), is_comparable=lambda other: True)
        robot.world.charger = SimpleNamespace(is_visible=True, pose=pose)
        robot.pose = SimpleNamespace(position=SimpleNamespace(x=0, y=0))
        with patch("cosmobot.sdk_worker.find_charger", return_value=robot.world.charger):
            self.assertIn("weit", dock_robot(robot))

    def test_charger_search_turns_at_most_one_full_circle(self):
        import asyncio
        turns = []
        action = SimpleNamespace(has_failed=False, wait_for_completed=lambda timeout: None)
        world = SimpleNamespace(wait_for_observed_charger=lambda **kwargs: (_ for _ in ()).throw(asyncio.TimeoutError()))
        robot = SimpleNamespace(world=world, is_picked_up=False, is_falling=False, is_cliff_detected=False,
                                set_head_angle=lambda angle: action,
                                turn_in_place=lambda angle, speed: (turns.append(angle), action)[1])
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertIsNone(find_charger(robot))
        self.assertEqual(turns, [30] * 12)

    def test_charger_search_stops_turning_when_charger_is_seen(self):
        import asyncio
        turns = []
        action = SimpleNamespace(has_failed=False, wait_for_completed=lambda timeout: None)
        pose = SimpleNamespace(is_comparable=lambda other: True)
        charger = SimpleNamespace(pose=pose)
        seen = iter([None, None, charger])

        def observe(**kwargs):
            result = next(seen)
            if result is None:
                raise asyncio.TimeoutError()
            return result

        robot = SimpleNamespace(world=SimpleNamespace(wait_for_observed_charger=observe), pose=pose,
                                is_picked_up=False, is_falling=False, is_cliff_detected=False,
                                set_head_angle=lambda angle: action,
                                turn_in_place=lambda angle, speed: (turns.append(angle), action)[1])
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertIs(find_charger(robot), charger)
        self.assertEqual(turns, [30, 30])

    def test_charger_seen_during_turn_is_not_lost_before_next_check(self):
        import asyncio
        turns = []
        action = SimpleNamespace(has_failed=False, wait_for_completed=lambda timeout: None)
        pose = SimpleNamespace(is_comparable=lambda other: True)
        charger = SimpleNamespace(pose=pose, last_observed_time=None)
        world = SimpleNamespace(charger=charger,
                                wait_for_observed_charger=lambda **kwargs: (_ for _ in ()).throw(asyncio.TimeoutError()))

        def turn(angle, speed):
            turns.append(angle)
            charger.last_observed_time = 101
            return action

        robot = SimpleNamespace(world=world, pose=pose, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, set_head_angle=lambda angle: action,
                                turn_in_place=turn)
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.time.time", return_value=100):
            self.assertIs(find_charger(robot), charger)
        self.assertEqual(turns, [30])

    def test_docking_checks_alignment_before_backing_up(self):
        class Angle:
            def __init__(self, value):
                self.radians = value

        class Pose:
            def __init__(self, x, y, z, angle_z=None, origin_id=1):
                self.position = SimpleNamespace(x=x, y=y)
                self.rotation = SimpleNamespace(angle_z=angle_z or Angle(0))
                self.origin_id = origin_id

            def is_comparable(self, other):
                return self.origin_id == other.origin_id

        class Action:
            has_failed = False
            is_running = False
            is_completed = False

            def wait_for_completed(self, timeout):
                pass

        class Robot:
            is_on_charger = False
            is_picked_up = False
            is_falling = False
            is_cliff_detected = False

            def __init__(self):
                self.pose = Pose(-200, 0, 0)
                self.world = SimpleNamespace(charger=SimpleNamespace(is_visible=True, pose=Pose(0, 0, 0)))
                self.stopped = 0
                self.backups = 0

            def go_to_pose(self, target):
                self.pose = target
                return Action()

            def turn_in_place(self, angle, speed):
                self.pose.rotation.angle_z = Angle(math.pi)
                return Action()

            def drive_wheel_motors(self, left, right):
                self.backups += 1
                self.is_on_charger = True

            def stop_all_motors(self):
                self.stopped += 1

        robot = Robot()
        util = SimpleNamespace(Pose=Pose, degrees=lambda n: Angle(math.radians(n)))
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.find_charger", return_value=robot.world.charger):
            self.assertIn("auf der Ladestation", dock_robot(robot))
        self.assertEqual((robot.backups, robot.stopped), (1, 1))

    def test_movement_checks_robot_status_and_uses_fixed_safe_amounts(self):
        class Action:
            has_failed = False

            def wait_for_completed(self, timeout):
                self.timeout = timeout

        class Robot:
            is_on_charger = True
            is_picked_up = False
            is_falling = False
            is_cliff_detected = False

            def __init__(self):
                self.calls = []

            def drive_straight(self, distance, speed, should_play_anim):
                self.calls.append((distance, speed, should_play_anim))
                return Action()

            def turn_in_place(self, angle, speed):
                self.calls.append((angle, speed))
                return Action()

        robot = Robot()
        self.assertIn("Ladestation", move_robot(robot, "forward"))
        robot.is_on_charger = False
        robot.is_picked_up = True
        self.assertIn("Boden", move_robot(robot, "forward"))
        robot.is_picked_up = False
        robot.is_cliff_detected = True
        self.assertIn("Kante", move_robot(robot, "right"))
        self.assertEqual(robot.calls, [])
        robot.is_cliff_detected = False
        util = SimpleNamespace(degrees=lambda x: x, distance_mm=lambda x: x, speed_mmps=lambda x: x)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertIn("vorgefahren", move_robot(robot, "forward"))
            self.assertIn("rechts", move_robot(robot, "right"))
        self.assertEqual(robot.calls, [(50, 40, False), (-90, 45)])
        with self.assertRaises(ValueError):
            move_robot(robot, "unlimited")

    def test_dance_starts_beat_lift_and_turn_together(self):
        calls = []

        class Action:
            has_failed = False
            is_running = False

            def wait_for_completed(self, timeout):
                calls.append(("wait",))

        class Robot:
            is_on_charger = is_picked_up = is_falling = is_cliff_detected = False

            def say_text(self, text, **kwargs):
                calls.append(("beat", text, kwargs))
                return Action()

            def set_lift_height(self, height, **kwargs):
                calls.append(("lift", height, kwargs))
                return Action()

            def turn_in_place(self, angle, speed, **kwargs):
                calls.append(("turn", angle, speed, kwargs))
                return Action()

        util = SimpleNamespace(degrees=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertIn("Spaß", move_robot(Robot(), "dance"))
        actions = [call for call in calls if call[0] != "wait"]
        self.assertEqual([call[0] for call in actions], ["beat", "lift", "turn"] * 4)
        self.assertEqual([call[0] for call in calls[:4]], ["beat", "lift", "turn", "wait"])
        self.assertTrue(all(call[2]["in_parallel"] for call in actions if call[0] == "lift"))
        self.assertTrue(all(call[3]["in_parallel"] for call in actions if call[0] == "turn"))
        self.assertEqual([call[1] for call in actions if call[0] == "lift"], [1.0, 0.0, 1.0, 0.0])
        self.assertEqual([call[1] for call in actions if call[0] == "turn"], [90] * 4)

    def test_dance_stops_if_cliff_is_detected_mid_routine(self):
        calls = []

        class Robot:
            is_on_charger = is_picked_up = is_falling = is_cliff_detected = False

            def say_text(self, text, **kwargs):
                calls.append("beat")
                self.is_cliff_detected = True
                return SimpleNamespace(has_failed=False, is_running=False, wait_for_completed=lambda timeout: None)

        util = SimpleNamespace(degrees=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertIn("angehalten", move_robot(Robot(), "dance"))
        self.assertEqual(calls, ["beat"])

    def test_dance_reports_connection_loss_instead_of_beatbox_failure(self):
        class Robot:
            is_on_charger = is_picked_up = is_falling = is_cliff_detected = False
            conn = SimpleNamespace(is_connected=False)

            def say_text(self, text, **kwargs):
                return SimpleNamespace(has_failed=True, is_running=False, wait_for_completed=lambda timeout: None)

            def set_lift_height(self, height, **kwargs):
                return SimpleNamespace(has_failed=False, is_running=False, wait_for_completed=lambda timeout: None)

            def turn_in_place(self, angle, speed, **kwargs):
                return SimpleNamespace(has_failed=False, is_running=False, wait_for_completed=lambda timeout: None)

        util = SimpleNamespace(degrees=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            with self.assertRaises(SDKDisconnected):
                move_robot(Robot(), "dance")

    def test_dance_retries_lift_after_beat_when_track_is_locked(self):
        calls = []

        class Action:
            is_running = False

            def __init__(self, label, locked=False):
                self.label = label
                self.has_failed = locked
                self.failure_reason = ("tracks_locked", "locked") if locked else (None, None)

            def wait_for_completed(self, timeout):
                calls.append(("wait", self.label))

        class Robot:
            is_on_charger = is_picked_up = is_falling = is_cliff_detected = False

            def say_text(self, text, **kwargs):
                return Action("beat")

            def set_lift_height(self, height, **kwargs):
                calls.append(("lift", kwargs.get("in_parallel", False)))
                return Action("lift", kwargs.get("in_parallel", False))

            def turn_in_place(self, angle, speed, **kwargs):
                return Action("turn")

        util = SimpleNamespace(degrees=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertIn("Spaß", move_robot(Robot(), "dance"))
        self.assertLess(calls.index(("wait", "beat")), calls.index(("lift", False)))
        self.assertEqual(sum(call == ("lift", False) for call in calls), 4)

    def test_lower_lift_uses_bottom_height_and_refuses_a_carried_cube(self):
        calls = []
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False,
                                set_lift_height=lambda height, **kwargs: (
                                    calls.append(height) or SimpleNamespace(
                                        has_failed=False, wait_for_completed=lambda timeout: None)))
        self.assertIn("unten", move_robot(robot, "lift_down"))
        robot.is_carrying_block = True
        self.assertIn("Würfel", move_robot(robot, "lift_down"))
        self.assertEqual(calls, [0.0])

    def test_dance_starts_no_further_action_after_stop(self):
        control = MotionControl()
        calls = []

        class Robot:
            is_on_charger = is_picked_up = is_falling = is_cliff_detected = False

            def say_text(self, text, **kwargs):
                calls.append("beat")
                return SimpleNamespace(has_failed=False, is_running=False, wait_for_completed=lambda timeout: control.mark_stopped())

            def set_lift_height(self, height, **kwargs):
                calls.append("lift")
                return SimpleNamespace(has_failed=False, is_running=False, wait_for_completed=lambda timeout: None)

            def turn_in_place(self, angle, speed, **kwargs):
                calls.append("turn")
                return SimpleNamespace(has_failed=False, is_running=False, wait_for_completed=lambda timeout: None)

        util = SimpleNamespace(degrees=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            with self.assertRaises(MovementStopped):
                move_robot(Robot(), "dance", control)
        self.assertEqual(calls, ["beat", "lift", "turn"])

    def test_spin_is_one_full_turn(self):
        calls = []
        action = SimpleNamespace(has_failed=False, wait_for_completed=lambda timeout: None)
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False,
                                turn_in_place=lambda angle, speed: (calls.append((angle, speed)), action)[1])
        util = SimpleNamespace(degrees=lambda value: value, distance_mm=lambda value: value, speed_mmps=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertIn("Kreis", move_robot(robot, "spin"))
        self.assertEqual(calls, [(360, 45)])

    def test_move_command_is_executed_without_fabricating_an_ai_response(self):
        robot = SimpleNamespace(move=lambda direction: "Bewegt: " + direction,
                                say=lambda answer: spoken.append(answer))
        spoken = []
        with patch("builtins.input", side_effect=["fahr vor", "/ende"]), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--roboter", "sdk"]), 0)
        self.assertEqual(spoken, ["Bewegt: forward"])
        self.assertIn("Bewegung: vorwärts fahren", output.getvalue())
        self.assertIn("Bewegung: Bewegt: forward", output.getvalue())

    def test_short_and_directional_followup_commands_are_routed_to_robot(self):
        directions = []
        robot = SimpleNamespace(move=lambda direction: (directions.append(direction) or "Bewegung ausgeführt."),
                                say=lambda answer: None)
        conversation = SimpleNamespace(reply=Mock(side_effect=AssertionError("movement must not go to AI")))
        with patch("builtins.input", side_effect=["Links.", "Ja, fahr nach links.", "/ende"]), \
             patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk"]), 0)
        self.assertEqual(directions, ["left", "forward_left"])
        conversation.reply.assert_not_called()

    def test_high_five_command_is_routed_to_robot(self):
        robot = SimpleNamespace(move=Mock(return_value="Fist Bump abgeschlossen."), say=Mock(), last_move_succeeded=True)
        conversation = SimpleNamespace(reply=Mock())
        with patch("builtins.input", side_effect=["gib mir ein High Five", "/ende"]), \
             patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk"]), 0)
        robot.move.assert_called_once_with("highfive")
        robot.say.assert_not_called()
        conversation.reply.assert_not_called()

    def test_failed_high_five_celebration_is_logged_but_spoken_naturally(self):
        technical = "Ich habe eine Gabelbewegung erkannt, aber die High-Five-Animation hat nicht geklappt."
        robot = SimpleNamespace(move=Mock(return_value=technical), say=Mock(), last_move_succeeded=False,
                                last_move_interrupted=False)
        with patch("builtins.input", side_effect=["Fistbump", "/ende"]), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--roboter", "sdk"]), 0)
        self.assertIn("Bewegung: " + technical, output.getvalue())
        robot.say.assert_called_once_with("Yeah, Fist Bump! Meinen Jubeltanz übe ich noch.")

    def test_completed_user_movement_looks_back_and_failed_motion_does_not(self):
        calls = []

        class Robot:
            last_move_interrupted = False
            last_move_succeeded = False

            def move(self, direction):
                calls.append(("move", direction))
                self.last_move_succeeded = direction == "forward_left"
                return "Bewegt." if self.last_move_succeeded else "Bewegung fehlgeschlagen."

            def look_after_move(self, angle):
                calls.append(("look", angle))
                return {"message": "Kein Gesicht erkannt.", "interrupted": False}

            def say(self, text):
                calls.append(("say", text))

        with patch("builtins.input", side_effect=["fahr nach links", "fahr vor", "/ende"]), \
             patch("cosmobot.personality.Personality.conscience", return_value=None), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(Robot())), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--roboter", "sdk"]), 0)
        self.assertEqual(calls, [("move", "forward_left"), ("look", -90), ("say", "Bewegt."),
                                 ("move", "forward"), ("say", "Bewegung fehlgeschlagen.")])

    def test_joined_stamp_command_after_wake_executes_robot_action(self):
        robot = SimpleNamespace(move=Mock(return_value="Ich habe gestampft."), say=Mock(return_value=None),
                                last_move_succeeded=True, last_move_interrupted=False)
        conversation = SimpleNamespace(client=object(), reply=Mock())
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", return_value=io.BytesIO(b"audio")), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hallo Cozmo"), \
             patch("cosmobot.__main__.transcribe", side_effect=["Stampfmal.", KeyboardInterrupt()]), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        robot.move.assert_called_once_with("stamp")
        conversation.reply.assert_not_called()
        self.assertIn("Du: Stampfmal.", output.getvalue())
        self.assertIn("Bewegung: stampfen", output.getvalue())
        self.assertIn("Aktivierung: Spracherkennung abgeschlossen", output.getvalue())
        self.assertIn("Aktivierung: Antwort beendet", output.getvalue())

    def test_stamp_does_not_trigger_a_followup_wheel_turn(self):
        robot = SimpleNamespace(move=lambda direction: "Ich habe gestampft.",
                                last_move_succeeded=True, last_move_interrupted=False,
                                look_after_move=Mock(), say=lambda text: None)
        with patch("builtins.input", side_effect=["stampf mal", "/ende"]), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--roboter", "sdk"]), 0)
        robot.look_after_move.assert_not_called()

    def test_stop_during_return_look_is_reported_as_interrupted(self):
        calls = []

        class Robot:
            last_move_interrupted = False
            last_move_succeeded = True

            def move(self, direction):
                return "Ich habe mich nach links gedreht."

            def look_after_move(self, angle):
                calls.append(("look", angle))
                return {"message": "Angehalten.", "interrupted": True}

            def say(self, text):
                calls.append(("say", text))

            def say_acknowledgement(self, text):
                calls.append(("ack", text))

        with patch("builtins.input", side_effect=["links", "/ende"]), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(Robot())), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--roboter", "sdk"]), 0)
        self.assertEqual(calls, [("look", -90), ("ack", "Angehalten.")])

    def test_flexible_multi_step_plan_looks_back_only_after_the_last_step(self):
        calls = []

        class Robot:
            last_move_interrupted = False
            last_move_succeeded = False
            def move(self, direction):
                calls.append(("move", direction))
                self.last_move_succeeded = True
                return "Bewegt."
            def look_after_move(self, angle):
                calls.append(("look", angle))
                return {"message": "Fertig."}
            def say(self, text):
                calls.append(("say", text))

        response = SimpleNamespace(output_text='{"intent":"execute","actions":["forward_left","right"]}')
        conversation = SimpleNamespace(client=SimpleNamespace(responses=SimpleNamespace(create=Mock(return_value=response))), model="test")
        with patch("builtins.input", side_effect=["Fahr ein bisschen nach links und dreh dich dann nach rechts", "/ende"]), \
             patch("cosmobot.personality.Personality.conscience", return_value=None), \
             patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(Robot())), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk"]), 0)
        self.assertEqual(calls, [("move", "forward_left"), ("move", "right"), ("look", 0), ("say", "Bewegt. Bewegt.")])

    def test_flexible_movement_plan_executes_in_order_without_ai_fabricating_result(self):
        directions = []
        spoken = []

        class Robot:
            last_move_interrupted = False
            last_move_succeeded = False

            def move(self, direction):
                directions.append(direction)
                self.last_move_succeeded = True
                return "Ausgeführt: " + direction

            def say(self, text):
                spoken.append(text)

        response = SimpleNamespace(output_text='{"intent":"execute","actions":["forward","right"]}')
        conversation = SimpleNamespace(client=SimpleNamespace(responses=SimpleNamespace(create=Mock(return_value=response))),
                                       model="test-model", reply=Mock(side_effect=AssertionError("must not answer instead of moving")))
        with patch("builtins.input", side_effect=["Fahr ein bisschen vor und dreh dich dann nach rechts", "/ende"]), \
             patch("cosmobot.personality.Personality.conscience", return_value=None), \
             patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(Robot())), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk"]), 0)
        self.assertEqual(directions, ["forward", "right"])
        self.assertEqual(spoken, ["Ausgeführt: forward Ausgeführt: right"])
        self.assertIn("KI: Bewegungswunsch wird geprüft", output.getvalue())
        self.assertIn("Bewegung 1/2: vorwärts fahren", output.getvalue())
        self.assertIn("Bewegung 2/2: nach rechts drehen", output.getvalue())
        conversation.reply.assert_not_called()

    def test_flexible_movement_plan_stops_after_failure_or_interruption(self):
        for interrupted in (False, True):
            directions = []

            class Robot:
                last_move_interrupted = False
                last_move_succeeded = False

                def move(self, direction):
                    directions.append(direction)
                    self.last_move_interrupted = interrupted
                    return "Angehalten." if interrupted else "Bewegung fehlgeschlagen."

                def say(self, text):
                    pass

            response = SimpleNamespace(output_text='{"intent":"execute","actions":["forward","right"]}')
            conversation = SimpleNamespace(client=SimpleNamespace(responses=SimpleNamespace(create=Mock(return_value=response))),
                                           model="test-model")
            with patch("builtins.input", side_effect=["Fahr ein bisschen vor und dreh dich dann nach rechts", "/ende"]), \
                 patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
                 patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(Robot())), \
                 patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(main(["--ki", "openai", "--roboter", "sdk"]), 0)
            self.assertEqual(directions, ["forward"])

    def test_flexible_movement_uncertainty_never_falls_through_to_ai_or_motor(self):
        robot = SimpleNamespace(move=Mock(), say=Mock())
        conversation = SimpleNamespace(client=SimpleNamespace(responses=SimpleNamespace(create=Mock(side_effect=RuntimeError("offline")))),
                                       model="test-model", reply=Mock())
        with patch("builtins.input", side_effect=["Fahr ein bisschen vorwärts", "/ende"]), \
             patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO), patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk"]), 0)
        robot.move.assert_not_called()
        conversation.reply.assert_not_called()
        self.assertIn("bleibe stehen", robot.say.call_args.args[0])

    def test_repeated_commands_can_add_humor_after_the_real_movement_result(self):
        rng = SimpleNamespace(random=lambda: 0, choice=lambda choices: choices[0])
        personality = Personality(rng=rng, clock=lambda: 0)
        spoken = []
        robot = SimpleNamespace(move=lambda direction: "Ich bin ein Stück vorgefahren.", say=spoken.append)
        with patch("builtins.input", side_effect=["fahr vor", "fahr vor", "fahr vor", "/ende"]), \
             patch("cosmobot.__main__.Personality", return_value=personality), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--roboter", "sdk"]), 0)
        self.assertEqual(spoken[:2], ["Ich bin ein Stück vorgefahren."] * 2)
        self.assertTrue(spoken[2].startswith("Ich bin ein Stück vorgefahren."))
        self.assertIn("Gabelstapler", spoken[2])

    def test_recognized_person_is_greeted_only_once(self):
        rng = SimpleNamespace(random=lambda: 0, choice=lambda choices: choices[0])
        personality = Personality(rng=rng, clock=lambda: 200)
        spoken = []
        robot = SimpleNamespace(say=spoken.append,
                                capability=lambda name, *args: {"name": "Alex"} if name == "auto_look" else {"low": False})
        conversation = SimpleNamespace(reply=lambda text: "Mir geht es gut.")
        with patch("builtins.input", side_effect=["Hallo", "Wie geht es dir?", "/ende"]), \
             patch("cosmobot.__main__.Personality", return_value=personality), \
             patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk"]), 0)
        self.assertIn("Lieblingsmensch", spoken[0])
        self.assertEqual(spoken[1], "Mir geht es gut.")

    def test_exploration_commands_are_explicit(self):
        for text in ("Erkunde ein bisschen", "Sei selbstständig", "Starte den Erkundungsmodus"):
            self.assertEqual(capability_command(text)[0], "explore_on")
        for text in ("Stopp", "Beende den Erkundungsmodus"):
            self.assertEqual(capability_command(text)[0], "explore_off")
        self.assertIsNone(capability_command("Erkunde nicht")[0])

    def test_exploration_checks_battery_and_location_and_turns_to_a_face(self):
        face = object()
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False)
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, battery_voltage=3.8,
                                world=SimpleNamespace(visible_faces=[face]),
                                turn_towards_face=lambda target: (calls.append(target), action)[1])
        util = SimpleNamespace(degrees=lambda n: n, distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.random.choice", return_value="look"):
            self.assertFalse(explore_step(robot, MotionControl())["paused"])
            self.assertEqual(calls, [face])
            for voltage, on_charger in ((3.4, False), (None, False), (3.8, True)):
                robot.battery_voltage = voltage
                robot.is_on_charger = on_charger
                self.assertTrue(explore_step(robot, MotionControl())["paused"])
        self.assertEqual(calls, [face])

    def test_exploration_stops_motors_when_safety_changes_during_motion(self):
        calls = []
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, battery_voltage=3.8,
                                world=SimpleNamespace(visible_faces=[]),
                                stop_all_motors=lambda: calls.append("stop"))

        class Action:
            is_running = True
            has_failed = False

            def abort(self):
                calls.append("abort")
                self.is_running = False

        def drive(*args, **kwargs):
            robot.is_cliff_detected = True
            return Action()

        robot.drive_straight = drive
        util = SimpleNamespace(degrees=lambda n: n, distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.random.choice", return_value="forward"):
            self.assertTrue(explore_step(robot, MotionControl())["paused"])
        self.assertEqual(calls, ["abort", "stop"])

    def test_exploration_interrupt_before_worker_starts_prevents_movement(self):
        class Input:
            def __init__(self):
                self.lines = queue.Queue()
            def __iter__(self):
                return self
            def __next__(self):
                item = self.lines.get(timeout=3)
                if item is None:
                    raise StopIteration
                return item

        blocked = threading.Event()
        release = threading.Event()
        stopped = threading.Event()
        calls = []

        def capability(robot, name, value=None):
            blocked.set()
            self.assertTrue(release.wait(2))
            return {"message": "ok"}

        def explore(robot, control):
            control.check()
            calls.append("move")
            return {"paused": False, "message": "ok"}

        robot = SimpleNamespace(abort_all_actions=lambda: None, stop_all_motors=stopped.set)
        stream = Input()
        output = io.StringIO()
        with patch("sys.stdin", stream), patch("cosmobot.sdk_worker.protocol_output", output), \
             patch("cosmobot.sdk_worker.robot_capability", side_effect=capability), \
             patch("cosmobot.sdk_worker.explore_step", side_effect=explore):
            worker = threading.Thread(target=serve, args=(robot,))
            worker.start()
            stream.lines.put('{"type":"capability","name":"battery"}\n')
            self.assertTrue(blocked.wait(2))
            stream.lines.put('{"type":"explore"}\n')
            stream.lines.put('{"type":"interrupt"}\n')
            self.assertTrue(stopped.wait(2))
            release.set()
            stream.lines.put('{"type":"close"}\n')
            stream.lines.put(None)
            worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(calls, [])
        self.assertIn('"interrupted": true', output.getvalue())

    def test_exploration_runs_after_idle_and_stop_pauses_it(self):
        calls = []
        robot = SimpleNamespace(
            say=lambda text: calls.append(("say", text)),
            say_acknowledgement=lambda text: calls.append(("ack", text)),
            capability=lambda name: {"low": False},
            explore_step=lambda: (calls.append(("explore",)) or {"paused": False}),
        )
        listener = SimpleNamespace()
        conversation = SimpleNamespace(client=object())
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=listener), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[io.BytesIO(b"audio"), IdleTick(), ExplorationStopped(), IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hey Cozmo, erkunde ein bisschen"), \
             patch("cosmobot.__main__.transcribe", return_value=""), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(calls.count(("explore",)), 1)
        self.assertTrue(any(call[0] == "ack" and "Pause" in call[1] for call in calls))

    def test_idle_actions_on_charger_use_voice_or_face_without_motor_tracks(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)
        robot = SimpleNamespace(is_on_charger=True, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, battery_voltage=3.8,
                                say_text=lambda text, **kwargs: (calls.append(("voice", text)), action)[1],
                                play_anim_trigger=lambda trigger, **kwargs: (calls.append(("animation", trigger, kwargs)), action)[1],
                                set_head_angle=lambda angle: self.fail("head must not move on charger"))
        triggers = SimpleNamespace(CodeLabBlink="blink", CodeLabCurious="curious", CodeLabHappy="happy", CodeLabSneeze="sneeze")
        anim = SimpleNamespace(Triggers=triggers)
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}):
            idle_step(robot, MotionControl(), "hum")
            idle_step(robot, MotionControl(), "blink")
            idle_step(robot, MotionControl(), "happy")
            idle_step(robot, MotionControl(), "sneeze")
            skipped = idle_step(robot, MotionControl(), "head_up")
        self.assertEqual([call[0] for call in calls], ["voice", "animation", "animation", "animation"])
        for call in calls[1:]:
            self.assertEqual(call[2], {"ignore_body_track": True, "ignore_head_track": True, "ignore_lift_track": True})
        self.assertIn("ausgelassen", skipped["message"])

    def test_idle_wait_logs_when_an_action_is_due(self):
        listener = SimpleNamespace(listen=lambda *args, **kwargs: io.BytesIO())
        with patch("cosmobot.__main__.random.uniform", return_value=42), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            listen_for_wake(listener, SimpleNamespace(), 6, idling=True)
        self.assertIn("42 Sekunden", output.getvalue())
        self.assertIn("ohne Ansprache", output.getvalue())
        with patch("cosmobot.__main__.random.uniform", return_value=42), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            listen_for_wake(listener, SimpleNamespace(), 6, idling=True, planned_action="stretch")
        self.assertIn("Geplant: sich strecken", output.getvalue())
        self.assertIn("Zustand wird vorher geprüft", output.getvalue())

    def test_quiet_wait_reports_how_to_resume_autonomous_actions(self):
        listener = SimpleNamespace(listen=lambda *args, **kwargs: io.BytesIO())
        robot = SimpleNamespace(idle_step=lambda kind: {})
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            listen_for_wake(listener, robot, 6, idling=False, exploring=False)
        self.assertIn("Eigenständige Aktionen sind aus", output.getvalue())
        self.assertIn("sei wieder lebendig", output.getvalue())

    def test_idle_actions_use_short_random_waits(self):
        listener = SimpleNamespace(listen=Mock(return_value=io.BytesIO()))
        with patch("cosmobot.__main__.random.random", return_value=0.5), \
             patch("cosmobot.__main__.random.uniform", return_value=7.5) as random_wait, \
             patch("sys.stdout", new_callable=io.StringIO):
            listen_for_wake(listener, SimpleNamespace(), 6, idling=True, planned_action="blink")
        random_wait.assert_called_once_with(5, 10)
        self.assertEqual(listener.listen.call_args.kwargs["idle_seconds"], 7.5)

    def test_idle_waits_mix_short_medium_and_longer_pauses(self):
        for roll, bounds in ((0.1, (3, 5)), (0.5, (5, 10)), (0.9, (10, 16))):
            with self.subTest(roll=roll), patch("cosmobot.__main__.random.random", return_value=roll), \
                 patch("cosmobot.__main__.random.uniform", return_value=bounds[0]) as random_wait:
                self.assertEqual(choose_idle_wait(), bounds[0])
                random_wait.assert_called_once_with(*bounds)

    def test_sleep_is_only_planned_after_a_longer_quiet_period(self):
        options_seen = []

        def choose(options):
            options_seen.append(options)
            return "sleep" if "sleep" in options else options[0]

        with patch("cosmobot.__main__.random.choice", side_effect=choose):
            self.assertNotEqual(choose_idle_action(False, True, None, 0, 0), "sleep")
            self.assertEqual(choose_idle_action(False, True, None, 0, 15), "sleep")
        self.assertNotIn("sleep", options_seen[0])
        self.assertIn("sleep", options_seen[1])

    def test_grumbling_animates_then_speaks_without_motor_tracks(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)
        robot = SimpleNamespace(
            play_anim_trigger=lambda trigger, **kwargs: (calls.append(("animation", trigger, kwargs)), action)[1],
            say_text=lambda text, **kwargs: (calls.append(("say", text, kwargs)), action)[1],
        )
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="frustrated"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.random.choice", return_value="Ach, verflixt noch mal!"):
            self.assertFalse(idle_step(robot, MotionControl(), "grumble")["failed"])
        self.assertEqual([call[0] for call in calls], ["animation", "say"])
        self.assertEqual(calls[0][2], {"ignore_body_track": True, "ignore_head_track": True, "ignore_lift_track": True})
        self.assertEqual(calls[1][1], "Ach, verflixt noch mal!")

    def test_interrupted_grumble_never_starts_the_spoken_phrase(self):
        control = MotionControl()
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False,
                                 wait_for_completed=lambda timeout: control.mark_stopped())
        robot = SimpleNamespace(play_anim_trigger=lambda *args, **kwargs: action,
                                say_text=lambda *args, **kwargs: calls.append("say"))
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="frustrated"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}):
            with self.assertRaises(MovementStopped):
                idle_step(robot, control, "grumble")
        self.assertEqual(calls, [])

    def test_grumble_voice_command_does_not_add_a_second_spoken_answer(self):
        calls = []
        robot = SimpleNamespace(grumble=lambda: (calls.append("grumble") or {"interrupted": False}),
                                say=lambda text: calls.append(("say", text)))
        with patch("builtins.input", side_effect=["schimpf mal", "/ende"]), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--roboter", "sdk"]), 0)
        self.assertEqual(calls, ["grumble"])
        self.assertIsNone(capability_command("schimpf nicht")[0])

    def test_explicit_english_phrase_is_spoken_on_request(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)
        robot = SimpleNamespace(play_anim_trigger=lambda *args, **kwargs: action,
                                say_text=lambda phrase, **kwargs: (calls.append(phrase), action)[1])
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="frustrated"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}):
            self.assertFalse(idle_step(robot, MotionControl(), "wtf")["failed"])
        self.assertEqual(calls, ["What the fuck?"])
        self.assertEqual(capability_command("Sag mal what the fuck!"), ("wtf", None))

    def test_english_phrase_command_uses_the_specific_robot_action(self):
        calls = []
        robot = SimpleNamespace(grumble=lambda **kwargs: (calls.append(kwargs) or {"interrupted": False}),
                                say=lambda text: calls.append(("say", text)))
        with patch("builtins.input", side_effect=["Sag what the fuck", "/ende"]), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--roboter", "sdk"]), 0)
        self.assertEqual(calls, [{"wtf": True}])

    def test_grumbling_only_becomes_an_idle_option_after_a_longer_wait(self):
        seen_options = []
        robot = SimpleNamespace(say=lambda text: None, capability=lambda name: {"low": False},
                                idle_step=lambda kind: {})

        def choose(options):
            seen_options.append(list(options))
            return "grumble" if "grumble" in options else options[0]

        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick()] * 5 + [KeyboardInterrupt()]), \
             patch("cosmobot.__main__.random.choice", side_effect=choose), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        for options in seen_options[:4]:
            self.assertNotIn("grumble", options)
            self.assertNotIn("comment", options)
        self.assertIn("grumble", seen_options[4])
        self.assertIn("comment", seen_options[4])
        self.assertNotIn("grumble", seen_options[5])
        self.assertNotIn("comment", seen_options[5])

    def test_idle_comment_uses_cozmos_voice(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)
        robot = SimpleNamespace(say_text=lambda phrase, **kwargs: (calls.append((phrase, kwargs)), action)[1])
        anim = SimpleNamespace(Triggers=SimpleNamespace())
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.random.choice", side_effect=lambda choices: choices[0]):
            self.assertFalse(idle_step(robot, MotionControl(), "comment")["failed"])
        self.assertIn("Piep", calls[0][0])
        self.assertTrue(calls[0][1]["use_cozmo_voice"])

    def test_idle_head_stops_when_robot_is_picked_up(self):
        calls = []
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, battery_voltage=3.8,
                                stop_all_motors=lambda: calls.append("stop"))

        class Action:
            is_running = True
            def abort(self):
                calls.append("abort")
                self.is_running = False

        def move_head(angle):
            robot.is_picked_up = True
            return Action()

        robot.set_head_angle = move_head
        anim = SimpleNamespace(Triggers=SimpleNamespace())
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}):
            self.assertTrue(idle_step(robot, MotionControl(), "head_up")["failed"])
        self.assertEqual(calls, ["abort", "stop"])

    def test_idle_actions_wait_for_idle_and_stop_command_pauses_them(self):
        calls = []
        robot = SimpleNamespace(
            say=lambda text: calls.append(("say", text)),
            say_acknowledgement=lambda text: calls.append(("ack", text)),
            capability=lambda name: {"low": False},
            idle_step=lambda kind: (calls.append(("idle", kind)) or {}),
        )
        conversation = SimpleNamespace(client=object())
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick(), IdleTick(), ExplorationStopped(), IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        idle_calls = [call for call in calls if call[0] == "idle"]
        self.assertEqual(len(idle_calls), 2)
        self.assertNotEqual(idle_calls[0][1], idle_calls[1][1])
        self.assertTrue(any(call[0] == "ack" and "Pause" in call[1] for call in calls))
        self.assertIn("Leerlauf:", output.getvalue())
        self.assertIn("Aktion abgeschlossen", output.getvalue())

    def test_idle_pool_includes_stretching_arm_movement_and_rocking(self):
        selected = []
        options_seen = []
        wanted = iter(("stretch", "arm", "rock", "hum"))
        robot = SimpleNamespace(say=lambda text: None, capability=lambda name: {"low": False},
                                idle_step=lambda kind: (selected.append(kind) or {}))

        def choose(options):
            options_seen.append(options)
            return next(wanted)

        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick(), IdleTick(), IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.random.choice", side_effect=choose), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(selected, ["stretch", "arm", "rock"])
        self.assertTrue({"stretch", "arm", "rock"}.issubset(set(options_seen[0])))

    def test_planned_idle_action_matches_the_action_actually_executed(self):
        selected = []
        robot = SimpleNamespace(say=lambda text: None, capability=lambda name: {"low": False},
                                idle_step=lambda kind: (selected.append(kind) or {}))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick(), KeyboardInterrupt()]) as listener, \
             patch("cosmobot.__main__.random.choice", side_effect=lambda options: "arm" if "arm" in options else options[0]), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(selected, ["arm"])
        self.assertEqual(listener.call_args_list[0].kwargs["planned_action"], "arm")

    def test_wake_word_during_sleep_resumes_the_conversation(self):
        calls = []
        def idle(kind):
            calls.append(("idle", kind))
            return {"interrupted": True, "interrupt_reason": "wake"} if kind == "sleep" else {}

        robot = SimpleNamespace(
            say=lambda text: calls.append(("say", text)),
            say_acknowledgement=lambda text: calls.append(("ack", text)),
            capability=lambda name: {"low": False}, idle_step=idle)
        conversation = SimpleNamespace(client=object(), reply=lambda text: "Hier bin ich.")
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick()] * 16 + [KeyboardInterrupt()]), \
             patch("cosmobot.__main__.random.choice", side_effect=lambda options: "sleep" if "sleep" in options else options[0]), \
             patch("cosmobot.__main__.transcribe", side_effect=["Wie geht es dir?", ""]), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertIn(("idle", "sleep"), calls)
        self.assertTrue(any(call[0] == "ack" and "noch einmal" in call[1] for call in calls))
        self.assertIn(("say", "Hier bin ich."), calls)

    def test_idle_can_be_disabled_and_reenabled_by_voice(self):
        calls = []
        robot = SimpleNamespace(
            say=lambda text: calls.append(("say", text)),
            capability=lambda name: {"low": False},
            idle_step=lambda kind: (calls.append(("idle", kind)) or {}),
        )
        conversation = SimpleNamespace(client=object())
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[io.BytesIO(b"audio"), IdleTick(), io.BytesIO(b"audio"), IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", side_effect=["Hey Cozmo, sei ruhig", "Hey Cozmo, sei wieder lebendig"]), \
             patch("cosmobot.__main__.transcribe", return_value=""), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(sum(call[0] == "idle" for call in calls), 1)
        self.assertTrue(any(call[0] == "say" and "ruhig" in call[1] for call in calls))
        self.assertTrue(any(call[0] == "say" and "lebendig" in call[1] for call in calls))

    def test_idle_actions_pause_when_battery_is_low(self):
        calls = []
        robot = SimpleNamespace(say=lambda text: calls.append(("say", text)),
                                capability=lambda name: {"low": True},
                                idle_step=lambda kind: calls.append(("idle", kind)))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertFalse(any(call[0] == "idle" for call in calls))

    def test_pickup_reaction_runs_once_while_waiting(self):
        calls = []
        pending = [False]
        polls = [0]

        def poll():
            polls[0] += 1
            if polls[0] == 1:
                pending[0] = True

        def take():
            value = pending[0]
            pending[0] = False
            return value

        robot = SimpleNamespace(say=lambda text: None, capability=lambda name: {"low": False},
                                idle_step=lambda kind: {}, poll_pickup=poll, take_pickup_event=take,
                                pickup_reaction=lambda: (calls.append("pickup") or {"message": "Fertig."}))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=KeyboardInterrupt()), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(calls, ["pickup"])
        self.assertIn("Hochheben erkannt", output.getvalue())

    def test_new_visible_person_gets_a_happy_reaction(self):
        calls = []
        robot = SimpleNamespace(say=lambda text: None, capability=lambda name: {"low": False},
                                idle_step=lambda kind: (calls.append(kind) or {}))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[PersonDetected(), KeyboardInterrupt()]), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(calls, ["happy"])
        self.assertIn("Person erkannt: Reaktion abgeschlossen", output.getvalue())

    def test_failed_pickup_reaction_returns_to_listening(self):
        robot = SimpleNamespace(
            say=lambda text: None, capability=lambda name: {"low": False}, idle_step=lambda kind: {},
            poll_pickup=lambda: None, take_pickup_event=Mock(side_effect=[True, False]),
            pickup_reaction=lambda: {"failed": True, "message": "Reaktion nicht verfügbar."})
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=KeyboardInterrupt()) as listen, \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertIn("Hochheben: Reaktion nicht verfügbar.", output.getvalue())
        listen.assert_called_once()

    def test_pickup_during_movement_still_triggers_reaction(self):
        calls = []
        pending = [False]
        robot = SimpleNamespace(
            say=lambda text: calls.append(("say", text)),
            say_acknowledgement=lambda text: calls.append(("ack", text)),
            capability=lambda name: {"low": False}, idle_step=lambda kind: {},
            poll_pickup=lambda: None,
            pickup_reaction=lambda: (calls.append(("pickup",)) or {}),
            last_move_interrupted=False, last_move_succeeded=False,
            last_move_interrupt_reason=None,
        )

        def move(direction):
            robot.last_move_interrupted = True
            robot.last_move_interrupt_reason = "pickup"
            pending[0] = True
            return "Angehalten."

        def take():
            value = pending[0]
            pending[0] = False
            return value

        robot.move = move
        robot.take_pickup_event = take
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[io.BytesIO(b"audio"), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hey Cozmo, fahr vor"), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertIn(("pickup",), calls)
        self.assertIn("Hochheben: Reaktion abgeschlossen.", output.getvalue())

    def test_quiet_mode_discards_pickup_reactions(self):
        pending = [False]
        polls = [0]
        reaction = Mock(return_value={})

        def poll():
            polls[0] += 1
            if polls[0] == 2:
                pending[0] = True

        def take():
            value = pending[0]
            pending[0] = False
            return value

        robot = SimpleNamespace(say=lambda text: None, capability=lambda name: {"low": False},
                                idle_step=lambda kind: {}, poll_pickup=poll, take_pickup_event=take,
                                pickup_reaction=reaction)
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[io.BytesIO(b"audio"), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hey Cozmo, sei ruhig"), \
             patch("cosmobot.__main__.transcribe", return_value=""), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        reaction.assert_not_called()

    def test_idle_wake_interrupt_reopens_conversation(self):
        calls = []
        robot = SimpleNamespace(
            say=lambda text: calls.append(("say", text)),
            say_acknowledgement=lambda text: calls.append(("ack", text)),
            capability=lambda name: {"low": False},
            idle_step=lambda kind: {"interrupted": True, "interrupt_reason": "wake"},
        )
        conversation = SimpleNamespace(client=object(), reply=lambda text: "Hier bin ich.")
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe", side_effect=["Wie geht es dir?", ""]), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertTrue(any(call[0] == "ack" and "noch einmal" in call[1] for call in calls))
        self.assertIn(("say", "Hier bin ich."), calls)

    def test_exploration_monitor_recognizes_wake_and_stop(self):
        class Stream:
            def __init__(self, **kwargs):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def read(self, size):
                return b"\x00\x00" * size, False

        for phrase, reason in (("hallo cozmo", "wake"), ("stopp", "stop")):
            recognizer = SimpleNamespace(AcceptWaveform=lambda block: True,
                                         Result=lambda: __import__("json").dumps({"text": phrase}))
            listener = WakeListener.__new__(WakeListener)
            listener.sounddevice = SimpleNamespace(RawInputStream=Stream)
            listener.vosk = SimpleNamespace(KaldiRecognizer=lambda *args: recognizer)
            listener.model = object()
            heard = []
            listener.listen_for_exploration_interrupt(threading.Event(), heard.append)
            self.assertEqual(heard, [reason])

    def test_exploration_wake_interrupt_returns_to_conversation(self):
        calls = []
        robot = SimpleNamespace(
            say=lambda text: calls.append(("say", text)),
            say_acknowledgement=lambda text: calls.append(("ack", text)),
            capability=lambda name: {"low": False},
            explore_step=lambda: {"interrupted": True, "interrupt_reason": "wake"},
        )
        conversation = SimpleNamespace(client=object(), reply=lambda text: "Hier bin ich.")
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[io.BytesIO(b"audio"), IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hey Cozmo, erkunde ein bisschen"), \
             patch("cosmobot.__main__.transcribe", side_effect=["", "Wie geht es dir?", ""]), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertTrue(any(call[0] == "ack" and "noch einmal" in call[1] for call in calls))
        self.assertIn(("say", "Hier bin ich."), calls)

    def test_joke_laughter_follows_completed_answers_and_not_interrupted_ones(self):
        calls = []

        class Robot:
            def capability(self, name):
                return {}

            def say(self, text):
                calls.append(("say", text))
                return text == "Unterbrochener Witz"

            def laugh(self):
                calls.append(("laugh",))
                return False

        conversation = SimpleNamespace(reply=lambda text: {
            "Erzähl mir einen Witz": "Erster Witz",
            "Noch einen": "Zweiter Witz",
            "Was ist ein Witz?": "Eine Erklärung",
            "Erzähl einen Witz": "Unterbrochener Witz",
        }[text])
        with patch("builtins.input", side_effect=["Erzähl mir einen Witz", "Noch einen", "Was ist ein Witz?", "Erzähl einen Witz", "/ende"]), \
             patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(Robot())), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk"]), 0)
        self.assertEqual(calls, [("say", "Erster Witz"), ("laugh",),
                                 ("say", "Zweiter Witz"), ("laugh",),
                                 ("say", "Eine Erklärung"), ("say", "Unterbrochener Witz")])

    def test_interrupted_laughter_does_not_mark_the_completed_joke_as_interrupted(self):
        conversation = SimpleNamespace(reply=lambda text: "Ein Witz.", mark_interrupted=Mock())
        robot = SimpleNamespace(say=lambda text: False, laugh=lambda: True,
                                capability=lambda name: {"low": False})
        with patch("builtins.input", side_effect=["Erzähl mir einen Witz", "/ende"]), \
             patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk"]), 0)
        conversation.mark_interrupted.assert_not_called()

    def test_sdk_thinking_face_stops_before_speech(self):
        calls = []

        class Action:
            is_running = True
            has_failed = False

            def abort(self):
                calls.append("stop")

            def wait_for_completed(self, timeout):
                calls.append("wait")

        class Robot:
            def display_oled_face_image(self, image, duration):
                calls.append("face")
                return Action()

            def say_text(self, text, use_cozmo_voice, duration_scalar):
                calls.append("say")
                self.duration_scalar = duration_scalar
                return Action()

        fake_oled = SimpleNamespace(convert_image_to_screen_data=lambda image: b"face")
        stream = io.StringIO('{"type":"thinking_start"}\n{"type":"thinking_stop"}\n{"type":"say","text":"Hallo"}\n{"type":"close"}\n')
        output = io.StringIO()
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(oled_face=fake_oled), "cozmo.oled_face": fake_oled}), \
             patch("sys.stdin", stream), patch("cosmobot.sdk_worker.protocol_output", output):
            serve(Robot())
        self.assertEqual(calls, ["face", "stop", "wait", "say", "wait"])
        self.assertNotIn('"ok": false', output.getvalue())

    def test_listening_raises_head_off_charger_without_driving(self):
        calls = []

        class Action:
            is_running = False

        class Robot:
            is_on_charger = False
            is_picked_up = False
            is_falling = False

            def display_oled_face_image(self, image, duration):
                return Action()

            def set_head_angle(self, angle, in_parallel):
                calls.append((angle, in_parallel))
                return Action()

        oled = SimpleNamespace(convert_image_to_screen_data=lambda image: b"face")
        util = SimpleNamespace(degrees=lambda angle: angle)
        stream = io.StringIO('{"type":"listening_start"}\n{"type":"listening_stop"}\n{"type":"close"}\n')
        output = io.StringIO()
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(oled_face=oled, util=util), "cozmo.oled_face": oled, "cozmo.util": util}), \
             patch("sys.stdin", stream), patch("cosmobot.sdk_worker.protocol_output", output):
            serve(Robot())
        self.assertEqual(calls, [(30, True)])
        self.assertNotIn('"ok": false', output.getvalue())

    def test_sdk_worker_sends_short_text_chunks_and_filters_emoji(self):
        class Action:
            has_failed = False

            def wait_for_completed(self, timeout):
                self.timeout = timeout

        class Robot:
            def __init__(self):
                self.utterances = []

            def say_text(self, text, use_cozmo_voice, duration_scalar):
                self.utterances.append((text, use_cozmo_voice, duration_scalar))
                return Action()

        robot = Robot()
        question = "Äpfel " * 80 + "🤖"
        stream = io.StringIO('{"type":"say","text":' + __import__("json").dumps(question) + '}\n{"type":"close"}\n')
        output = io.StringIO()
        with patch("sys.stdin", stream), patch("cosmobot.sdk_worker.protocol_output", output):
            serve(robot)
        self.assertIn('"status": "ready"', output.getvalue())
        self.assertIn('"ok": true', output.getvalue())
        self.assertTrue(all(len(text.encode("utf-8")) <= 200 and robot_voice and speed == 1.12 for text, robot_voice, speed in robot.utterances))
        self.assertEqual(" ".join(text for text, _, _ in robot.utterances), "Äpfel " * 79 + "Äpfel")
        self.assertEqual("".join(split_text("ü" * 120)), "ü" * 120)

    def test_api_key_file_takes_precedence_and_empty_file_uses_environment(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"OPENAI_API_KEY": "environment-key"}):
            path = Path(directory) / ".env"
            path.write_text('OPENAI_API_KEY="file-key"\n', encoding="utf-8")
            self.assertEqual(get_api_key(path), "file-key")
            path.write_text("OPENAI_API_KEY=\n", encoding="utf-8")
            self.assertEqual(get_api_key(path), "environment-key")

    def test_history_is_bounded_and_only_successful_turns_are_kept(self):
        responses = Responses()
        conversation = OpenAIConversation(SimpleNamespace(responses=responses), max_turns=2)
        for text in ("eins", "zwei", "drei"):
            self.assertEqual(conversation.reply(text), "Hallo!")
        self.assertEqual([item["content"] for item in conversation.history], ["zwei", "Hallo!", "drei", "Hallo!"])
        self.assertFalse(responses.calls[-1]["store"])
        responses.answer = " "
        with self.assertRaises(RuntimeError):
            conversation.reply("fehlgeschlagen")
        self.assertEqual(len(conversation.history), 4)
        self.assertNotIn("fehlgeschlagen", str(conversation.history))

    def test_ai_answer_can_choose_a_bounded_expression_without_leaking_json_into_speech(self):
        responses = Responses()
        responses.answer = '{"answer":"Das freut mich!","expression":"happy"}'
        conversation = OpenAIConversation(SimpleNamespace(responses=responses))
        self.assertEqual(conversation.reply("Wie geht es dir?"), "Das freut mich!")
        self.assertEqual(conversation.last_expression, "happy")
        self.assertEqual(conversation.history[-1]["content"], "Das freut mich!")
        self.assertEqual(responses.calls[0]["text"]["format"]["type"], "json_schema")

        responses.answer = '{"answer":"Hallo!","expression":"drive"}'
        with self.assertRaises(RuntimeError):
            conversation.reply("Hallo")

    def test_ai_answer_uses_expressive_speech_when_supported(self):
        conversation = SimpleNamespace(client=object(), last_expression="curious", reply=lambda text: "Das ist spannend!")
        robot = SimpleNamespace(say=Mock(), say_expressive=Mock(return_value=False))
        with patch("builtins.input", side_effect=["Erzähl mir etwas", "/ende"]), \
             patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk"]), 0)
        robot.say_expressive.assert_called_once_with("Das ist spannend!", "curious")
        robot.say.assert_not_called()

    def test_demo_can_run_without_external_services(self):
        with patch("builtins.input", side_effect=["Hallo", "/ende"]), patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main([]), 0)
        self.assertIn("Piep! Du hast gesagt: Hallo", out.getvalue())

    def test_voice_turn_transcribes_then_answers(self):
        responses = Responses()
        conversation = OpenAIConversation(SimpleNamespace(responses=responses))
        with patch("builtins.input", side_effect=["", "/ende"]), \
             patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.transcribe", return_value="Wie geht es dir?") as transcribe, \
             patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main(["--ki", "openai", "--eingabe", "sprache"]), 0)
        transcribe.assert_called_once_with(conversation.client, 6)
        self.assertIn("Cozmo: Hallo!", out.getvalue())
        self.assertEqual(responses.calls[0]["input"][-1]["content"], "Wie geht es dir?")

    def test_automatic_mode_ignores_silence_and_responds_without_enter(self):
        responses = Responses()
        conversation = OpenAIConversation(SimpleNamespace(responses=responses))
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.transcribe", side_effect=[NoSpeechDetected(), "Hallo", KeyboardInterrupt()]) as transcribe, \
             patch("cosmobot.__main__.time.sleep"), \
             patch("builtins.input", side_effect=AssertionError("automatic mode must not ask for input")), \
             patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main(["--ki", "openai", "--eingabe", "automatisch"]), 0)
        self.assertEqual(transcribe.call_count, 3)
        self.assertEqual(len(responses.calls), 1)
        self.assertIn("Cozmo: Hallo!", out.getvalue())

    def test_wake_mode_captures_question_without_enter(self):
        responses = Responses()
        conversation = OpenAIConversation(SimpleNamespace(responses=responses))
        listener = SimpleNamespace(listen=lambda seconds, on_wake=None, idle_seconds=None: io.BytesIO(b"audio"))
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.WakeListener", return_value=listener), \
             patch("cosmobot.__main__.transcribe_recording", side_effect=["Hallo Cosmo, wie geht es dir?", KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe", side_effect=NoSpeechDetected()), \
             patch("cosmobot.__main__.time.sleep"), \
             patch("builtins.input", side_effect=AssertionError("must not ask for input")), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(responses.calls[0]["input"][-1]["content"], "wie geht es dir?")
        self.assertEqual(strip_wake("Hey Kosmos!"), "")
        for phrase in ("Hey Cozmo, verpiss dich", "Hallo Cosmo, fahr zum Dock", "hey kosmos"):
            self.assertIsNotNone(WAKE.search(phrase))
        self.assertEqual(movement_command(strip_wake("Hey Cozmo, verpiss dich")), "dock")

    def test_followup_does_not_need_wake_word_and_times_out_to_wake_listening(self):
        responses = Responses()
        conversation = OpenAIConversation(SimpleNamespace(responses=responses))
        listener = SimpleNamespace(listen=lambda seconds, on_wake=None, idle_seconds=None: io.BytesIO(b"audio"))
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.WakeListener", return_value=listener), \
             patch("cosmobot.__main__.transcribe_recording", side_effect=["Hallo Cozmo, wie geht es dir?", KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe", side_effect=["Mir geht es auch gut", NoSpeechDetected()]) as transcribe, \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(len(responses.calls), 2)
        self.assertEqual(responses.calls[-1]["input"][-1]["content"], "Mir geht es auch gut")
        self.assertEqual(transcribe.call_count, 2)

    def test_empty_followup_reports_return_to_wake_listening(self):
        responses = Responses()
        conversation = OpenAIConversation(SimpleNamespace(responses=responses))
        listener = SimpleNamespace(listen=lambda seconds, on_wake=None, idle_seconds=None: io.BytesIO(b"audio"))
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.WakeListener", return_value=listener), \
             patch("cosmobot.__main__.transcribe_recording", side_effect=["Hallo Cozmo, wie geht es dir?", KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe", return_value=""), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main(["--ki", "openai", "--eingabe", "aktivierung"]), 0)
        self.assertIn("Keine Sprache erkannt. Ich warte wieder auf 'Hallo Cozmo'.", out.getvalue())
        self.assertEqual(len(responses.calls), 1)

    def test_keyword_by_itself_opens_the_followup_window_for_a_command(self):
        responses = Responses()
        conversation = OpenAIConversation(SimpleNamespace(responses=responses))
        listener = SimpleNamespace(listen=lambda seconds, on_wake=None, idle_seconds=None: io.BytesIO(b"audio"))
        spoken = []
        robot = SimpleNamespace(move=lambda direction: "Bewegt: " + direction, say=spoken.append)
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=listener), \
             patch("cosmobot.__main__.transcribe_recording", side_effect=["Hey Cozmo", KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe", side_effect=["Fahr zur Station", NoSpeechDetected()]) as transcribe, \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(spoken, ["Ja?", "Bewegt: dock"])
        self.assertEqual(transcribe.call_args_list[0].kwargs["wait_seconds"], 12)

    def test_interrupted_answer_waits_for_wake_word_instead_of_followup(self):
        responses = Responses()
        conversation = OpenAIConversation(SimpleNamespace(responses=responses))
        listener = SimpleNamespace(listen=lambda seconds, on_wake=None, idle_seconds=None: io.BytesIO(b"audio"))
        robot = SimpleNamespace(say=lambda answer: True)
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=__import__("contextlib").nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=listener), \
             patch("cosmobot.__main__.transcribe_recording", side_effect=["Hallo Cozmo, wie geht es dir?", KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe", side_effect=AssertionError("must wait for wake word")), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertIn("unterbrochen", conversation.history[-1]["content"])

    def test_wake_listener_preserves_pre_activation_audio_and_stops_after_pause(self):
        silence = b"\x00\x00" * 1600
        speech = struct.pack("<h", 1000) * 1600

        class Stream:
            def __init__(self, **kwargs):
                self.blocks = iter([speech, speech] + [silence] * 12)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, size):
                return next(self.blocks), False

        class Recognizer:
            def __init__(self, *args):
                pass

            def AcceptWaveform(self, block):
                return False

            def PartialResult(self):
                return '{"partial": "hallo kosmo"}'

        listener = WakeListener.__new__(WakeListener)
        listener.sounddevice = SimpleNamespace(RawInputStream=Stream)
        listener.vosk = SimpleNamespace(KaldiRecognizer=Recognizer)
        listener.model = object()
        callbacks = []
        with listener.listen(12, on_wake=lambda: callbacks.append("wake")) as result, wave.open(result, "rb") as recording:
            self.assertEqual(recording.readframes(recording.getnframes()), speech + speech + silence * 12)
        self.assertEqual(callbacks, ["wake"])


class RecordingTests(unittest.TestCase):
    def test_followup_accepts_quiet_speech_after_a_short_noise(self):
        silence = struct.pack("<h", 0) * 1600
        click = struct.pack("<h", 1000) * 1600
        soft_speech = struct.pack("<h", 160) * 1600

        class Stream:
            def __init__(self, **kwargs):
                self.blocks = iter([click, silence, silence] + [soft_speech] * 3 + [silence] * 12)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, size):
                return next(self.blocks), False

        with patch.dict(os.environ, {"COSMOBOT_MIC_THRESHOLD": "140"}), \
             record_wav(6, SimpleNamespace(RawInputStream=Stream), wait_seconds=2) as result, \
             wave.open(result, "rb") as recording:
            data = recording.readframes(recording.getnframes())
        self.assertIn(soft_speech * 3, data)

    def test_audio_priority_suppresses_display_only_and_restores_state_on_error(self):
        class Display:
            pass

        sent = []
        connection = SimpleNamespace(send=sent.append)
        controller = SimpleNamespace(procedural_face_enabled=True)
        client = SimpleNamespace(conn=connection, anim_controller=controller)
        client.enable_procedural_face = lambda value: setattr(controller, "procedural_face_enabled", value)
        pycozmo = SimpleNamespace(protocol_encoder=SimpleNamespace(DisplayImage=Display))
        with self.assertRaisesRegex(RuntimeError, "test"):
            with prioritize_audio(client, pycozmo):
                self.assertFalse(controller.procedural_face_enabled)
                connection.send(Display())
                connection.send("audio")
                raise RuntimeError("test")
        connection.send("after")
        self.assertEqual(sent, ["audio", "after"])
        self.assertTrue(controller.procedural_face_enabled)

    def test_emoji_are_removed_from_speech_without_losing_words_or_numbers(self):
        self.assertEqual(speech_text("Hallo 🤖! Ich bin 2 Jahre alt. ❤️ 👨‍👩‍👧 1️⃣"), "Hallo! Ich bin 2 Jahre alt.")
        self.assertEqual(speech_text("🤖❤️"), "")

    def test_padding_preserves_audio_and_adds_silence_at_both_ends(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / "source.wav", Path(directory) / "padded.wav"
            create_tone(source)
            pad_audio(source, target, lead=0.4, tail=0.6)
            with wave.open(str(target), "rb") as audio:
                self.assertEqual(audio.getnframes(), 44100)
                data = audio.readframes(audio.getnframes())
            self.assertEqual(data[:8820 * 2], b"\0\0" * 8820)
            self.assertTrue(any(data[8820 * 2: (8820 + 22050) * 2]))
            self.assertEqual(data[-13230 * 2:], b"\0\0" * 13230)

    def test_recording_is_a_mono_16_bit_wav(self):
        class Microphone:
            def RawInputStream(self, **kwargs):
                self.options = kwargs
                self.blocks = iter([b"\0\0" * 1600] * 2 + [b"\xe8\x03" * 1600] * 3 + [b"\0\0" * 1600] * 12)
                return self

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, frames):
                self.frames = frames
                return next(self.blocks), False

        device = Microphone()
        recording = record_wav(6, device)
        with wave.open(recording, "rb") as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()), (1, 2, 16000, 27200))
        self.assertEqual(device.frames, 1600)
        self.assertEqual(device.options["dtype"], "int16")

    def test_speech_for_cozmo_is_22khz_mono_and_temporary(self):
        class RobotClient:
            def __init__(self):
                self.conn = SimpleNamespace(send=lambda packet: None)
                self.anim_controller = SimpleNamespace(procedural_face_enabled=True)

            def enable_procedural_face(self, enabled):
                self.anim_controller.procedural_face_enabled = enabled

            def play_audio(self, path):
                self.path = path
                with wave.open(path, "rb") as wav:
                    self.format = (wav.getnchannels(), wav.getsampwidth(), wav.getframerate())
                    self.frames = wav.getnframes()

            def wait_for(self, event, timeout):
                self.waited = (event, timeout)

        client = RobotClient()
        event = object()
        robot = CozmoRobot(client, SimpleNamespace(event=SimpleNamespace(EvtAudioCompleted=event), protocol_encoder=SimpleNamespace(DisplayImage=type("Display", (), {}))))
        def fake_synthesis(command, **kwargs):
            if command[0].endswith("afconvert"):
                with wave.open(command[-1], "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(22050)
                    wav.writeframes(b"\0\0" * 100)

        with patch.dict(os.environ, {"COSMOBOT_PITCH": "1.0", "COSMOBOT_ROBOTIC": "0"}), patch("sys.stdout", new_callable=io.StringIO), patch("cosmobot.robot.subprocess.run", side_effect=fake_synthesis):
            robot.say("Hallo!")
        self.assertEqual(client.format, (1, 2, 22050))
        self.assertGreater(client.frames, 0)
        self.assertEqual(client.waited, (event, 60.0))
        self.assertFalse(os.path.exists(client.path))

    def test_silent_synthesis_is_reported_instead_of_sending_empty_audio(self):
        client = SimpleNamespace(play_audio=lambda path: self.fail("empty audio must not be sent"))
        robot = CozmoRobot(client, SimpleNamespace())

        def fake_synthesis(command, **kwargs):
            if command[0].endswith("afconvert"):
                with wave.open(command[-1], "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(22050)

        with patch.dict(os.environ, {"COSMOBOT_PITCH": "1.0", "COSMOBOT_ROBOTIC": "0"}), patch("sys.stdout", new_callable=io.StringIO), patch("cosmobot.robot.subprocess.run", side_effect=fake_synthesis):
            with self.assertRaisesRegex(RuntimeError, "keine Audiodaten"):
                robot.say("Hallo!")

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
    def test_pitch_increases_without_significantly_changing_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "original.wav"
            shifted = Path(directory) / "shifted.wav"
            create_tone(original)
            raise_pitch(original, shifted, 1.18)
            with wave.open(str(shifted), "rb") as audio:
                self.assertEqual((audio.getnchannels(), audio.getsampwidth(), audio.getframerate()), (1, 2, 22050))
                samples = struct.unpack(f"<{audio.getnframes()}h", audio.readframes(audio.getnframes()))
            self.assertTrue(19000 < len(samples) < 25000)
            crossings = sum(a <= 0 < b for a, b in zip(samples, samples[1:]))
            self.assertGreater(crossings, 480)


if __name__ == "__main__":
    unittest.main()
