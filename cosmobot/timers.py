"""Bounded in-process timers; robot actions are performed by the main loop."""

import re
import time

WORDS = {'ein': 1, 'eine': 1, 'einen': 1, 'einer': 1, 'eins': 1, 'zwei': 2, 'drei': 3,
         'vier': 4, 'fünf': 5, 'sechs': 6, 'sieben': 7, 'acht': 8, 'neun': 9, 'zehn': 10,
         'elf': 11, 'zwölf': 12, 'fünfzehn': 15, 'zwanzig': 20, 'dreißig': 30, 'sechzig': 60}


class TimerDue(Exception):
    """Stop passive listening so the main loop can deliver a timer."""


def timer_intent(text):
    value = text.strip().casefold()
    if re.fullmatch(r'(?:stoppe?|lösche|beende|stornier(?:e)?)\s+(?:(?:den|meinen|alle)\s+)?(?:timer|wecker|erinnerungen?)[.!?]*', value):
        return {'action': 'cancel'}
    if re.fullmatch(r'(?:wie lange|wie viel zeit|wann)(?:\s+(?:läuft|noch|bleibt|ist|mein|der|timer|übrig|fertig))*[?!.]*', value) and 'timer' in value:
        return {'action': 'remaining'}
    if not (re.search(r'\b(?:timer|wecker)\b', value) or re.search(r'\berinner(?:e|st)?\s+mich\b', value)):
        return None
    if re.search(r'\b(?:nicht|kein(?:e|en|em|er|es)?|ohne|falls|wenn|vielleicht|oder)\b', value):
        return {'action': 'clarify'}
    match = re.search(r'\b(?:in|auf|für|nach)\s+(\d+|[a-zäöüß]+)\s*(sekunden?|minuten?|stunden?)\b', value)
    if not match:
        return {'action': 'clarify'}
    number, unit = match.groups()
    count = int(number) if number.isdigit() else WORDS.get(number)
    multiplier = 1 if unit.startswith('sekund') else 60 if unit.startswith('minut') else 3600
    duration = count * multiplier if count is not None else 0
    if not 1 <= duration <= 24 * 3600:
        return {'action': 'invalid'}
    label_match = re.search(r'\ban\s+(.+?)[.!?]*$', value)
    label = label_match.group(1).strip() if label_match else ''
    if len(label) > 80:
        return {'action': 'clarify'}
    return {'action': 'start', 'seconds': duration, 'label': label}


class Timers:
    def __init__(self, clock=None):
        self.clock = clock or time.monotonic
        self.items = []

    def handle(self, intent):
        action = intent['action']
        if action == 'start':
            if len(self.items) >= 5:
                return 'Ich habe schon fünf Timer. Bitte beende zuerst einen.'
            self.items.append({'deadline': self.clock() + intent['seconds'], 'label': intent['label']})
            self.items.sort(key=lambda item: item['deadline'])
            minutes, seconds = divmod(intent['seconds'], 60)
            duration = (f'{minutes} Minuten' if minutes else f'{seconds} Sekunden')
            if minutes and seconds:
                duration += f' und {seconds} Sekunden'
            return f'Okay, ich erinnere dich in {duration}.'
        if action == 'cancel':
            if not self.items:
                return 'Es läuft gerade kein Timer.'
            self.items.clear()
            return 'Okay, die Timer sind gelöscht.'
        if action == 'remaining':
            if not self.items:
                return 'Es läuft gerade kein Timer.'
            remaining = max(0, int(self.items[0]['deadline'] - self.clock() + .999))
            return f'Der nächste Timer läuft noch ungefähr {remaining} Sekunden.'
        if action == 'invalid':
            return 'Bitte wähle eine Zeit zwischen einer Sekunde und 24 Stunden.'
        return 'Sag zum Beispiel: Stell einen Timer auf fünf Minuten, oder erinnere mich in zehn Minuten an die Pizza.'

    def ready(self):
        return bool(self.items and self.items[0]['deadline'] <= self.clock())

    def pop_due(self):
        return self.items.pop(0) if self.ready() else None

    def check(self):
        if self.ready():
            raise TimerDue()


def timer_message(timer):
    label = timer.get('label', '')
    return f'Deine Erinnerung: {label}. Die Zeit ist um!' if label else 'Dein Timer ist abgelaufen. Die Zeit ist um!'
