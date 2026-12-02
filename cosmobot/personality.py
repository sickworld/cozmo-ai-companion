"""Occasional, context-specific remarks for Cozmo's conversation."""

import random
import time


class Personality:
    def __init__(self, rng=None, clock=None, cooldown=180):
        self.rng = rng or random
        self.clock = clock or time.monotonic
        self.cooldown = cooldown
        self.last_remark = None
        self.greeted_names = set()
        self.consecutive_moves = 0

    def _remark(self, choices, chance):
        now = self.clock()
        if self.last_remark is not None and now - self.last_remark < self.cooldown:
            return None
        if self.rng.random() >= chance:
            return None
        self.last_remark = now
        return self.rng.choice(choices)

    def movement(self, direction, answer, interrupted=False):
        successes = {
            "forward": "Ich bin ein Stück vorgefahren.",
            "backward": "Ich bin ein Stück zurückgefahren.",
            "left": "Ich habe mich nach links gedreht.",
            "right": "Ich habe mich nach rechts gedreht.",
        }
        if interrupted:
            self.consecutive_moves = 0
            return answer
        if direction in successes and answer == successes[direction]:
            self.consecutive_moves += 1
            if self.consecutive_moves >= 3:
                remark = self._remark(("Ich bin ein Roboter, kein Gabelstapler!", "Meine Räder bekommen heute ein gutes Training!"), 0.45)
                if remark:
                    self.consecutive_moves = 0
                    return answer + " " + remark
        else:
            self.consecutive_moves = 0
            if answer == "Die Bewegung hat leider nicht geklappt.":
                remark = self._remark(("Hoppla, das war wohl ein Fehlstart.", "Ups, meine Räder brauchen noch etwas Übung."), 0.4)
                if remark:
                    return answer + " " + remark
        return answer

    def conversation(self):
        self.consecutive_moves = 0

    def greeting(self, name):
        if not name or name.casefold() in self.greeted_names:
            return None
        remark = self._remark(("Ah, mein Lieblingsmensch!", "Schön, dich wiederzusehen!"), 0.35)
        if remark:
            self.greeted_names.add(name.casefold())
        return remark

    def battery_warning(self):
        warning = "Mein Akku ist niedrig. Ich sollte bald auf meine Ladestation."
        remark = self._remark(("Ich brauche einen kleinen Elektronen-Snack!", "Meine Batterien träumen schon vom Mittagsschlaf."), 0.4)
        return warning + (" " + remark if remark else "")
