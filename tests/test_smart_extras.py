import io
import json
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cosmobot.__main__ import listen_for_wake, main
from cosmobot.games import game_intent, run_game
from cosmobot.hue import flash_light, handle_hue, handle_scene, hue_intent, scene_intent
from cosmobot.routines import routine_intent, run_routine
from cosmobot.sdk_worker import MotionControl, MovementStopped, cube_game_wait
from cosmobot.timers import TimerDue, Timers, timer_intent, timer_message
from cosmobot.voice import record_wav
from cosmobot.weather import air_intent, handle_air

LIGHT = '11111111-1111-1111-1111-111111111111'
ROOM = '22222222-2222-2222-2222-222222222222'
ROOM2 = '33333333-3333-3333-3333-333333333333'
GROUP = '44444444-4444-4444-4444-444444444444'
SCENE = '55555555-5555-5555-5555-555555555555'
SCENE2 = '66666666-6666-6666-6666-666666666666'


class HueExtraTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'config.json'
        self.path.write_text(json.dumps({'host': '192.168.1.2', 'fingerprint': 'a' * 64, 'application_key': 'test-key'}))
        self.resources = [
            {'type': 'light', 'id': LIGHT, 'metadata': {'name': 'Lampe'}, 'on': {'on': True}, 'alert': {'action_values': ['breathe']}},
            {'type': 'room', 'id': ROOM, 'metadata': {'name': 'Wohnzimmer'}, 'services': [{'rtype': 'grouped_light', 'rid': GROUP}]},
            {'type': 'grouped_light', 'id': GROUP, 'on': {'on': True}},
            {'type': 'scene', 'id': SCENE, 'metadata': {'name': 'Entspannen'}, 'group': {'rtype': 'room', 'rid': ROOM}},
        ]
        self.calls = []

    def bridge(self, host, fingerprint, method, path, key, body=None):
        self.calls.append((method, path, body))
        if method == 'GET':
            return {'errors': [], 'data': self.resources}
        return {'errors': [], 'data': [{'rid': path.rsplit('/', 1)[-1], 'rtype': path.split('/')[-2]}]}

    def test_scenes_are_listed_and_activated_only_by_explicit_name(self):
        self.assertEqual(scene_intent('Welche Szenen habe ich?'), 'list')
        self.assertIn('Entspannen im Raum Wohnzimmer', handle_scene('Welche Szenen?', 'list', self.path, self.bridge))
        text = 'Aktiviere Szene Entspannen im Wohnzimmer'
        self.assertEqual(scene_intent(text), 'activate')
        self.assertIn('angenommen', handle_scene(text, 'activate', self.path, self.bridge))
        self.assertEqual(self.calls[-1], ('PUT', '/clip/v2/resource/scene/' + SCENE, {'recall': {'action': 'active'}}))
        self.calls.clear()
        self.assertEqual(scene_intent('Aktiviere die Szene Entspannen nicht'), 'clarify')
        self.assertIn('Bitte', handle_scene('Aktiviere die Szene Entspannen nicht', 'clarify', self.path, self.bridge))
        self.assertEqual(self.calls, [])

    def test_duplicate_scenes_require_room_or_config_is_unambiguous(self):
        self.resources += [
            {'type': 'room', 'id': ROOM2, 'metadata': {'name': 'Schlafzimmer'}},
            {'type': 'scene', 'id': SCENE2, 'metadata': {'name': 'Entspannen'}, 'group': {'rtype': 'room', 'rid': ROOM2}},
        ]
        answer = handle_scene('Aktiviere Szene Entspannen', 'activate', self.path, self.bridge)
        self.assertIn('eindeutige', answer)
        self.assertFalse(any(call[0] == 'PUT' for call in self.calls))
        self.assertIn('angenommen', handle_scene('Aktiviere Szene Entspannen im Wohnzimmer', 'activate', self.path, self.bridge))
        self.assertEqual(self.calls[-1][1], '/clip/v2/resource/scene/' + SCENE)

    def test_light_status_is_read_only_and_room_reports_any_not_all(self):
        text = 'Ist das Licht im Wohnzimmer an?'
        self.assertEqual(hue_intent(text), ('status', None))
        self.assertIn('mindestens ein Licht an', handle_hue(text, hue_intent(text), self.path, self.bridge))
        text = 'Welche Lichter sind an?'
        self.assertIn('Lampe', handle_hue(text, hue_intent(text), self.path, self.bridge))
        self.assertTrue(all(call[0] == 'GET' for call in self.calls))

    def test_alert_does_not_change_power_and_requires_on_supported_unique_lamp(self):
        ok, _ = flash_light('Lampe', self.path, self.bridge)
        self.assertTrue(ok)
        self.assertEqual(self.calls[-1], ('PUT', '/clip/v2/resource/light/' + LIGHT, {'alert': {'action': 'breathe'}}))
        self.resources[0]['on']['on'] = False
        self.calls.clear()
        ok, message = flash_light('Lampe', self.path, self.bridge)
        self.assertFalse(ok)
        self.assertIn('zuerst ein', message)
        self.assertFalse(any(call[0] == 'PUT' for call in self.calls))
        self.resources[0]['on']['on'] = True
        self.resources[0]['alert'] = {'action_values': []}
        self.assertFalse(flash_light('Lampe', self.path, self.bridge)[0])


