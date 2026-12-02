import datetime
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cosmobot.__main__ import main
from cosmobot.hue import HueError, handle_hue, hue_intent, request
from cosmobot.hue_setup import main as hue_setup
from cosmobot.local_info import local_info
from cosmobot.weather import find_location, handle_weather, weather_intent

GROUP = '11111111-1111-1111-1111-111111111111'
LIGHT = '22222222-2222-2222-2222-222222222222'
ROOM = '33333333-3333-3333-3333-333333333333'
RESOURCES = [
    {'type': 'room', 'id': ROOM, 'metadata': {'name': 'Wohnzimmer'},
     'services': [{'rtype': 'grouped_light', 'rid': GROUP}]},
    {'type': 'light', 'id': LIGHT, 'metadata': {'name': 'Stehlampe'}, 'color': {'xy': {'x': .3, 'y': .3}}},
]


class HueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / 'hue.json'
        self.config.write_text(json.dumps({'host': '192.168.1.2', 'fingerprint': 'a' * 64, 'application_key': 'test-key'}))
        self.calls = []

    def bridge(self, host, fingerprint, method, path, key, body=None):
        self.calls.append((method, path, body))
        if method == 'GET':
            return {'errors': [], 'data': RESOURCES}
        return {'errors': [], 'data': [{'rid': path.rsplit('/', 1)[-1], 'rtype': path.split('/')[-2]}]}

    def execute(self, text):
        return handle_hue(text, hue_intent(text), self.config, self.bridge)

    def test_room_on_off_and_dimming(self):
        for text, expected in [
            ('Schalte das Licht im Wohnzimmer ein', {'on': {'on': True}}),
            ('Mach das Licht im Wohnzimmer aus', {'on': {'on': False}}),
            ('Dimme das Licht im Wohnzimmer auf 30 Prozent', {'on': {'on': True}, 'dimming': {'brightness': 30}}),
        ]:
            with self.subTest(text=text):
                self.assertIn('angenommen', self.execute(text))
                self.assertEqual(self.calls[-1], ('PUT', '/clip/v2/resource/grouped_light/' + GROUP, expected))

    def test_named_lamp_color_and_polite_command(self):
        self.assertIn('angenommen', self.execute('Mach die Stehlampe als Licht blau'))
        self.assertEqual(self.calls[-1][2], {'on': {'on': True}, 'color': {'xy': {'x': .167, 'y': .040}}})
        self.assertIn('angenommen', self.execute('Kannst du die Lampe Stehlampe ausschalten?'))
        self.assertEqual(self.calls[-1][2], {'on': {'on': False}})
        self.assertIn('angenommen', self.execute('Dimme Wohnzimmer auf 20 Prozent'))
        self.assertEqual(self.calls[-1][2]['dimming']['brightness'], 20)
        self.assertIn('angenommen', self.execute('Mach Wohnzimmer blau'))
        self.assertIn('color', self.calls[-1][2])

    def test_negated_ambiguous_and_invalid_requests_never_write(self):
        requests = ['Schalte das Licht im Wohnzimmer nicht aus', 'Mach das Licht an',
                    'Mach das Licht im Wohnzimmer und Stehlampe an',
                    'Mach den Fernseher im Wohnzimmer an',
                    'Schalte kein Licht im Wohnzimmer an',
                    'Dimme das Licht im Wohnzimmer auf 30 oder 60 Prozent',
                    'Dimme das Licht im Wohnzimmer auf -30 Prozent',
                    'Dimme das Licht im Wohnzimmer auf 150 Prozent',
                    'Schalte das Licht im Wohnzimmer ein und dann aus']
        for text in requests:
            with self.subTest(text=text):
                self.calls.clear()
                self.execute(text)
                self.assertFalse(any(call[0] == 'PUT' for call in self.calls))

    def test_duplicate_names_require_clarification(self):
        duplicate = RESOURCES + [{'type': 'light', 'id': '44444444-4444-4444-4444-444444444444', 'metadata': {'name': 'Wohnzimmer'}}]
        def bridge(host, fingerprint, method, path, key, body=None):
            self.assertEqual(method, 'GET')
            return {'data': duplicate, 'errors': []}
        self.assertIn('eindeutigen Hue', handle_hue('Licht im Wohnzimmer', ('on', None), self.config, bridge))

    def test_same_name_room_with_exactly_one_matching_light_is_unambiguous(self):
        device = '44444444-4444-4444-4444-444444444444'
        resources = [
            {'type': 'room', 'id': ROOM, 'metadata': {'name': 'Büro'},
             'services': [{'rtype': 'grouped_light', 'rid': GROUP}],
             'children': [{'rtype': 'device', 'rid': device}]},
            {'type': 'light', 'id': LIGHT, 'metadata': {'name': 'Büro'}, 'owner': {'rtype': 'device', 'rid': device}},
        ]
        calls = []
        def bridge(host, fingerprint, method, path, key, body=None):
            calls.append((method, path, body))
            return {'data': resources if method == 'GET' else [{'rid': LIGHT, 'rtype': 'light'}]}
        text = 'Mach das Büro an'
        self.assertIn('angenommen', handle_hue(text, hue_intent(text), self.config, bridge))
        self.assertEqual(calls[-1], ('PUT', '/clip/v2/resource/light/' + LIGHT, {'on': {'on': True}}))
        resources.append({'type': 'light', 'id': '55555555-5555-5555-5555-555555555555',
                          'metadata': {'name': 'Zweites Licht'}, 'owner': {'rtype': 'device', 'rid': device}})
        calls.clear()
        self.assertIn('eindeutigen Hue', handle_hue(text, hue_intent(text), self.config, bridge))
        self.assertEqual([call[0] for call in calls], ['GET'])

    def test_unavailable_bridge_and_no_confirmation_are_not_reported_as_success(self):
        def failed(*args):
            raise HueError('Bridge nicht erreichbar.')
        self.assertIn('nicht erreichbar', handle_hue('Licht Wohnzimmer an', ('on', None), self.config, failed))
        def no_ack(host, fingerprint, method, path, key, body=None):
            return {'errors': [], 'data': RESOURCES if method == 'GET' else []}
        self.assertIn('nicht bestätigt', handle_hue('Licht Wohnzimmer an', ('on', None), self.config, no_ack))

    def test_unconfigured_hue_and_unsupported_color_are_clear(self):
        self.config.unlink()
        self.assertIn('noch nicht eingerichtet', self.execute('Schalte das Licht im Wohnzimmer an'))
        self.config.write_text(json.dumps({'host': '192.168.1.2', 'fingerprint': 'a' * 64, 'application_key': 'test-key'}))
        def bridge(host, fingerprint, method, path, key, body=None):
            self.assertEqual(method, 'GET')
            return {'data': [{'type': 'light', 'id': LIGHT, 'metadata': {'name': 'Stehlampe'}}]}
        self.assertIn('keine Farben', handle_hue('Mach das Licht Stehlampe blau', ('color', 'blau'), self.config, bridge))

    def test_certificate_mismatch_stops_before_key_or_body_is_sent(self):
        conn = Mock()
        conn.sock.getpeercert.return_value = b'wrong-certificate'
        with patch('cosmobot.hue.http.client.HTTPSConnection', return_value=conn):
            with self.assertRaises(HueError):
                request('192.168.1.2', 'a' * 64, 'PUT', '/clip/v2/resource/light/' + LIGHT, 'secret', {'on': {'on': True}})
        conn.request.assert_not_called()
        conn.close.assert_called_once()

    def test_correct_fingerprint_is_checked_before_request(self):
        cert = b'bridge-certificate'
        conn = Mock()
        conn.sock.getpeercert.return_value = cert
        conn.getresponse.return_value = SimpleNamespace(status=200, read=lambda limit: b'{"data": [], "errors": []}')
        with patch('cosmobot.hue.http.client.HTTPSConnection', return_value=conn):
            request('192.168.1.2', hashlib.sha256(cert).hexdigest(), 'GET', '/clip/v2/resource', 'test-key')
        self.assertEqual(conn.request.call_args.kwargs['headers']['hue-application-key'], 'test-key')

    def test_pairing_saves_private_configuration_without_printing_key(self):
        path = Path(self.tmp.name) / 'paired.json'
        response = [{'success': {'username': 'private-test-key'}}]
        with patch('cosmobot.hue_setup.CONFIG', path), \
             patch('cosmobot.hue_setup.certificate_fingerprint', return_value='a' * 64), \
             patch('cosmobot.hue_setup.request', return_value=response), \
             patch('builtins.input', side_effect=['ja', '']), \
             patch('sys.stdout', new_callable=io.StringIO) as stdout:
            self.assertEqual(hue_setup(['192.168.1.2']), 0)
        self.assertNotIn('private-test-key', stdout.getvalue())
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text())['application_key'], 'private-test-key')

    def test_listing_is_read_only(self):
        answer = self.execute('Welche Lichter habe ich?')
        self.assertIn('Wohnzimmer', answer)
        self.assertIn('Stehlampe', answer)
        self.assertEqual([call[0] for call in self.calls], ['GET'])


