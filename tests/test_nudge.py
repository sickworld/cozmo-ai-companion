import io
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cosmobot.__main__ import NudgeDetected, main
from cosmobot.sdk_worker import NudgeMonitor
from cosmobot.sdk_robot import SDKRobot


class NudgeTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        self.monitor = NudgeMonitor(clock=lambda: self.now)
        self.robot = SimpleNamespace(is_on_charger=False, is_picked_up=False, is_falling=False,
                                     is_cliff_detected=False, is_moving=False, battery_voltage=4.0,
                                     accelerometer=SimpleNamespace(x=0, y=0, z=9800))

    def stable(self):
        self.monitor.arm(True)
        self.monitor.observe(self.robot)
        self.now += 0.9
        self.monitor.arm(True)

    def bump(self):
        self.robot.accelerometer = SimpleNamespace(x=4000, y=0, z=9800)
        self.monitor.observe(self.robot)

    def test_stationary_impulse_is_coalesced_and_has_cooldown(self):
        self.stable()
        self.bump()
        self.assertTrue(self.monitor.take())
        self.assertFalse(self.monitor.take())
        self.now += 0.1
        self.monitor.arm(True)
        self.robot.accelerometer.x = -4000
        self.monitor.observe(self.robot)
        self.assertFalse(self.monitor.take())

    def test_self_movement_pickup_or_disabled_monitor_do_not_trigger(self):
        for unsafe in ('is_moving', 'is_picked_up', 'is_falling', 'is_cliff_detected', 'is_on_charger'):
            with self.subTest(unsafe=unsafe):
                self.setUp()
                self.stable()
                setattr(self.robot, unsafe, True)
                self.bump()
                self.assertFalse(self.monitor.take())
        self.setUp()
        self.stable()
        self.monitor.arm(False)
        self.bump()
        self.assertFalse(self.monitor.take())

    def test_stale_or_invalid_samples_do_not_trigger(self):
        self.stable()
        self.now += 2
        self.bump()
        self.assertFalse(self.monitor.take())
        self.monitor.arm(True)
        self.robot.accelerometer.x = float('nan')
        self.monitor.observe(self.robot)
        self.assertFalse(self.monitor.take())

    def test_main_reacts_and_resumes_listening(self):
        kinds = []
        robot = SimpleNamespace(idle_step=lambda kind: (kinds.append(kind), {})[1],
                                capability=lambda name, *args: {}, say=lambda text: None)
        with patch('cosmobot.__main__.connect_sdk', return_value=nullcontext(robot)), \
             patch('cosmobot.__main__.openai_conversation', return_value=SimpleNamespace()), \
             patch('cosmobot.__main__.WakeListener', return_value=SimpleNamespace()), \
             patch('cosmobot.__main__.listen_for_wake', side_effect=[NudgeDetected(), KeyboardInterrupt()]), \
             patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(main(['--ki', 'openai', '--roboter', 'sdk', '--eingabe', 'aktivierung']), 0)
        self.assertEqual(kinds, ['nudge'])
        self.assertIn('Möglicher Schubs erkannt', output.getvalue())

    def test_worker_event_is_only_forwarded_while_watching(self):
        robot = SDKRobot(SimpleNamespace())
        robot.command = Mock(return_value={'nudge': True})
        robot.watch_nudges(True)
        robot.poll_pickup()
        self.assertTrue(robot.command.call_args.args[0]['watch_nudges'])
        self.assertTrue(robot.take_nudge_event())
        self.assertFalse(robot.take_nudge_event())
        robot.watch_nudges(False)
        robot.poll_pickup()
        self.assertFalse(robot.take_nudge_event())


if __name__ == '__main__':
    unittest.main()
