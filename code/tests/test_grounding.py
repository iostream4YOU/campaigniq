"""Grounding rules that decide whether a local-model answer may change the plan. No model needed."""
from __future__ import annotations

import unittest

from agent import grounding, tasks
from agent.vision_checks import CONTRADICTS, content_words




class BoundedSchema(unittest.TestCase):
    def test_caps_strings_and_lists(self):
        s = tasks.bounded({"type": "object", "properties": {
            "a": {"type": "string"}, "e": {"type": "string", "enum": ["x"]},
            "l": {"type": "array", "items": {"type": "string", "maxLength": 9}}}})
        self.assertEqual(s["properties"]["a"]["maxLength"], 240)
        self.assertNotIn("maxLength", s["properties"]["e"])
        self.assertEqual(s["properties"]["l"]["maxItems"], 8)
        self.assertEqual(s["properties"]["l"]["items"]["maxLength"], 9)  # an explicit cap is kept


class SelfContradiction(unittest.TestCase):
    def test_flags_absence_wording(self):
        self.assertTrue(CONTRADICTS.search("The retail packaging is not visible in any of the tiles"))
        self.assertTrue(CONTRADICTS.search("the logo does not show"))
        self.assertFalse(CONTRADICTS.search("Tile 7 shows the box clearly"))


class Interpretation(unittest.TestCase):
    def test_quote_must_be_in_its_sentence_and_ids_must_exist(self):
        ans = {"items": [
            {"sentence_no": 1, "quote": "Keep Denver out", "scope_ids": ["scope_1", "scope_9"], "ad_ids": [],
             "effect": "exclude", "applies_today": True},
            {"sentence_no": 1, "quote": "invented words", "scope_ids": [], "ad_ids": [], "effect": "exclude",
             "applies_today": True},
            {"sentence_no": 3, "quote": "x", "scope_ids": [], "ad_ids": [], "effect": "exclude", "applies_today": True}]}
        kept, why = grounding.interpretation(ans, ["Keep Denver out of today's plan."], {"scope_1"}, set())
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["scope_ids"], ["scope_1"])
        self.assertEqual(len(why), 3)

    def test_exclusion_needs_cue_and_named_scope(self):
        scopes = {"scope_1": {"region": "Denver"}, "scope_2": {"region": "Austin"}}
        sids, _, _ = grounding.exclusion({"scope_ids": ["scope_1", "scope_2"], "ad_ids": []},
                                         "Keep Denver out of today's plan.", scopes)
        self.assertEqual(sids, ["scope_1"])
        sids, _, why = grounding.exclusion({"scope_ids": ["scope_1"], "ad_ids": []}, "Denver did well.", scopes)
        self.assertEqual(sids, [])
        self.assertIn("no exclusion wording", why)


# Test-design and summary validators: see tests/test_quality_phase.py (Designs, Statements).


class Corroboration(unittest.TestCase):
    def test_hyphenated_words_split(self):
        self.assertIn("verification", content_words("Show the output-verification screen"))


if __name__ == "__main__":
    unittest.main()
