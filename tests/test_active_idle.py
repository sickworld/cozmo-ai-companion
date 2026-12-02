import io
import json
import queue
import sys
import threading
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cosmobot.__main__ import main
from cosmobot.sdk_robot import SDKRobot
from cosmobot.sdk_worker import MotionControl, MovementStopped, explore_step, idle_step, look_for_person, serve
from cosmobot.wakeword import ExplorationStopped, IdleTick


class ActiveIdleTests(unittest.TestCase):
    def test_idle_automatically_explores_and_stopp_pauses_it(self):
        calls = []
        robot = SimpleNamespace(say=lambda text: None, say_acknowledgement=lambda text: None,
                                capability=lambda name: {"low": False}, idle_step=lambda kind: {},
                                explore_step=lambda: (calls.append("explore") or {"paused": False}))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick(), ExplorationStopped(), IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.random.random", return_value=0.0), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(calls, ["explore"])
        self.assertIn("Cozmo kann selbst aktiv werden", output.getvalue())

    def test_pickup_reaction_stop_pauses_idle_but_monitor_failure_disables_it(self):
        for reason, active in (("pickup", True), (None, True), ("stop", True), ("monitor_error", False)):
            with self.subTest(reason=reason):
                pending = iter([True, False])
                robot = SimpleNamespace(say=lambda text: None, capability=lambda name: {"low": False},
                                        idle_step=lambda kind: {}, explore_step=lambda: {},
                                        poll_pickup=lambda: None, take_pickup_event=lambda: next(pending),
                                        pickup_reaction=lambda: {"interrupted": True, "interrupt_reason": reason})
                with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
                     patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
                     patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
                     patch("cosmobot.__main__.listen_for_wake", side_effect=KeyboardInterrupt()) as listen, \
                     patch("sys.stdout", new_callable=io.StringIO):
                    self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
                if reason == "stop":
                    self.assertFalse(listen.call_args.kwargs["idling"])
                    self.assertFalse(listen.call_args.kwargs["exploring"])
                    self.assertGreater(listen.call_args.kwargs["pause_seconds"], 0)
                else:
                    self.assertEqual(listen.call_args.kwargs["idling"], active)
                    self.assertEqual(listen.call_args.kwargs["exploring"], active)

    def test_become_lively_restores_previously_active_exploration(self):
        calls = []
        robot = SimpleNamespace(say=lambda text: None, say_acknowledgement=lambda text: None,
                                capability=lambda name: {"low": False}, idle_step=lambda kind: {},
                                explore_step=lambda: (calls.append("explore") or {"paused": False}))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[ExplorationStopped(), io.BytesIO(b"audio"), IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hey Cozmo, sei wieder lebendig"), \
             patch("cosmobot.__main__.transcribe", return_value=""), \
             patch("cosmobot.__main__.random.random", return_value=0.0), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(calls, ["explore"])

    def test_explicitly_disabled_exploration_stays_disabled_when_becoming_lively(self):
        calls = []
        robot = SimpleNamespace(say=lambda text: None, say_acknowledgement=lambda text: None,
                                capability=lambda name: {"low": False},
                                idle_step=lambda kind: (calls.append("idle") or {}),
                                explore_step=lambda: (calls.append("explore") or {}))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[io.BytesIO(b"audio"), io.BytesIO(b"audio"), IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", side_effect=["Hey Cozmo, beende den Erkundungsmodus", "Hey Cozmo, sei wieder lebendig"]), \
             patch("cosmobot.__main__.transcribe", return_value=""), \
             patch("cosmobot.__main__.random.random", return_value=0.0), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(calls, ["idle"])

    def test_sdk_logs_the_specific_interrupt_reason(self):
        robot = SDKRobot(SimpleNamespace())
        robot.send = Mock()
        robot.receive = Mock(return_value={"ok": True, "interrupted": True, "interrupt_reason": "pickup"})
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            result = robot.command({"type": "idle", "kind": "pickup"})
        self.assertEqual(result["interrupt_reason"], "pickup")
        self.assertIn("Unterbrochen: Hochheben.", output.getvalue())

    def test_explicit_stop_wins_if_pickup_and_voice_interrupt_together(self):
        voice_sent = threading.Event()
        robot = SDKRobot(SimpleNamespace())
        robot.interrupt_listener = SimpleNamespace(
            listen_for_exploration_interrupt=lambda stop_event, interrupt: interrupt("stop"))
        def send(request):
            if request.get("type") == "interrupt":
                voice_sent.set()
        def receive(timeout):
            self.assertTrue(voice_sent.wait(2))
            return {"ok": True, "interrupted": True, "interrupt_reason": "pickup"}
        robot.send = send
        robot.receive = receive
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            result = robot.command({"type": "idle", "kind": "pickup"}, interruptible=True, exploration=True)
        self.assertEqual(result["interrupt_reason"], "stop")
        self.assertIn("Unterbrochen: Stopp; zusätzlich Hochheben.", output.getvalue())

    def test_temporary_charger_pause_does_not_disable_future_exploration(self):
        results = iter([{"paused": True, "temporary": True}, {"paused": False}])
        calls = []
        robot = SimpleNamespace(say=lambda text: None, capability=lambda name: {"low": False},
                                idle_step=lambda kind: {},
                                explore_step=lambda: (calls.append("explore") or next(results)))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick(), IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.random.random", return_value=0.0), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(calls, ["explore", "explore"])

    def test_safe_exploration_can_drive_even_with_a_visible_face(self):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False)
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=4.0,
                                world=SimpleNamespace(visible_faces=[object()]),
                                drive_straight=lambda distance, speed, **kw: (calls.append((distance, speed)), action)[1])
        util = SimpleNamespace(degrees=lambda n: n, distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.random.choice", return_value="forward"):
            self.assertFalse(explore_step(robot, MotionControl())["paused"])
            robot.is_carrying_block = True
            self.assertTrue(explore_step(robot, MotionControl())["paused"])
        self.assertEqual(calls, [(50, 25)])

    def test_exploration_start_failure_pauses_instead_of_crashing(self):
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=4.0,
                                world=SimpleNamespace(visible_faces=[]),
                                drive_straight=Mock(side_effect=RuntimeError("track busy")))
        util = SimpleNamespace(degrees=lambda n: n, distance_mm=lambda n: n, speed_mmps=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.random.choice", return_value="forward"):
            result = explore_step(robot, MotionControl())
        self.assertTrue(result["paused"])
        self.assertFalse(result["temporary"])

    def test_grumble_face_timeout_falls_back_to_speech(self):
        calls = []
        def timeout(timeout):
            calls.append(("wait", timeout))
            raise TimeoutError()
        animation = SimpleNamespace(is_running=True, wait_for_completed=timeout, abort=lambda: calls.append(("abort",)))
        speech = SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)
        robot = SimpleNamespace(play_anim_trigger=lambda *args, **kwargs: animation,
                                say_text=lambda text, **kwargs: (calls.append(("say", text)) or speech),
                                stop_all_motors=lambda: calls.append(("stop",)))
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="angry"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.random.choice", return_value="Ach, verflixt noch mal!"):
            result = idle_step(robot, MotionControl(), "grumble")
        self.assertFalse(result["failed"])
        self.assertEqual([x[0] for x in calls], ["wait", "abort", "stop", "say"])
        self.assertEqual(calls[0][1], 4)

    def test_grumble_speech_timeout_is_recoverable(self):
        calls = []
        animation = SimpleNamespace(is_running=False, has_failed=False, wait_for_completed=lambda timeout: None)
        def timeout(timeout):
            raise TimeoutError()
        speech = SimpleNamespace(is_running=True, wait_for_completed=timeout, abort=lambda: calls.append("abort"))
        robot = SimpleNamespace(play_anim_trigger=lambda *args, **kwargs: animation,
                                say_text=lambda *args, **kwargs: speech,
                                stop_all_motors=lambda: calls.append("stop"))
        anim = SimpleNamespace(Triggers=SimpleNamespace(CodeLabFrustrated="angry"))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(anim=anim, util=util), "cozmo.anim": anim, "cozmo.util": util}):
            result = idle_step(robot, MotionControl(), "grumble")
        self.assertTrue(result["recoverable"])
        self.assertTrue(result["failed"])
        self.assertEqual(calls, ["abort", "stop"])

    def test_idle_timeout_is_reported_without_killing_the_worker(self):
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
        source, output = Input(), io.StringIO()
        robot = SimpleNamespace(is_picked_up=False, is_falling=False)
        with patch("sys.stdin", source), patch("cosmobot.sdk_worker.protocol_output", output), \
             patch("cosmobot.sdk_worker.idle_step", side_effect=TimeoutError()):
            worker = threading.Thread(target=serve, args=(robot,))
            worker.start()
            source.lines.put('{"type":"idle","kind":"blink"}\n')
            source.lines.put('{"type":"pickup_poll"}\n')
            source.lines.put('{"type":"close"}\n')
            source.lines.put(None)
            worker.join(3)
        self.assertFalse(worker.is_alive())
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertTrue(replies[1]["recoverable"])
        self.assertTrue(replies[2]["ok"])

    def test_recoverable_idle_failure_does_not_disable_future_actions(self):
        calls = []
        results = iter([{"failed": True, "recoverable": True, "message": "Timeout."}, {}])
        robot = SimpleNamespace(say=lambda text: None, capability=lambda name: {"low": False},
                                idle_step=lambda kind: (calls.append(kind) or next(results)))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick(), IdleTick(), KeyboardInterrupt()]), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(len(calls), 2)

    def test_wake_search_scans_both_sides_then_faces_the_person(self):
        calls = []
        face = object()
        action = SimpleNamespace(is_running=False, has_failed=False)
        class World:
            reads = 0
            @property
            def visible_faces(self):
                self.reads += 1
                return [face] if self.reads >= 4 else []
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=4.0,
                                world=World(),
                                set_head_angle=lambda angle, **kw: (calls.append(("head", angle)) or action),
                                turn_in_place=lambda angle, **kw: (calls.append(("turn", angle)) or action),
                                turn_towards_face=lambda found: (calls.append(("face", found)) or action))
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}), \
             patch("cosmobot.sdk_worker.time.sleep"):
            self.assertIn("erkannten Person", look_for_person(robot, MotionControl())["message"])
        self.assertEqual(calls, [("head", 30), ("turn", 30), ("turn", -60), ("face", face)])

    def test_wake_search_does_not_move_on_charger_or_after_stop(self):
        robot = SimpleNamespace(is_on_charger=True, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=4.0)
        util = SimpleNamespace(degrees=lambda n: n)
        control = MotionControl()
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            self.assertIn("ausgelassen", look_for_person(robot, control)["message"])
            control.mark_stopped()
            with self.assertRaises(MovementStopped):
                look_for_person(robot, control)

    def test_wake_search_aborts_a_turn_if_a_cliff_is_detected(self):
        calls = []
        face = object()
        class Action:
            is_running = True
            has_failed = False
            def abort(self):
                calls.append("abort")
                self.is_running = False
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=4.0,
                                world=SimpleNamespace(visible_faces=[face]), stop_all_motors=lambda: calls.append("stop"))
        def turn(found):
            robot.is_cliff_detected = True
            return Action()
        robot.turn_towards_face = turn
        util = SimpleNamespace(degrees=lambda n: n)
        with patch.dict(sys.modules, {"cozmo": SimpleNamespace(util=util), "cozmo.util": util}):
            result = look_for_person(robot, MotionControl())
        self.assertIn("angehalten", result["message"].lower())
        self.assertEqual(calls, ["abort", "stop"])

    def test_spoken_and_movement_actions_monitor_wake_and_stop(self):
        robot = SDKRobot(SimpleNamespace())
        robot.command = Mock(return_value={"ok": True, "message": "Fertig.", "completed": True})
        with patch("sys.stdout", new_callable=io.StringIO):
            robot.say("Hallo!")
            robot.say_expressive("Hallo!", "happy")
            robot.move("forward")
            robot.grumble()
        self.assertTrue(all(call.kwargs.get("exploration") for call in robot.command.call_args_list))

    def test_wake_interrupting_idle_searches_for_the_user_before_followup(self):
        calls = []
        robot = SimpleNamespace(
            say=lambda text: None, say_acknowledgement=lambda text: calls.append(("ack", text)),
            capability=lambda name: {"low": False}, idle_step=lambda kind: {},
            explore_step=lambda: {"interrupted": True, "interrupt_reason": "wake"},
            look_for_person=lambda: (calls.append(("search",)) or {"message": "Ich schaue zur erkannten Person."}))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe", return_value=""), \
             patch("cosmobot.__main__.random.random", return_value=0.0), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(calls[0], ("ack", "Ja?"))
        self.assertEqual(calls[1], ("search",))
        self.assertIn("noch einmal", calls[2][1])

    def test_wake_interrupting_speech_searches_before_reopening_microphone(self):
        calls = []
        conversation = SimpleNamespace(client=object(), last_expression="happy", reply=lambda text: "Eine Geschichte.")
        robot = SimpleNamespace(
            say=lambda text: None, say_expressive=lambda text, expression: True,
            last_speech_interrupt_reason="wake", say_acknowledgement=lambda text: calls.append(("ack", text)),
            interruption_reaction=lambda: (calls.append(("angry",)) or True),
            look_for_person=lambda: (calls.append(("search",)) or {"message": "Kein Gesicht erkannt."}))
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[io.BytesIO(b"audio"), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hallo Cozmo, erzähl mir eine Geschichte"), \
             patch("cosmobot.__main__.transcribe", return_value=""), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(calls[0], ("angry",))
        self.assertEqual(calls[1], ("ack", "Ja?"))
        self.assertEqual(calls[2], ("search",))
        self.assertIn("noch einmal", calls[3][1])

    def test_stop_interrupting_speech_shows_angry_face_without_reopening_microphone(self):
        conversation = SimpleNamespace(client=object(), last_expression="happy", reply=lambda text: "Eine Geschichte.")
        robot = SimpleNamespace(
            say=Mock(), say_expressive=Mock(return_value=True), last_speech_interrupt_reason="stop",
            interruption_reaction=Mock(return_value=True), look_for_person=Mock())
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[io.BytesIO(b"audio"), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hallo Cozmo, erzähl mir eine Geschichte"), \
             patch("cosmobot.__main__.transcribe") as followup, \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        robot.interruption_reaction.assert_called_once()
        robot.look_for_person.assert_not_called()
        followup.assert_not_called()

    def test_speech_stop_pauses_then_resumes_previously_enabled_freeplay(self):
        clock = [100.0]
        calls = []
        robot = SimpleNamespace(
            say=Mock(), say_expressive=Mock(return_value=True), last_speech_interrupt_reason="stop",
            interruption_reaction=Mock(return_value=True), explore_step=Mock(), idle_step=Mock(),
            freeplay_start=Mock())
        conversation = SimpleNamespace(client=object(), last_expression="happy", reply=lambda text: "Eine Geschichte.")
        def listen(listener, robot, seconds, **options):
            calls.append(options)
            if len(calls) == 1:
                return io.BytesIO(b"audio")
            if len(calls) == 2:
                self.assertFalse(options["exploring"])
                self.assertFalse(options["idling"])
                self.assertEqual(options["pause_seconds"], 8.0)
                clock[0] += 8.0
                raise IdleTick()
            raise KeyboardInterrupt()
        with patch("cosmobot.__main__.openai_conversation", return_value=conversation), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=listen), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hallo Cozmo, erzähl mir eine Geschichte"), \
             patch("cosmobot.__main__.time.monotonic", side_effect=lambda: clock[0]), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertTrue(calls[2]["exploring"])
        self.assertTrue(calls[2]["idling"])
        self.assertNotIn("pause_seconds", calls[2])

    def test_explicit_quiet_during_stop_pause_does_not_resume_autonomy(self):
        calls = []
        robot = SimpleNamespace(say=Mock(return_value=False), say_acknowledgement=Mock(),
                                explore_step=Mock(), idle_step=Mock(), freeplay_start=Mock())
        def listen(listener, robot, seconds, **options):
            calls.append(options)
            if len(calls) == 1:
                raise ExplorationStopped()
            if len(calls) == 2:
                self.assertIn("pause_seconds", options)
                return io.BytesIO(b"audio")
            raise KeyboardInterrupt()
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=listen), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hallo Cozmo, sei ruhig"), \
             patch("cosmobot.__main__.transcribe", return_value=""), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertFalse(calls[2]["exploring"])
        self.assertFalse(calls[2]["idling"])
        self.assertNotIn("pause_seconds", calls[2])

    def test_wake_interrupting_user_movement_skips_stopped_announcement_and_searches(self):
        calls = []
        robot = SimpleNamespace(say=lambda text: calls.append(("say", text)),
                                say_acknowledgement=lambda text: calls.append(("ack", text)),
                                last_move_interrupted=False, last_move_interrupt_reason=None,
                                last_move_succeeded=False,
                                look_for_person=lambda: (calls.append(("search",)) or {"message": "Kein Gesicht erkannt."}))
        def move(direction):
            calls.append(("move", direction))
            robot.last_move_interrupted = True
            robot.last_move_interrupt_reason = "wake"
            return "Angehalten."
        robot.move = move
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[io.BytesIO(b"audio"), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe_recording", return_value="Hallo Cozmo, fahr vor"), \
             patch("cosmobot.__main__.transcribe", return_value=""), \
             patch("cosmobot.__main__.time.sleep"), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(calls[:3], [("move", "forward"), ("ack", "Ja?"), ("search",)])
        self.assertTrue(all(call != ("ack", "Angehalten.") for call in calls))

    def test_stopp_during_wake_search_does_not_reopen_followup(self):
        calls = []
        robot = SimpleNamespace(
            say=lambda text: None, say_acknowledgement=lambda text: calls.append(("ack", text)),
            capability=lambda name: {"low": False}, idle_step=lambda kind: {},
            explore_step=lambda: {"interrupted": True, "interrupt_reason": "wake"},
            look_for_person=lambda: {"interrupted": True})
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[IdleTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.transcribe", side_effect=AssertionError("must not reopen followup")), \
             patch("cosmobot.__main__.random.random", return_value=0.0), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(calls, [("ack", "Ja?")])


if __name__ == "__main__":
    unittest.main()
