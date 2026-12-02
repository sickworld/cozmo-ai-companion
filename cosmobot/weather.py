"""Small Open-Meteo weather queries with explicit location handling."""

import json
import math
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .settings import setting


class WeatherError(Exception):
    pass


def weather_intent(text):
    text = text.strip().casefold()
    if not re.search(r'\b(?:wetter|temperatur|regnet|regnen|regenwahrscheinlichkeit)\b', text):
        return None
    if not (text.endswith('?') or re.search(r'\b(?:wie|was|wird|ist|regnet|sag|sage|zeige|zeig)\b', text)):
        return None
    when = 'tomorrow' if re.search(r'\bmorgen\b', text) else 'today' if re.search(r'\bheute\b', text) else 'current'
    match = re.search(r'\bin\s+([\wäöüß .,-]+?)(?:\s+(?:heute|morgen|gerade|aktuell))?[?.!]*$', text)
    location = match.group(1).strip(' ,.') if match else ''
    rain = bool(re.search(r'\b(?:regnet|regnen|regenwahrscheinlichkeit)\b', text))
    return {'when': when, 'location': location, 'rain': rain}


def get_json(url, params):
    try:
        req = Request(url + '?' + urlencode(params), headers={'User-Agent': 'CosmoBot/1.0', 'Accept': 'application/json'})
        with urlopen(req, timeout=6) as response:
            raw = response.read(1_000_001)
        if len(raw) > 1_000_000:
            raise WeatherError('Die Wetterantwort ist zu groß.')
        result = json.loads(raw)
        if not isinstance(result, dict) or result.get('error'):
            raise WeatherError('Der Wetterdienst hat die Anfrage nicht beantwortet.')
        return result
    except WeatherError:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise WeatherError('Der Wetterdienst ist gerade nicht erreichbar.') from exc


def _normalize(value):
    return re.sub(r'\s+', ' ', value.strip().casefold())


def find_location(location, get=get_json):
    parts = [part.strip() for part in location.split(',') if part.strip()]
    if not parts or len(parts) > 3 or len(parts[0]) < 2 or len(location) > 120:
        raise WeatherError('Nenne mir bitte einen Ort für das Wetter.')
    response = get('https://geocoding-api.open-meteo.com/v1/search',
                   {'name': parts[0], 'count': 20, 'language': 'de', 'format': 'json'})
    candidates = []
    results = response.get('results')
    if results is not None and not isinstance(results, list):
        raise WeatherError('Der Wetterdienst hat ungültige Ortsdaten geliefert.')
    for item in results or []:
        if not isinstance(item, dict) or _normalize(str(item.get('name', ''))) != _normalize(parts[0]):
            continue
        qualifiers = {_normalize(str(item.get(k) or '')) for k in ('country', 'country_code', 'admin1', 'admin2')}
        if all(_normalize(part) in qualifiers for part in parts[1:]):
            candidates.append(item)
    if not candidates:
        raise WeatherError('Diesen Ort habe ich nicht gefunden. Bitte nenne Ort und gegebenenfalls Land.')
    if len(candidates) != 1:
        raise WeatherError('Diesen Ort gibt es mehrfach. Bitte frage erneut und nenne auch Region oder Land.')
    item = candidates[0]
    lat, lon = item.get('latitude'), item.get('longitude')
    if any(not isinstance(n, (int, float)) or isinstance(n, bool) or not math.isfinite(n) for n in (lat, lon)) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise WeatherError('Der Wetterdienst hat ungültige Ortsdaten geliefert.')
    return item


def weather_description(code):
    if code == 0:
        return 'klar'
    if code in (1, 2):
        return 'teilweise bewölkt'
    if code == 3:
        return 'bedeckt'
    if code in (45, 48):
        return 'neblig'
    if code in (51, 53, 55, 56, 57):
        return 'Nieselregen'
    if code in (61, 63, 65, 66, 67, 80, 81, 82):
        return 'Regen'
    if code in (71, 73, 75, 77, 85, 86):
        return 'Schnee'
    if code in (95, 96, 99):
        return 'Gewitter'
    return 'wechselhaft oder nicht näher angegeben'


def _number(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise WeatherError('Für diese Wetterfrage fehlen gerade Daten.')
    return value


def handle_weather(intent, get=get_json, default_location=None):
    location = intent.get('location') or (setting('COSMOBOT_WEATHER_LOCATION') if default_location is None else default_location)
    if not location:
        return 'Bitte nenne den Ort in deiner Wetterfrage, zum Beispiel: Wie ist das Wetter in Berlin?'
    try:
        place = find_location(location, get)
        params = {'latitude': place['latitude'], 'longitude': place['longitude'], 'timezone': 'auto',
                  'current': 'temperature_2m,weather_code,precipitation',
                  'daily': 'temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code', 'forecast_days': 2}
        forecast = get('https://api.open-meteo.com/v1/forecast', params)
        name = place['name']
        if intent['when'] == 'current':
            current = forecast.get('current', {})
            if not isinstance(current, dict):
                raise WeatherError('Für diese Wetterfrage fehlen gerade Daten.')
            temp = round(_number(current.get('temperature_2m')))
            code = int(_number(current.get('weather_code')))
            timestamp = current.get('time', '')
            time_part = f" um {timestamp[-5:]} Uhr" if isinstance(timestamp, str) and re.search(r'\d{2}:\d{2}$', timestamp) else ''
            if intent.get('rain'):
                amount = _number(current.get('precipitation'))
                rain = 'meldet der Wetterdienst Niederschlag' if amount > 0 else 'meldet der Wetterdienst gerade keinen Niederschlag'
                return f'In {name} {rain}{time_part}. Es sind {temp} Grad.'
            return f'In {name} sind es{time_part} {temp} Grad; das Wetter ist {weather_description(code)}.'
        index = 1 if intent['when'] == 'tomorrow' else 0
        label = 'morgen' if index else 'heute'
        daily = forecast.get('daily', {})
        if not isinstance(daily, dict):
            raise WeatherError('Für diese Wetterfrage fehlen gerade Daten.')
        def field(name):
            values = daily.get(name)
            if not isinstance(values, list) or len(values) <= index:
                raise WeatherError('Für diese Wetterfrage fehlen gerade Daten.')
            return _number(values[index])
        high, low = round(field('temperature_2m_max')), round(field('temperature_2m_min'))
        code = int(field('weather_code'))
        chance = round(field('precipitation_probability_max'))
        if not 0 <= chance <= 100:
            raise WeatherError('Für diese Wetterfrage fehlen gerade Daten.')
        return (f'Für {name} werden {label} {low} bis {high} Grad und {weather_description(code)} vorhergesagt. '
                f'Die höchste stündliche Niederschlagswahrscheinlichkeit liegt bei {chance} Prozent.')
    except WeatherError as exc:
        return str(exc)
