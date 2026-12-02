"""Small offline answers for time and calendar questions."""

from datetime import datetime
import re


def local_info(text, now=None):
    normalized = text.casefold().strip().strip(' .!?')
    instant = now or datetime.now().astimezone()
    if re.fullmatch(r'(?:wie spät ist es|wie viel uhr ist es|wie viel uhr haben wir|sag mir die uhrzeit)', normalized):
        return f'Es ist {instant.hour} Uhr {instant.minute:02d}.'
    if re.fullmatch(r'(?:welcher tag ist heute|welches datum (?:haben wir|ist heute)|welcher wochentag ist heute)', normalized):
        weekdays = ('Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag', 'Sonntag')
        months = ('Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli', 'August', 'September', 'Oktober', 'November', 'Dezember')
        return f'Heute ist {weekdays[instant.weekday()]}, der {instant.day}. {months[instant.month - 1]} {instant.year}.'
    return None