class TimerTests(unittest.TestCase):
    def test_parse_set_cancel_and_bounds(self):
        self.assertEqual(timer_intent('Erinnere mich in zehn Minuten an die Pizza')['seconds'], 600)
        self.assertEqual(timer_intent('Stell einen Timer auf fünf Sekunden')['seconds'], 5)
        self.assertEqual(timer_intent('Stopp den Timer')['action'], 'cancel')
        self.assertEqual(timer_intent('Stell keinen Timer auf 5 Minuten')['action'], 'clarify')
        self.assertEqual(timer_intent('Stell einen Timer auf 25 Stunden')['action'], 'invalid')

    def test_due_order_and_cancel(self):
        now = [100.0]
        timers = Timers(clock=lambda: now[0])
        timers.handle(timer_intent('Erinnere mich in zehn Sekunden an die Pizza'))
        timers.handle(timer_intent('Stell einen Timer auf fünf Sekunden'))
        self.assertFalse(timers.ready())
        now[0] += 5
        self.assertTrue(timers.ready())
        self.assertNotIn('pizza', timer_message(timers.pop_due()))
        self.assertIn('gelöscht', timers.handle({'action': 'cancel'}))
        self.assertFalse(timers.items)

    def test_due_timer_interrupts_freeplay_wait_and_cleans_up_first(self):
        now = [10.0]
        timers = Timers(clock=lambda: now[0])
        timers.handle({'action': 'start', 'seconds': 1, 'label': 'Pizza'})
        calls = []
        robot = SimpleNamespace(freeplay_start=lambda: (calls.append('start') or True), reactions_stop=lambda: calls.append('stop'))
        def listen(seconds, **options):
            now[0] = 11.0
            options['on_idle_check']()
        with patch('sys.stdout', new_callable=io.StringIO), self.assertRaises(TimerDue):
            listen_for_wake(SimpleNamespace(listen=listen), robot, 6, exploring=True, idling=True, on_wait_check=timers.check)
        self.assertEqual(calls, ['start', 'stop'])
        self.assertIn('Pizza', timer_message(timers.pop_due()))
        self.assertIsNone(timers.pop_due())

    def test_followup_wait_yields_to_timer_when_user_has_not_started_speaking(self):
        class Stream:
            def __init__(self, **kwargs): pass
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, size): return b'\x00\x00' * size, False
        with self.assertRaises(TimerDue):
            record_wav(6, SimpleNamespace(RawInputStream=Stream), wait_seconds=12,
                       on_wait_check=lambda: (_ for _ in ()).throw(TimerDue()))

    def test_followup_does_not_cut_off_speech_for_due_timer(self):
        speech, silence = b'\xe8\x03' * 1600, b'\x00\x00' * 1600
        class Stream:
            def __init__(self, **kwargs): self.data = iter([speech] * 3 + [silence] * 12)
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, size): return next(self.data), False
        check = Mock(side_effect=TimerDue())
        with record_wav(6, SimpleNamespace(RawInputStream=Stream), wait_seconds=12, on_wait_check=check):
            pass
        check.assert_not_called()

    def test_main_delivers_due_reminder_during_followup_wait(self):
        now = [100.0]
        said = []
        robot = SimpleNamespace(say=lambda text: (said.append(text) or False))
        conversation = SimpleNamespace(client=object())
        def listen_followup(client, seconds, **options):
            now[0] += 2.0
            options['on_wait_check']()
            raise AssertionError('Timer sollte die Wartephase beenden')
        with patch('cosmobot.__main__.openai_conversation', return_value=conversation), \
             patch('cosmobot.__main__.connect_sdk', return_value=nullcontext(robot)), \
             patch('cosmobot.__main__.WakeListener', return_value=SimpleNamespace()), \
             patch('cosmobot.__main__.listen_for_wake', side_effect=[io.BytesIO(b'audio'), KeyboardInterrupt()]), \
             patch('cosmobot.__main__.transcribe_recording', return_value='Hallo Cozmo, erinnere mich in 1 Sekunde an die Pizza'), \
             patch('cosmobot.__main__.transcribe', side_effect=listen_followup), \
             patch('cosmobot.__main__.setting', return_value=''), \
             patch('cosmobot.__main__.time.monotonic', side_effect=lambda: now[0]), \
             patch('cosmobot.__main__.time.sleep'), patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(main(['--ki', 'openai', '--roboter', 'sdk', '--eingabe', 'aktivierung']), 0)
        self.assertTrue(any('pizza' in text for text in said))
        self.assertEqual(sum('pizza' in text for text in said), 1)


