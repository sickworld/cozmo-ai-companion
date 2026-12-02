import io
import json
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from cosmobot.__main__ import FreeplayTick, listen_for_wake, main
from cosmobot.sdk_robot import SDKRobot
from cosmobot.sdk_worker import NativeReactions, serve
from cosmobot.wakeword import ExplorationStopped, IdleTick, PickupDetected


class FreeplayTests(unittest.TestCase):
    def make_robot(self):
        return SimpleNamespace(battery_voltage=3.9, is_on_charger=False, is_picked_up=False,
                               is_falling=False, is_cliff_detected=False, is_carrying_block=False,
                               enable_all_reaction_triggers=Mock(), start_freeplay_behaviors=Mock(),
                               stop_freeplay_behaviors=Mock(), stop_all_motors=Mock())

    def test_freeplay_start_stop_and_cube_carrying(self):
        robot = self.make_robot()
        native = NativeReactions(robot)
        self.assertTrue(native.start(freeplay=True))
        robot.is_carrying_block = True
        native.stop_if_unsafe()
        self.assertTrue(native.enabled)
        native.stop()
        native.stop()
        robot.start_freeplay_behaviors.assert_called_once()
        robot.stop_freeplay_behaviors.assert_called_once()
        self.assertEqual(robot.enable_all_reaction_triggers.call_args_list, [call(True), call(False)])
        robot.stop_all_motors.assert_called_once()

    def test_unsafe_states_prevent_start_and_stop_running_freeplay(self):
        for flag, value in [("is_picked_up", True), ("is_falling", True), ("is_on_charger", True),
                            ("is_cliff_detected", True), ("battery_voltage", None), ("battery_voltage", 3.4)]:
            with self.subTest(flag=flag, value=value):
                robot = self.make_robot()
                native = NativeReactions(robot)
                setattr(robot, flag, value)
                self.assertFalse(native.start(freeplay=True))
                robot.start_freeplay_behaviors.assert_not_called()
                setattr(robot, flag, 3.9 if flag == "battery_voltage" else False)
                self.assertTrue(native.start(freeplay=True))
                setattr(robot, flag, value)
                native.stop_if_unsafe()
                self.assertFalse(native.enabled)
                robot.stop_freeplay_behaviors.assert_called_once()
                robot.stop_all_motors.assert_called_once()

    def test_start_failure_cleans_up_and_stop_failure_still_stops_motors(self):
        robot = self.make_robot()
        robot.start_freeplay_behaviors.side_effect = RuntimeError("start")
        native = NativeReactions(robot)
        with self.assertRaises(RuntimeError):
            native.start(freeplay=True)
        robot.stop_freeplay_behaviors.assert_called_once()
        robot.stop_all_motors.assert_called_once()
        self.assertFalse(native.enabled)

        robot = self.make_robot()
        native = NativeReactions(robot)
        native.start(freeplay=True)
        robot.stop_freeplay_behaviors.side_effect = RuntimeError("stop")
        with self.assertRaises(RuntimeError):
            native.stop()
        robot.stop_all_motors.assert_called_once()
        robot.enable_all_reaction_triggers.assert_called_with(False)
        self.assertTrue(native.enabled)  # Cleanup can be retried; no new action is started.

    def test_freeplay_restarts_only_after_pickup_state_is_safe(self):
        robot = self.make_robot()
        native = NativeReactions(robot)
        self.assertTrue(native.start(freeplay=True))
        robot.is_picked_up = True
        native.stop_if_unsafe()
        self.assertFalse(native.start(freeplay=True))
        self.assertEqual(robot.start_freeplay_behaviors.call_count, 1)
        robot.is_picked_up = False
        self.assertTrue(native.start(freeplay=True))
        self.assertEqual(robot.start_freeplay_behaviors.call_count, 2)

    def test_wake_stops_freeplay_before_listening_feedback(self):
        calls = []
        robot = SimpleNamespace(freeplay_start=lambda: (calls.append("start") or True),
                                reactions_stop=lambda: calls.append("stop"),
                                listening_start=lambda: calls.append("listen"),
                                listening_stop=lambda: calls.append("done"))
        def listen(seconds, **options):
            self.assertEqual(options["idle_seconds"], 60)
            self.assertTrue(options["stop_exploration"])
            options["on_wake"]()
            return io.BytesIO(b"audio")
        with patch("sys.stdout", new_callable=io.StringIO):
            listen_for_wake(SimpleNamespace(listen=listen), robot, 6, exploring=True, idling=True)
        self.assertEqual(calls, ["start", "stop", "listen", "done", "stop"])

    def test_stop_pickup_shutdown_and_periodic_check_stop_freeplay(self):
        for exception, expected in [(ExplorationStopped(), ExplorationStopped), (PickupDetected(), PickupDetected),
                                    (KeyboardInterrupt(), KeyboardInterrupt), (IdleTick(), FreeplayTick)]:
            with self.subTest(exception=type(exception).__name__):
                robot = SimpleNamespace(freeplay_start=Mock(return_value=True), reactions_stop=Mock())
                listener = SimpleNamespace(listen=Mock(side_effect=exception))
                with patch("sys.stdout", new_callable=io.StringIO), self.assertRaises(expected):
                    listen_for_wake(listener, robot, 6, exploring=True, idling=True)
                robot.reactions_stop.assert_called_once()

    def test_disabled_or_unsafe_freeplay_uses_existing_idle_flow(self):
        robot = SimpleNamespace(freeplay_start=Mock(return_value=False), reactions_stop=Mock())
        listener = SimpleNamespace(listen=Mock(side_effect=IdleTick()))
        with patch("sys.stdout", new_callable=io.StringIO), self.assertRaises(IdleTick):
            listen_for_wake(listener, robot, 6, exploring=True, idling=True)
        robot.reactions_stop.assert_not_called()
        robot.freeplay_start.reset_mock()
        with self.assertRaises(IdleTick):
            listen_for_wake(listener, robot, 6, exploring=False, idling=False)
        robot.freeplay_start.assert_not_called()

    def test_periodic_freeplay_check_does_not_run_a_planned_idle_action(self):
        robot = SimpleNamespace(explore_step=Mock(), idle_step=Mock(), capability=Mock(return_value={"voltage": 4.0, "low": False}))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=SimpleNamespace()), \
             patch("cosmobot.__main__.listen_for_wake", side_effect=[FreeplayTick(), KeyboardInterrupt()]), \
             patch("cosmobot.__main__.choose_idle_action", return_value="explore"), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        robot.explore_step.assert_not_called()
        robot.idle_step.assert_not_called()
        self.assertEqual(robot.capability.call_count, 2)

    def test_freeplay_retries_after_unsafe_start_without_disabling_exploration(self):
        robot = SimpleNamespace(
            freeplay_start=Mock(side_effect=[False, True]), reactions_stop=Mock(),
            explore_step=Mock(), idle_step=Mock(return_value={"message": "Fertig."}),
            capability=Mock(return_value={"voltage": 4.0, "low": False}))
        listener = SimpleNamespace(listen=Mock(side_effect=[IdleTick(), KeyboardInterrupt()]))
        with patch("cosmobot.__main__.openai_conversation", return_value=SimpleNamespace(client=object())), \
             patch("cosmobot.__main__.connect_sdk", return_value=nullcontext(robot)), \
             patch("cosmobot.__main__.WakeListener", return_value=listener), \
             patch("cosmobot.__main__.choose_idle_action", return_value="blink") as choose, \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["--ki", "openai", "--roboter", "sdk", "--eingabe", "aktivierung"]), 0)
        self.assertEqual(robot.freeplay_start.call_count, 2)
        self.assertEqual(choose.call_args_list[0].args[:2], (False, True))
        robot.explore_step.assert_not_called()
        robot.idle_step.assert_called_once_with("blink")
        robot.reactions_stop.assert_called_once()

    def test_freeplay_logs_specific_unsafe_reason(self):
        robot = self.make_robot()
        robot.is_on_charger = True
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO('{"type":"freeplay_start"}\n{"type":"close"}\n')), \
             patch("sys.stderr", new_callable=io.StringIO) as stderr, \
             patch("cosmobot.sdk_worker.protocol_output", output):
            serve(robot)
        self.assertIn("Freeplay: pausiert (auf der Ladestation).", stderr.getvalue())
        self.assertFalse(json.loads(output.getvalue().splitlines()[1])["enabled"])

    def test_sdk_uses_freeplay_request(self):
        robot = SDKRobot(SimpleNamespace())
        robot.command = Mock(return_value={"ok": True, "enabled": True})
        self.assertTrue(robot.freeplay_start())
        robot.command.assert_called_once_with({"type": "freeplay_start"}, timeout=5)

    def test_worker_starts_and_stops_freeplay_through_protocol(self):
        robot = self.make_robot()
        output = io.StringIO()
        requests = '{"type":"freeplay_start"}\n{"type":"reactions_stop"}\n{"type":"close"}\n'
        with patch("sys.stdin", io.StringIO(requests)), patch("sys.stderr", new_callable=io.StringIO), \
             patch("cosmobot.sdk_worker.protocol_output", output):
            serve(robot)
        responses = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(responses, [{"status": "ready"}, {"ok": True, "enabled": True}, {"ok": True}])
        robot.start_freeplay_behaviors.assert_called_once()
        robot.stop_freeplay_behaviors.assert_called_once()


if __name__ == "__main__":
    unittest.main()
