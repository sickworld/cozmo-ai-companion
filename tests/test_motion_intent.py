import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from cosmobot.motion_intent import interpret_motion


class MotionIntentTests(unittest.TestCase):
    def make_client(self, response):
        create = Mock(return_value=SimpleNamespace(output_text=response))
        return SimpleNamespace(responses=SimpleNamespace(create=create))

    def test_flexible_request_returns_only_bounded_actions(self):
        client = self.make_client(json.dumps({"intent": "execute", "actions": ["forward_left", "backward"]}))
        result = interpret_motion(client, "example-model", "Fahr ein bisschen nach links und danach rückwärts")
        self.assertEqual(result, {"intent": "execute", "actions": ["forward_left", "backward"]})
        arguments = client.responses.create.call_args.kwargs
        self.assertFalse(arguments["store"])
        self.assertEqual(arguments["text"]["format"]["type"], "json_schema")

    def test_negated_conditional_and_numeric_requests_never_get_a_motion_plan(self):
        client = self.make_client("")
        for text in ("Fahr nicht nach links", "Fahr vor, wenn ich es sage", "Fahr fünf Meter vor", "Fahr 20 cm vor"):
            self.assertEqual(interpret_motion(client, "model", text), {"intent": "clarify", "actions": []})
        client.responses.create.assert_not_called()

    def test_unaddressed_description_cannot_become_a_movement(self):
        client = self.make_client("")
        self.assertIsNone(interpret_motion(client, "model", "Mein Auto fährt nach links."))
        self.assertIsNone(interpret_motion(client, "model", "Hallo, wie geht es dir?"))
        client.responses.create.assert_not_called()

    def test_malformed_unknown_and_oversized_actions_fail_closed(self):
        for output in ("not json", json.dumps({"intent": "execute", "actions": ["dance"]}),
                       json.dumps({"intent": "execute", "actions": ["forward"] * 4}),
                       json.dumps({"intent": "execute", "actions": []}), json.dumps({"intent": [], "actions": []}),
                       json.dumps({"intent": "chat", "actions": ["forward"]})):
            result = interpret_motion(self.make_client(output), "model", "Fahr ein kleines bisschen vor")
            self.assertEqual(result, {"intent": "clarify", "actions": []})

    def test_noncommand_conversation_is_not_sent_to_the_robot(self):
        client = self.make_client(json.dumps({"intent": "chat", "actions": []}))
        self.assertIsNone(interpret_motion(client, "model", "Kannst du mir erklären, wie du rückwärts fährst?"))


if __name__ == "__main__":
    unittest.main()
