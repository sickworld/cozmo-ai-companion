"""Recognize a small set of explicit German movement commands."""

import re

_PREFIX = r"(?:(?:ja|genau|und),?\s+)?(?:(?:bitte|cozmo|cosmo)\s+)*(?:(?:kannst|könntest)\s+du\s+)?(?:(?:mal|bitte)\s+)*"
_SUFFIX = r"(?:\s+(?:bitte|mal))?[.!?]*"
_DRIVE = re.compile(_PREFIX + r"(?:fahr|fahre|fahrt|fährt|fährst)(?:\s+(?:mal|bitte))?(?:\s+ein\s+(?:kleines\s+)?stück)?\s+(vor|vorwärts|nach\s+vorne|zurück|rückwärts|nach\s+hinten)" + _SUFFIX, re.IGNORECASE)
_TURN = re.compile(_PREFIX + r"(?:dreh|drehe|drehst)(?:\s+dich)?(?:\s+(?:mal|bitte))?(?:\s+(?:nach\s+)?(links|rechts))?" + _SUFFIX, re.IGNORECASE)
_SPIN = re.compile(_PREFIX + r"(?:dreh|drehe|drehst)(?:\s+dich)?(?:\s+(?:mal|bitte))?\s+(?:(?:einmal|ganz)\s+)?im\s+kreis" + _SUFFIX, re.IGNORECASE)
_DANCE = re.compile(_PREFIX + r"(?:(?:tanz|tanze|tanzen)(?:\s+und\s+(?:beatbox|beatboxe|beatboxen))?|(?:beatbox|beatboxe|beatboxen)\s+und\s+(?:tanz|tanze|tanzen))" + _SUFFIX, re.IGNORECASE)
_SONG = re.compile(_PREFIX + r"(?:(?:sing|singe|singst|singen)(?:\s+mir)?\s+(?:(?:ein|einmal\s+ein|mal\s+ein)\s+)?(?:kinderlied|lied|alle\s+meine\s+entchen)|(?:sing|singe|singen)(?:\s+mal)?|(?:spiel|spiele)\s+(?:mir\s+)?(?:alle\s+meine\s+entchen|ein\s+kinderlied))" + _SUFFIX, re.IGNORECASE)
_SONG_QUESTION = re.compile(r"(?:kannst|könntest)\s+du\s+(?:mir\s+)?(?:ein\s+)?(?:kinderlied|lied|alle\s+meine\s+entchen)\s+singen" + _SUFFIX, re.IGNORECASE)
_LIFT_DOWN = re.compile(_PREFIX + r"(?:(?:gabel|arm)\s+(?:runter|nach\s+unten)|(?:senk|senke)\s+(?:die\s+|deine\s+)?(?:gabel|arm)(?:\s+(?:runter|nach\s+unten))?|(?:mach|mache)\s+(?:die\s+|deine\s+)?(?:gabel|arm)\s+(?:runter|nach\s+unten))" + _SUFFIX, re.IGNORECASE)
_DOCK = re.compile(
    _PREFIX + r"(?:(?:fahr|fahre|fahrt|fährt|fährst|geh|gehe|gehst)(?:\s+(?:mal|bitte))?\s+"
    r"(?:(?:zurück\s+)?(?:(?:zum|zum\s+lade|zur|zu\s+deiner|auf\s+die|auf\s+deine)\s+"
    r"(?:dock|station|ladestation|ladestelle))|nach\s+hause|ins\s+bett|schlafen)"
    r"|(?:dock|docke)\s+(?:an|ein)|(?:verzieh|verziehe|verpiss|verpisse)\s+dich"
    r"|hau\s+ab|lass\s+mich\s+in\s+ruhe)" + _SUFFIX,
    re.IGNORECASE,
)
_DOCK_SHORT = re.compile(
    _PREFIX + r"(?:(?:ab\s+)?(?:zur|zum|auf\s+die|zu\s+deiner)\s+"
    r"(?:station|ladestation|ladestelle|dock)|(?:ab\s+)?nach\s+hause|ab\s+ins\s+bett)" + _SUFFIX,
    re.IGNORECASE,
)


def movement_command(text):
    text = text.strip()
    if _DOCK.fullmatch(text) or _DOCK_SHORT.fullmatch(text):
        return "dock"
    if _SPIN.fullmatch(text):
        return "spin"
    if _DANCE.fullmatch(text):
        return "dance"
    if _SONG.fullmatch(text) or _SONG_QUESTION.fullmatch(text):
        return "song"
    if _LIFT_DOWN.fullmatch(text):
        return "lift_down"
    match = _DRIVE.fullmatch(text)
    if match:
        return "backward" if match.group(1).lower() in {"zurück", "rückwärts", "nach hinten"} else "forward"
    match = _TURN.fullmatch(text)
    if match:
        return "right" if (match.group(1) or "").lower() == "rechts" else "left"
    return None
