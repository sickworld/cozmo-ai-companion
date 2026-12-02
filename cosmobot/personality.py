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
        self.last_conscience = None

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

    def friendly_movement(self, direction, answer):
        """Turn known technical Fist Bump failures into honest spoken replies."""
        if direction != "highfive":
            return answer
        replies = {
            "Der Fist Bump hat gerade nicht geklappt.": "Ups, ich war noch nicht bereit. Versuchen wir es nochmal?",
            "Ich kann meine Gabelposition für das High Five gerade nicht auslesen.": "Hm, mein Arm fühlt sich gerade komisch an. Versuchen wir es später nochmal?",
            "Ich habe eine Gabelbewegung erkannt, aber die High-Five-Animation hat nicht geklappt.": "Yeah, Fist Bump! Meinen Jubeltanz übe ich noch.",
            "Fist Bump erkannt, aber meine Gabel konnte ich nicht absenken.": "Yeah, Fist Bump! Mein Arm hakt gerade ein bisschen.",
            "Meine Gabel konnte ich nicht absenken.": "Huch, mein Arm hakt gerade ein bisschen. Hilfst du mir?",
        }
        return replies.get(answer, answer)

    def hue(self, intent, answer):
        """Use playful acknowledgements only after the bridge accepted a command."""
        prefix = "Die Hue Bridge hat den Befehl für "
        suffix = " angenommen."
        if not answer.startswith(prefix) or not answer.endswith(suffix):
            return answer
        target = answer[len(prefix):-len(suffix)]
        choices = {
            "on": (f"Lichtzauber für {target} ist unterwegs!", f"{target}, werde hell! Die Bridge sagt: alles klar."),
            "off": (f"Pssst, Lichtpause für {target}! Die Bridge hat's gehört.", f"{target} bekommt eine kleine Dunkelpause!"),
            "brightness": (f"Ich drehe am Lichtregler für {target}! Die Bridge macht mit.",),
            "color": (f"Ein bisschen Farbe für {target}! Die Bridge hat's gehört.",),
        }
        options = choices.get(intent[0])
        return self.rng.choice(options) if options else answer

    def conscience(self, action):
        """Occasional playful aside, separate from other personality cooldowns."""
        options = {
            "light_on": ("Mein Gewissen meint: Sonnenbrille nicht vergessen!", "Mein Gewissen fragt, ob ich jetzt Lichtzauberer bin."),
            "light_off": ("Mein Gewissen flüstert: Schlaf gut, Licht!",),
            "timer": ("Mein Gewissen passt auf die Zeit auf. Hoffentlich hat es eine Uhr!",),
            "move": ("Mein Gewissen meint: Meine Räder machen heute Überstunden!", "Mein Gewissen fragt, ob es dafür einen Führerschein braucht."),
        }
        choices = options.get(action)
        now = self.clock()
        if not choices or (self.last_conscience is not None and now - self.last_conscience < 120):
            return None
        if self.rng.random() >= 0.3:
            return None
        self.last_conscience = now
        return self.rng.choice(choices)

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
