import unittest
import io
import json
import queue
import threading
from types import SimpleNamespace
from unittest.mock import patch

from cosmobot.sdk_worker import MotionControl, MovementStopped, PersonMonitor, PickupMonitor, idle_step, serve
from cosmobot.sdk_robot import SDKRobot
from cosmobot.__main__ import listen_for_wake
from cosmobot.wakeword import PersonDetected, PickupDetected, WakeListener


class PickupAndSleepTests(unittest.TestCase):
    def test_person_detection_requires_a_new_sighting_and_respects_cooldown(self):
        now = [0]
        monitor = PersonMonitor(clock=lambda: now[0], cooldown=45, absence=3)
        self.assertTrue(monitor.observe(True))
        self.assertFalse(monitor.observe(True))
        now[0] = 2
        self.assertFalse(monitor.observe(False))
        self.assertFalse(monitor.observe(True))
        now[0] = 6
        self.assertFalse(monitor.observe(False))
        now[0] = 46
        self.assertTrue(monitor.observe(True))
        self.assertFalse(monitor.observe(True))

    def test_pickup_fires_once_per_hold_and_waits_until_falling_ends(self):
        now = [0]
        monitor = PickupMonitor(clock=lambda: now[0], cooldown=8)
        self.assertTrue(monitor.update(True, True))
        self.assertFalse(monitor.take())
        self.assertFalse(monitor.update(True, False))
        self.assertTrue(monitor.take())
        monitor.update(True, False)
        self.assertFalse(monitor.take())
        monitor.update(False, False)
        now[0] = 9
        self.assertTrue(monitor.update(True, False))
        self.assertTrue(monitor.take())

    def test_pickup_and_sleep_do_not_use_motor_animation_tracks(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)
        robot = SimpleNamespace(
            play_anim_trigger=lambda trigger, **kwargs: (calls.append(("face", trigger, kwargs)), action)[1],
            say_text=lambda text, **kwargs: (calls.append(("say", text)), action)[1],
        )
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="angry", CodeLabSleep="sleep"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict("sys.modules", {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.random.choice", side_effect=lambda choices: choices[0]):
            self.assertFalse(idle_step(robot, MotionControl(), "pickup")["failed"])
            self.assertFalse(idle_step(robot, MotionControl(), "sleep")["failed"])
        self.assertEqual(calls[0], ("face", "angry", {"ignore_body_track": True, "ignore_head_track": True, "ignore_lift_track": True}))
        self.assertIn("runter", calls[1][1])
        self.assertEqual(calls[2], ("face", "sleep", {"loop_count": 3, "ignore_body_track": True, "ignore_head_track": True, "ignore_lift_track": True}))

    def test_sleep_animation_stops_on_interrupt(self):
        control = MotionControl()
        action = SimpleNamespace(is_running=False, has_failed=False,
                                 wait_for_completed=lambda timeout: control.mark_stopped())
        robot = SimpleNamespace(play_anim_trigger=lambda *args, **kwargs: action)
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabSleep="sleep"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict("sys.modules", {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}):
            with self.assertRaises(MovementStopped):
                idle_step(robot, control, "sleep")

    def test_face_timeout_aborts_animation_and_still_attempts_complaint(self):
        calls = []

        def timeout(**kwargs):
            calls.append(("face_wait", kwargs["timeout"]))
            raise TimeoutError()

        animation = SimpleNamespace(is_running=True, wait_for_completed=timeout,
                                    abort=lambda: calls.append(("abort",)))
        speech = SimpleNamespace(is_running=False, has_failed=False,
                                 wait_for_completed=lambda timeout: calls.append(("speech_wait", timeout)))
        robot = SimpleNamespace(
            play_anim_trigger=lambda *args, **kwargs: animation,
            say_text=lambda text, **kwargs: (calls.append(("say", text)) or speech),
            stop_all_motors=lambda: calls.append(("stop",)),
        )
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="angry"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict("sys.modules", {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.random.choice", side_effect=lambda choices: choices[0]):
            result = idle_step(robot, MotionControl(), "pickup")
        self.assertFalse(result["failed"])
        self.assertIn("Gesichtsausdruck ausgelassen", result["message"])
        self.assertEqual([call[0] for call in calls], ["face_wait", "abort", "stop", "say", "speech_wait"])
        self.assertEqual(calls[0][1], 4)

    def test_speech_timeout_reports_failure_without_raising(self):
        calls = []
        face = SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)

        def timeout(**kwargs):
            raise TimeoutError()

        speech = SimpleNamespace(is_running=True, wait_for_completed=timeout,
                                 abort=lambda: calls.append("abort"))
        robot = SimpleNamespace(play_anim_trigger=lambda *args, **kwargs: face,
                                say_text=lambda *args, **kwargs: speech,
                                stop_all_motors=lambda: calls.append("stop"))
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="angry"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict("sys.modules", {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}):
            result = idle_step(robot, MotionControl(), "pickup")
        self.assertTrue(result["failed"])
        self.assertEqual(calls, ["abort", "stop"])

    def test_pickup_interrupt_does_not_start_a_complaint(self):
        control = MotionControl()
        action = SimpleNamespace(is_running=False, has_failed=False,
                                 wait_for_completed=lambda timeout: control.mark_stopped())
        spoken = []
        robot = SimpleNamespace(play_anim_trigger=lambda *args, **kwargs: action,
                                say_text=lambda *args, **kwargs: spoken.append(True))
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="angry"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict("sys.modules", {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}):
            with self.assertRaises(MovementStopped):
                idle_step(robot, control, "pickup")
        self.assertEqual(spoken, [])

    def test_idle_listener_can_react_to_pickup_without_a_wake_word(self):
        class Stream:
            def __init__(self, **kwargs):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def read(self, size):
                return b"\x00\x00" * size, False

        recognizer = SimpleNamespace(AcceptWaveform=lambda block: True, Result=lambda: '{"text":""}')
        listener = WakeListener.__new__(WakeListener)
        listener.sounddevice = SimpleNamespace(RawInputStream=Stream)
        listener.vosk = SimpleNamespace(KaldiRecognizer=lambda *args: recognizer)
        listener.model = object()

        def raised():
            raise PickupDetected()

        with self.assertRaises(PickupDetected):
            listener.listen(6, on_idle_check=raised)

    def test_background_poll_and_foreground_command_do_not_mix_responses(self):
        robot = SDKRobot(SimpleNamespace())
        sent = []
        first_waiting = threading.Event()
        release_first = threading.Event()
        second_started = threading.Event()
        results = []

        def send(request):
            sent.append(request["type"])

        def receive(timeout):
            if len(sent) == 1:
                first_waiting.set()
                if not release_first.wait(2):
                    raise RuntimeError("first command was not released")
            return {"ok": True, "type": sent[-1]}

        robot.send = send
        robot.receive = receive
        first = threading.Thread(target=lambda: results.append(robot.command({"type": "pickup_poll"})))
        def second_command():
            second_started.set()
            results.append(robot.command({"type": "battery"}))
        second = threading.Thread(target=second_command)
        first.start()
        self.assertTrue(first_waiting.wait(2))
        second.start()
        self.assertTrue(second_started.wait(2))
        self.assertEqual(sent, ["pickup_poll"])
        release_first.set()
        first.join(timeout=2)
        second.join(timeout=2)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual([result["type"] for result in results], ["pickup_poll", "battery"])

    def test_waiting_detects_pickup_from_background_poll_and_closes_listener(self):
        detected = threading.Event()
        pending = [False]
        closed = []

        def poll():
            pending[0] = True
            detected.set()

        def take():
            value = pending[0]
            pending[0] = False
            return value

        def listen(seconds, **kwargs):
            try:
                self.assertTrue(detected.wait(2))
                kwargs["on_idle_check"]()
            finally:
                closed.append(True)

        robot = SimpleNamespace(poll_pickup=poll, take_pickup_event=take)
        with patch("sys.stdout", new_callable=__import__("io").StringIO), self.assertRaises(PickupDetected):
            listen_for_wake(SimpleNamespace(listen=listen), robot, 6, idling=True, planned_action="blink")
        self.assertEqual(closed, [True])

    def test_waiting_detects_person_from_background_poll_and_disables_watching(self):
        detected = threading.Event()
        watching = []
        pending = [False]
        def poll():
            pending[0] = True
            detected.set()
        def take():
            value = pending[0]
            pending[0] = False
            return value
        def listen(seconds, **kwargs):
            self.assertTrue(detected.wait(2))
            kwargs["on_idle_check"]()
        robot = SimpleNamespace(poll_pickup=poll, take_pickup_event=lambda: False,
                                watch_faces=watching.append, take_face_event=take)
        with patch("sys.stdout", new_callable=__import__("io").StringIO), self.assertRaises(PersonDetected):
            listen_for_wake(SimpleNamespace(listen=listen), robot, 6, idling=True, planned_action="blink")
        self.assertEqual(watching, [True, False])

    def test_face_failure_does_not_break_pickup_polling(self):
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

        class World:
            @property
            def visible_faces(self):
                raise RuntimeError("camera unavailable")

        robot = SimpleNamespace(world=World(), is_picked_up=False, is_falling=False)
        source = Input()
        output = io.StringIO()
        with patch("sys.stdin", source), patch("cosmobot.sdk_worker.protocol_output", output), \
             patch("sys.stderr", new_callable=io.StringIO):
            worker = threading.Thread(target=serve, args=(robot,))
            worker.start()
            source.lines.put('{"type":"pickup_poll","watch_faces":true}\n')
            source.lines.put('{"type":"pickup_poll","watch_faces":true}\n')
            source.lines.put('{"type":"close"}\n')
            source.lines.put(None)
            worker.join(3)
        self.assertFalse(worker.is_alive())
        results = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(results[1:], [{"ok": True, "pickup": False, "person": False}] * 2)


if __name__ == "__main__":
    unittest.main()
