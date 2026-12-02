"""A bounded reaction game using a Hue cue and a connected Cozmo cube."""

import random
import re
import time

from .hue import flash_light


def game_intent(text):
    value = text.casefold().strip().strip(' .!?')
    if not re.search(r'\b(?:lichtspiel|reaktionsspiel)\b', value):
        return None
    if re.search(r'\b(?:nicht|kein(?:e|en|em|er|es)?|ohne|falls|wenn|vielleicht|oder)\b', value):
        return {'name': ''}
    match = re.fullmatch(r'(?:(?:spiel(?:e)?|starte|start)\s+)?(?:(?:das|ein)\s+)?(?:lichtspiel|reaktionsspiel)(?:\s+(?:mit|an)\s+(?:(?:der|die|dem|das|lampe|licht)\s+)*(.+))?', value)
    return {'name': match.group(1).strip() if match and match.group(1) else ''}


def run_game(robot, name, flash=flash_light, delay=None, wall_clock=None):
    """One round; never turn on, recolor or permanently change a Hue light."""
    if not name:
        return {'message': 'Sag zum Beispiel: Starte das Lichtspiel mit der Lampe Büro.'}
    if not hasattr(robot, 'game_wait') or not hasattr(robot, 'capability'):
        return {'message': 'Für das Lichtspiel brauche ich Cozmo im SDK-Modus und einen verbundenen Würfel.'}
    status = robot.capability('cube_status')
    if not status.get('count'):
        return {'message': 'Ich brauche für das Lichtspiel einen verbundenen Würfel.'}
    interrupted = robot.say('Wenn das Licht blinkt, tippe schnell auf meinen Würfel!')
    if interrupted:
        return {'interrupted': True, 'interrupt_reason': getattr(robot, 'last_speech_interrupt_reason', None)}
    seconds = (delay or random.uniform)(1.0, 3.0)
    print('Lichtspiel: Ich warte auf einen zufälligen Start …', flush=True)
    wait = robot.game_wait('delay', seconds=seconds)
    if wait.get('interrupted'):
        return wait
    started = (wall_clock or time.time)()
    ok, detail = flash(name)
    print('Lichtspiel: ' + detail, flush=True)
    if not ok:
        return {'message': detail}
    result = robot.game_wait('tap', seconds=6, since=started)
    if result.get('interrupted'):
        return result
    if result.get('tapped'):
        return {'message': 'Treffer! Das war flink!'}
    return {'message': result.get('message') or 'Fast! Beim nächsten Mal klappt es bestimmt.'}
