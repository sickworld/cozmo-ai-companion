import io
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cosmobot.__main__ import listen_for_wake
from cosmobot.sdk_worker import NativeReactions
from cosmobot.wakeword import IdleTick


class NativeReactionTests(unittest.TestCase):
    def robot(self):
        return SimpleNamespace(battery_voltage=3.9, is_on_charger=False, is_picked_up=False,
                               is_falling=False, is_cliff_detected=False, is_carrying_block=False,
                               enable_all_reaction_triggers=Mock(), stop_all_motors=Mock())

    def test_enable_and_disable_is_safe_and_idempotent(self):
        robot = self.robot()
        reactions = NativeReactions(robot)
        self.assertTrue(reactions.start())
        reactions.stop()
        reactions.stop()
        self.assertEqual(robot.enable_all_reaction_triggers.call_args_list, [unittest.mock.call(True), unittest.mock.call(False)])
        robot.stop_all_motors.assert_called_once()

    def test_unsafe_state_prevents_start_and_stops_active_reactions(self):
        robot = self.robot()
        reactions = NativeReactions(robot)
        robot.is_on_charger = True
        self.assertFalse(reactions.start())
        robot.enable_all_reaction_triggers.assert_not_called()
        robot.is_on_charger = False
        self.assertTrue(reactions.start())
        robot.is_picked_up = True
        reactions.stop_if_unsafe()
        self.assertFalse(reactions.enabled)
        robot.enable_all_reaction_triggers.assert_called_with(False)
        robot.stop_all_motors.assert_called_once()

    def test_wake_disables_reactions_before_listening_feedback(self):
        calls = []
        robot = SimpleNamespace(
            reactions_start=lambda: (calls.append("on") or True),
            reactions_stop=lambda: calls.append("off"),
            listening_start=lambda: calls.append("listening"),
            listening_stop=lambda: calls.append("listening_done"),
        )
        def listen(seconds, **kwargs):
            kwargs["on_wake"]()
            return io.BytesIO(b"audio")

        with patch("sys.stdout", new_callable=io.StringIO):
            listen_for_wake(SimpleNamespace(listen=listen), robot, 6, idling=True, planned_action="blink")
        self.assertEqual(calls, ["on", "off", "listening", "listening_done", "off"])

    def test_idle_tick_disables_reactions_and_quiet_mode_never_enables(self):
        robot = SimpleNamespace(reactions_start=Mock(return_value=True), reactions_stop=Mock())
        listener = SimpleNamespace(listen=Mock(side_effect=IdleTick()))
        with patch("sys.stdout", new_callable=io.StringIO), self.assertRaises(IdleTick):
            listen_for_wake(listener, robot, 6, idling=True, planned_action="blink")
        robot.reactions_stop.assert_called_once()
        robot.reactions_start.reset_mock()
        robot.reactions_stop.reset_mock()
        with self.assertRaises(IdleTick):
            listen_for_wake(listener, robot, 6, idling=False)
        robot.reactions_start.assert_not_called()
        robot.reactions_stop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