class RoutineAndAirTests(unittest.TestCase):
    def test_routines_only_activate_explicitly_configured_scenes(self):
        scene = Mock(return_value='Szene angenommen.')
        weather = Mock(return_value='Es regnet.')
        values = {'COSMOBOT_MORNING_SCENE': 'Sonnenaufgang', 'COSMOBOT_WEATHER_LOCATION': 'Berlin, Deutschland'}
        answer = run_routine('morning', values.get, scene, weather)
        self.assertIn('Guten Morgen', answer)
        scene.assert_called_once_with('Sonnenaufgang', 'activate', exact_name='Sonnenaufgang')
        weather.assert_called_once()
        scene.reset_mock()
        self.assertIn('Gute Nacht', run_routine('night', values.get, scene, weather))
        scene.assert_not_called()
        self.assertEqual(routine_intent('Gute Nacht, Cozmo!'), 'night')

    def test_current_air_quality_and_uv_use_model_data(self):
        def get(url, params):
            if 'geocoding' in url:
                return {'results': [{'name': 'Berlin', 'country': 'Deutschland', 'latitude': 52.52, 'longitude': 13.41}]}
            return {'current': {'european_aqi': 22, 'uv_index': 1.4, 'time': '2026-12-02T15:00'}}
        air = handle_air(air_intent('Wie ist die Luftqualität in Berlin, Deutschland?'), get=get)
        self.assertIn('22', air)
        self.assertIn('CAMS', air)
        uv = handle_air(air_intent('Wie ist der UV-Index in Berlin, Deutschland?'), get=get)
        self.assertIn('1.4', uv)
        self.assertIn('aktuellen Zeitpunkt', handle_air(air_intent('Wie ist der UV-Index morgen?'), get=get))


class GameTests(unittest.TestCase):
    def test_game_requires_a_named_light_and_connected_cube(self):
        self.assertEqual(game_intent('Starte das Lichtspiel mit der Lampe Büro')['name'], 'büro')
        self.assertIn('Lampe', run_game(SimpleNamespace(), '')['message'])
        robot = SimpleNamespace(capability=lambda name: {'count': 0}, game_wait=Mock())
        flash = Mock()
        self.assertIn('verbundenen Würfel', run_game(robot, 'Büro', flash)['message'])
        flash.assert_not_called()

    def test_game_waits_then_flashes_then_checks_tap(self):
        calls = []
        robot = SimpleNamespace(capability=lambda name: {'count': 1}, say=lambda text: False,
                                game_wait=lambda mode, **kwargs: (calls.append((mode, kwargs)) or {'tapped': mode == 'tap'}))
        def flash(name):
            calls.append(('flash', name))
            return True, 'Blinksignal angenommen.'
        with patch('sys.stdout', new_callable=io.StringIO):
            result = run_game(robot, 'Büro', flash=flash, delay=lambda a, b: 2, wall_clock=lambda: 123.0)
        self.assertIn('Treffer', result['message'])
        self.assertEqual([x[0] for x in calls], ['delay', 'flash', 'tap'])
        self.assertEqual(calls[-1][1]['since'], 123.0)

    def test_stop_before_game_cue_never_flashes(self):
        robot = SimpleNamespace(capability=lambda name: {'count': 1}, say=lambda text: False,
                                game_wait=lambda *a, **k: {'interrupted': True, 'interrupt_reason': 'stop'})
        flash = Mock()
        with patch('sys.stdout', new_callable=io.StringIO):
            result = run_game(robot, 'Büro', flash=flash, delay=lambda a, b: 1)
        self.assertTrue(result['interrupted'])
        flash.assert_not_called()

    def test_cube_wait_accepts_only_taps_after_the_signal(self):
        cube = SimpleNamespace(last_tapped_time=12.0)
        robot = SimpleNamespace(world=SimpleNamespace(connected_light_cubes=[cube]))
        self.assertTrue(cube_game_wait(robot, MotionControl(), 'tap', .1, since=11)['tapped'])
        self.assertFalse(cube_game_wait(robot, MotionControl(), 'tap', .1, since=13)['tapped'])
        control = MotionControl()
        control.mark_stopped()
        with self.assertRaises(MovementStopped):
            cube_game_wait(robot, control, 'delay', .1)


if __name__ == '__main__':
    unittest.main()