class WeatherTests(unittest.TestCase):
    def geo(self):
        return {'results': [{'name': 'Berlin', 'country': 'Deutschland', 'country_code': 'DE', 'admin1': 'Berlin', 'latitude': 52.52, 'longitude': 13.41}]}

    def get(self, url, params):
        if 'geocoding' in url:
            return self.geo()
        return {'current': {'temperature_2m': 12.5, 'weather_code': 3, 'precipitation': 0, 'time': '2026-12-02T15:00'},
                'daily': {'temperature_2m_min': [5, 6], 'temperature_2m_max': [10, 11],
                          'weather_code': [3, 61], 'precipitation_probability_max': [40, 70]}}

    def test_current_and_tomorrow_use_actual_data(self):
        current = handle_weather(weather_intent('Wie ist das Wetter in Berlin?'), get=self.get)
        self.assertIn('Berlin', current)
        self.assertIn('15:00 Uhr', current)
        self.assertIn('bedeckt', current)
        tomorrow = handle_weather(weather_intent('Regnet es morgen in Berlin?'), get=self.get)
        self.assertIn('morgen', tomorrow)
        self.assertIn('70 Prozent', tomorrow)
        self.assertIn('höchste stündliche', tomorrow)

    def test_missing_and_ambiguous_location_do_not_guess(self):
        self.assertIn('nenne den Ort', handle_weather(weather_intent('Wie ist das Wetter?'), get=self.get, default_location=''))
        duplicate = self.geo()['results'][0].copy()
        duplicate.update(country='USA', country_code='US', latitude=44.4, longitude=-71.2)
        def geo(url, params):
            return {'results': self.geo()['results'] + [duplicate]}
        with self.assertRaisesRegex(Exception, 'mehrfach'):
            find_location('Berlin', geo)
        self.assertEqual(find_location('Berlin, Deutschland', geo)['country_code'], 'DE')

    def test_compound_place_accepts_unique_first_part_but_does_not_guess_ambiguously(self):
        place = {'name': 'Korntal-Münchingen', 'country': 'Deutschland', 'latitude': 48.83, 'longitude': 9.12}
        def geo(url, params):
            return {'results': [place]}
        self.assertEqual(find_location('Korntal', geo)['name'], 'Korntal-Münchingen')
        other = dict(place, name='Korntal-Anderswo')
        with self.assertRaisesRegex(Exception, 'mehrfach'):
            find_location('Korntal', lambda url, params: {'results': [place, other]})
        exact = dict(place, name='Korntal')
        self.assertEqual(find_location('Korntal', lambda url, params: {'results': [place, exact]})['name'], 'Korntal')

    def test_configured_spoken_alias_uses_default_place_only_for_exact_alias(self):
        place = {'name': 'Korntal-Münchingen', 'country': 'Deutschland', 'latitude': 48.83, 'longitude': 9.12}
        queries = []
        def get(url, params):
            if 'geocoding' in url:
                queries.append(params['name'])
                return {'results': [place]}
            return self.get(url, params)
        with patch.dict(os.environ, {'COSMOBOT_WEATHER_LOCATION_ALIASES': 'Konthal-Münchening|Kornthal-Münchingen'}):
            answer = handle_weather(weather_intent('Wie ist das Wetter in Konthal-Münchening?'), get=get,
                                    default_location='Korntal-Münchingen, Deutschland')
            self.assertIn('Korntal-Münchingen', answer)
            self.assertEqual(queries, ['Korntal-Münchingen'])
            handle_weather(weather_intent('Wie ist das Wetter in Berlin?'), get=get,
                           default_location='Korntal-Münchingen, Deutschland')
            self.assertEqual(queries[-1], 'berlin')

    def test_weather_failure_and_missing_values_are_honest(self):
        def no_data(url, params):
            return self.geo() if 'geocoding' in url else {'current': None}
        self.assertIn('fehlen', handle_weather(weather_intent('Wetter in Berlin?'), get=no_data))

    def test_date_and_time_are_local_and_do_not_call_network(self):
        instant = datetime.datetime(2026, 12, 2, 15, 7)
        self.assertEqual(local_info('Wie spät ist es?', instant), 'Es ist 15 Uhr 07.')
        self.assertEqual(local_info('Welcher Tag ist heute?', instant), 'Heute ist Mittwoch, der 2. Dezember 2026.')
        self.assertIsNone(local_info('Erzähl mir eine Geschichte', instant))


class SmartDispatchTests(unittest.TestCase):
    def test_hue_weather_and_time_bypass_model_and_robot_motion(self):
        with patch('builtins.input', side_effect=['Mach das Licht im Wohnzimmer an', 'Wie ist das Wetter in Berlin?', 'Wie spät ist es?', '/ende']), \
             patch('cosmobot.__main__.handle_hue', return_value='Hue erledigt.') as hue, \
             patch('cosmobot.__main__.handle_weather', return_value='Wetter erledigt.') as weather, \
             patch('cosmobot.__main__.DemoConversation.reply', side_effect=AssertionError('unexpected model call')), \
             patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(main(['--ki', 'demo', '--roboter', 'demo', '--eingabe', 'text']), 0)
        hue.assert_called_once()
        weather.assert_called_once()
        self.assertIn('Hue erledigt.', output.getvalue())
        self.assertIn('Wetter erledigt.', output.getvalue())
        self.assertIn('Es ist', output.getvalue())


if __name__ == '__main__':
    unittest.main()
