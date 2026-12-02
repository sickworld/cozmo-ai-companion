import unittest

from cosmobot.personality import Personality


class AlwaysFunny:
    def random(self):
        return 0

    def choice(self, choices):
        return choices[0]


class PersonalityTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.personality = Personality(rng=AlwaysFunny(), clock=lambda: self.now)

    def test_repeated_successful_movements_get_an_occasional_remark(self):
        result = "Ich bin ein Stück vorgefahren."
        self.assertEqual(self.personality.movement("forward", result), result)
        self.assertEqual(self.personality.movement("forward", result), result)
        self.assertIn("Gabelstapler", self.personality.movement("forward", result))
        for _ in range(4):
            self.assertEqual(self.personality.movement("forward", result), result)
        self.now += 181
        self.assertIn("Gabelstapler", self.personality.movement("forward", result))

    def test_failures_and_safety_messages_are_not_misrepresented(self):
        failure = "Die Bewegung hat leider nicht geklappt."
        self.assertTrue(self.personality.movement("forward", failure).startswith(failure))
        self.now += 181
        warning = "Hier erkenne ich eine Kante. Bitte setz mich an einen sicheren Platz."
        self.assertEqual(self.personality.movement("forward", warning), warning)
        self.assertEqual(self.personality.movement("forward", failure, interrupted=True), failure)

    def test_greetings_require_a_recognized_name_and_are_not_repeated(self):
        self.assertIsNone(self.personality.greeting(None))
        self.assertIsNotNone(self.personality.greeting("Alex"))
        self.now += 181
        self.assertIsNone(self.personality.greeting("ALEX"))
        self.assertIsNotNone(self.personality.greeting("Sam"))

    def test_battery_warning_is_preserved_when_a_remark_is_added(self):
        warning = self.personality.battery_warning()
        self.assertIn("Mein Akku ist niedrig", warning)
        self.assertIn("Ladestation", warning)
        self.assertIn("Elektronen-Snack", warning)
        self.assertEqual(self.personality.battery_warning(), "Mein Akku ist niedrig. Ich sollte bald auf meine Ladestation.")

    def test_hue_acknowledgements_are_playful_only_for_accepted_commands(self):
        accepted = "Die Hue Bridge hat den Befehl für Büro angenommen."
        self.assertIn("Büro", self.personality.hue(("on", None), accepted))
        error = "Die Hue Bridge ist nicht erreichbar."
        self.assertEqual(error, self.personality.hue(("on", None), error))

    def test_fist_bump_speech_is_warm_but_preserves_the_outcome(self):
        technical = "Ich habe eine Gabelbewegung erkannt, aber die High-Five-Animation hat nicht geklappt."
        self.assertEqual(self.personality.friendly_movement("highfive", technical),
                         "Yeah, Fist Bump! Meinen Jubeltanz übe ich noch.")
        blocked = "High Five angehalten: Bitte stell mich sicher ab."
        self.assertEqual(self.personality.friendly_movement("highfive", blocked), blocked)
        self.assertEqual(self.personality.friendly_movement("forward", technical), technical)

    def test_conscience_is_contextual_and_has_its_own_cooldown(self):
        self.assertIn("Gewissen", self.personality.conscience("light_on"))
        self.assertIsNone(self.personality.conscience("timer"))
        self.now += 120
        self.assertIn("Zeit", self.personality.conscience("timer"))
        self.now += 120
        self.assertIsNone(self.personality.conscience("unknown"))


if __name__ == "__main__":
    unittest.main()
