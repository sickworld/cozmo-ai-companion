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
from cosmobot.robot import CozmoRobot, pad_audio, prioritize_audio, raise_pitch, speech_text
from cosmobot.sdk_worker import MotionControl, MovementStopped, SDKDisconnected, dock_robot, find_charger, move_robot, robot_capability, serve, split_text
from cosmobot.voice import NoSpeechDetected, record_wav
from cosmobot.wakeword import IdleTick, WAKE, WakeListener, strip_wake
from cosmobot.__main__ import main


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
        self.assertTrue(robot_capability(robot, "battery")["low"])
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
                               ("fahr zum Dock", "dock"), ("fahr zur Station", "dock"), ("Fahrt zur Station.", "dock"), ("fahr zur Ladestation", "dock"), ("fahr nach Hause", "dock"),
                               ("dreh dich einmal im Kreis", "spin"), ("tanz und beatboxe", "dance"), ("beatboxen und tanzen", "dance"),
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
                     "sing kein Kinderlied", "sing nicht"]:
            self.assertIsNone(movement_command(text))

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
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--roboter", "sdk"]), 0)
        self.assertEqual(spoken, ["Bewegt: forward"])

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
