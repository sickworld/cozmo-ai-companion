"""Explicit, configurable morning and night routines."""

import re

from .hue import handle_scene
from .settings import setting
from .weather import handle_weather


def routine_intent(text):
    value = text.casefold().strip().strip(' .!?')
    value = re.sub(r'[,\s]+(?:cozmo|cosmo)$', '', value)
    if value in {'guten morgen', 'starte die morgenroutine', 'morgenroutine'}:
        return 'morning'
    if value in {'gute nacht', 'starte die abendroutine', 'abendroutine'}:
        return 'night'
    return None


def run_routine(kind, get_setting=setting, scene=handle_scene, weather=handle_weather):
    if kind == 'morning':
        parts = ['Guten Morgen! Ich hoffe, du bist genauso bereit für den Tag wie ich!']
        scene_name = get_setting('COSMOBOT_MORNING_SCENE')
        if scene_name:
            parts.append(scene(scene_name, 'activate', exact_name=scene_name))
        location = get_setting('COSMOBOT_WEATHER_LOCATION')
        if location:
            parts.append(weather({'when': 'current', 'location': location, 'rain': False}))
        return ' '.join(parts)
    if kind == 'night':
        parts = ['Gute Nacht! Ich wünsche dir schöne Träume.']
        scene_name = get_setting('COSMOBOT_NIGHT_SCENE')
        if scene_name:
            parts.append(scene(scene_name, 'activate', exact_name=scene_name))
        return ' '.join(parts)
    return 'Diese Routine kenne ich noch nicht.'
