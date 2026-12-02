import unittest
import io
from types import SimpleNamespace
from unittest.mock import patch

from cosmobot.sdk_worker import MotionControl, MovementStopped, high_five


class HighFiveTests(unittest.TestCase):
    def run_high_five(self, positions, *, unsafe=False, interrupted=False):
        calls = []
        action = SimpleNamespace(is_running=False, has_failed=False)
        positions = iter(positions)

        class Robot:
            is_on_charger = unsafe
            is_picked_up = False
            is_falling = False
            is_cliff_detected = False
            is_carrying_block = False
            battery_voltage = 3.9

            @property
            def lift_ratio(self):
                return next(positions, 0.5)

            def play_anim_trigger(self, trigger, **kwargs):
                calls.append((trigger, kwargs))
                return action

            def set_lift_height(self, height, **kwargs):
                calls.append(("lower", height, kwargs))
                return action

        anim = SimpleNamespace(Triggers=SimpleNamespace(FistBumpRequestOnce="request", FistBumpSuccess="success"))
        clock = [0.0]
        control = MotionControl()
        if interrupted:
            control.mark_stopped()
        with patch.dict("sys.modules", {"cozmo": SimpleNamespace(anim=anim), "cozmo.anim": anim}), \
             patch("cosmobot.sdk_worker.time.monotonic", side_effect=lambda: clock[0]), \
             patch("cosmobot.sdk_worker.time.sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)):
            result = high_five(Robot(), control)
        return result, calls

    def test_detected_lift_movement_plays_sdk_request_and_success(self):
        result, calls = self.run_high_five([0.5, 0.52, 0.56])
        self.assertEqual(result, "Fist Bump abgeschlossen.")
        self.assertEqual([call[0] for call in calls], ["request", "success", "lower"])
        self.assertEqual(calls[0][1], {"ignore_body_track": True})
        self.assertEqual(calls[1][1], {"ignore_body_track": True})
        self.assertEqual(calls[2][1], 0.0)

    def test_no_lift_movement_does_not_claim_success(self):
        result, calls = self.run_high_five([0.5] * 100)
        self.assertIn("noch einmal", result)
        self.assertEqual([call[0] for call in calls], ["request", "lower"])

    def test_failed_celebration_is_logged_and_lift_is_lowered(self):
        calls = []
        success = SimpleNamespace(is_running=False, has_failed=False)
        failed = SimpleNamespace(is_running=False, has_failed=True, failure_reason="tracks_locked")
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=3.9,
                                lift_ratio=0.5)
        def animate(trigger, **kwargs):
            calls.append(trigger)
            if trigger == "request":
                robot.lift_ratio = 0.6
                return success
            return failed
        robot.play_anim_trigger = animate
        robot.set_lift_height = lambda *args, **kwargs: (calls.append("lower"), success)[1]
        positions = iter([0.5, 0.6])
        class Robot:
            def __getattr__(self, name):
                return next(positions) if name == "lift_ratio" else getattr(robot, name)
        anim = SimpleNamespace(Triggers=SimpleNamespace(FistBumpRequestOnce="request", FistBumpSuccess="success"))
        with patch.dict("sys.modules", {"cozmo": SimpleNamespace(anim=anim), "cozmo.anim": anim}), \
             patch("sys.stderr", new_callable=io.StringIO) as log:
            result = high_five(Robot(), MotionControl())
        self.assertIn("Gabelbewegung erkannt", result)
        self.assertEqual(calls, ["request", "success", "lower"])
        self.assertIn("Erfolgsanimation vom SDK als fehlgeschlagen gemeldet (tracks_locked)", log.getvalue())

    def test_unsafe_robot_skips_all_actions(self):
        result, calls = self.run_high_five([], unsafe=True)
        self.assertIn("ausgelassen", result)
        self.assertEqual(calls, [])

    def test_stop_prevents_any_action(self):
        with self.assertRaises(MovementStopped):
            self.run_high_five([], interrupted=True)

    def test_unsafe_state_aborts_an_active_animation(self):
        calls = []
        robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                is_cliff_detected=False, is_carrying_block=False, battery_voltage=3.9,
                                stop_all_motors=lambda: calls.append("stop"))
        action = SimpleNamespace(is_running=True, has_failed=False, abort=lambda: calls.append("abort"))
        robot.play_anim_trigger = lambda *args, **kwargs: action
        anim = SimpleNamespace(Triggers=SimpleNamespace(FistBumpRequestOnce="request", FistBumpSuccess="success"))
        with patch.dict("sys.modules", {"cozmo": SimpleNamespace(anim=anim), "cozmo.anim": anim}), \
             patch("cosmobot.sdk_worker.time.sleep", side_effect=lambda seconds: setattr(robot, "is_cliff_detected", True)):
            result = high_five(robot, MotionControl())
        self.assertIn("nicht geklappt", result)
        self.assertEqual(calls, ["abort", "stop"])


if __name__ == "__main__":
    unittest.main()
