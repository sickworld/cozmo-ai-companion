import io
import json
import queue
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cosmobot.sdk_worker import MotionControl, gesture_during_speech, serve


class SpeechGestureTests(unittest.TestCase):
    def test_head_and_lift_move_in_parallel_only_while_speech_is_active(self):
        calls = []
        lift_started = threading.Event()
        finished = threading.Event()
        action = SimpleNamespace(is_running=False)
        robot = SimpleNamespace(
            battery_voltage=4.0, is_on_charger=False, is_picked_up=False, is_falling=False,
            is_cliff_detected=False, is_carrying_block=False,
            head_angle=SimpleNamespace(degrees=10), lift_ratio=0.4,
            set_head_angle=lambda target, **kw: (calls.append(("head", target, kw)) or action),
            set_lift_height=lambda target, **kw: (calls.append(("lift", target, kw)), lift_started.set(), action)[2],
        )
        util = SimpleNamespace(degrees=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            thread = threading.Thread(target=gesture_during_speech, args=(robot, MotionControl(), finished, "happy"))
            thread.start()
            self.assertTrue(lift_started.wait(2))
            finished.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual([call[0] for call in calls], ["head", "lift"])
        self.assertTrue(all(call[2]["in_parallel"] for call in calls))
        self.assertLessEqual(abs(calls[0][1] - 10), 6)
        self.assertLessEqual(abs(calls[1][1] - 0.4), 0.16)

    def test_gestures_do_not_start_when_robot_is_on_charger(self):
        robot = SimpleNamespace(battery_voltage=4.0, is_on_charger=True,
                                set_head_angle=lambda *args, **kwargs: self.fail("head moved"))
        util = SimpleNamespace(degrees=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            gesture_during_speech(robot, MotionControl(), threading.Event(), "talk")

    def test_pickup_during_a_gesture_aborts_it_and_stops_motors(self):
        started = threading.Event()
        calls = []
        action = SimpleNamespace(is_running=True, abort=lambda: calls.append("abort"))
        robot = SimpleNamespace(
            battery_voltage=4.0, is_on_charger=False, is_picked_up=False, is_falling=False,
            is_cliff_detected=False, is_carrying_block=False,
            head_angle=SimpleNamespace(degrees=10), lift_ratio=0.4,
            set_head_angle=lambda *args, **kwargs: (started.set() or action),
            stop_all_motors=lambda: calls.append("stop"),
        )
        util = SimpleNamespace(degrees=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            thread = threading.Thread(target=gesture_during_speech, args=(robot, MotionControl(), threading.Event(), "talk"))
            thread.start()
            self.assertTrue(started.wait(2))
            robot.is_picked_up = True
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(calls, ["abort", "stop"])

    def test_stopping_expressive_speech_cancels_motors_and_later_chunks(self):
        class Input:
            def __init__(self):
                self.lines = queue.Queue()
            def __iter__(self):
                return self
            def __next__(self):
                line = self.lines.get(timeout=3)
                if line is None:
                    raise StopIteration
                return line

        speech_started = threading.Event()
        gesture_started = threading.Event()
        stopped = threading.Event()
        motion_action = SimpleNamespace(is_running=False)

        class Speech:
            is_running = True
            has_failed = False
            def wait_for_completed(self, timeout):
                speech_started.set()
                if not stopped.wait(2):
                    raise RuntimeError("speech was not stopped")

        class Robot:
            battery_voltage = 4.0
            is_on_charger = is_picked_up = is_falling = is_cliff_detected = is_carrying_block = False
            head_angle = SimpleNamespace(degrees=10)
            lift_ratio = 0.4
            def __init__(self):
                self.calls = []
            def say_text(self, text, **kwargs):
                self.calls.append("say")
                return Speech()
            def set_head_angle(self, *args, **kwargs):
                self.calls.append("head")
                gesture_started.set()
                return motion_action
            def set_lift_height(self, *args, **kwargs):
                self.calls.append("lift")
                return motion_action
            def abort_all_actions(self):
                self.calls.append("abort")
                stopped.set()
            def stop_all_motors(self):
                self.calls.append("stop")

        robot = Robot()
        source = Input()
        output = io.StringIO()
        util = SimpleNamespace(degrees=lambda value: value)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("sys.stdin", source), patch("cosmobot.sdk_worker.protocol_output", output):
            worker = threading.Thread(target=serve, args=(robot,))
            worker.start()
            source.lines.put(json.dumps({"type": "say", "text": "Hallo " * 100, "expression": "happy"}) + "\n")
            self.assertTrue(speech_started.wait(2))
            self.assertTrue(gesture_started.wait(2))
            source.lines.put('{"type":"interrupt"}\n')
            self.assertTrue(stopped.wait(2))
            source.lines.put('{"type":"close"}\n')
            source.lines.put(None)
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(robot.calls.count("say"), 1)
        self.assertNotIn("lift", robot.calls[robot.calls.index("abort") + 1:])
        self.assertIn('"interrupted": true', output.getvalue())


if __name__ == "__main__":
    unittest.main()
