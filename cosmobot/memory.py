"""Explicit, local and user-controlled conversation notes."""

import json
import os
from pathlib import Path
import re
import tempfile

MEMORY_PATH = Path(__file__).resolve().parent.parent / ".cosmobot-memory.json"
_SAVE = re.compile(r"^(?:bitte\s+)?merk(?:e)?\s+dir\s*[:,]?\s+(.+?)\s*[.!?]*$", re.IGNORECASE)
_SHOW = re.compile(r"^(?:was\s+(?:hast\s+du\s+dir\s+gemerkt|weißt\s+du\s+über\s+mich)|was\s+merkst\s+du\s+dir)[.!?]*$", re.IGNORECASE)
_CLEAR = re.compile(r"^(?:bitte\s+)?vergiss\s+(?:alles,?\s+was\s+du\s+dir\s+gemerkt\s+hast|deine\s+notizen)[.!?]*$", re.IGNORECASE)


class Memory:
    def __init__(self, path=MEMORY_PATH):
        self.path = Path(path)

    def read(self):
        if not self.path.exists():
            return []
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError("ungültige Notizen")
            return value[-20:]
        except (OSError, ValueError) as exc:
            raise RuntimeError("Die lokalen Notizen konnten nicht gelesen werden.") from exc

    def write(self, notes):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".cosmobot-notes-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(notes[-20:], file, ensure_ascii=False)
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def handle(self, text):
        text = text.strip()
        if _CLEAR.fullmatch(text):
            self.write([])
            return "Meine gespeicherten Notizen sind gelöscht."
        if _SHOW.fullmatch(text):
            notes = self.read()
            return "Ich habe mir gemerkt: " + "; ".join(notes) if notes else "Ich habe noch keine Notizen gespeichert."
        match = _SAVE.fullmatch(text)
        if match:
            note = match.group(1).strip(" .!?")
            if not note or len(note) > 300:
                return "Bitte sag mir eine kurze Notiz."
            notes = self.read()
            notes.append(note)
            self.write(notes)
            return "Das merke ich mir."
        return None
