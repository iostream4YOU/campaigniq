"""Regression tests for the verification quality phase. No model is called: run_task is stubbed."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from agent import audio_checks, grounding, tasks, vision_checks as vc


def req(sentence, kind="visual", negated=False, rid="r#1", params=None):
    return SimpleNamespace(sentence=sentence, kind=kind, negated=negated, req_id=rid, params=params or {}, source_id="lim")


RAMP_RECORD = {1: {"scene": "An advertisement with a card showing weekly AI spend and a bar for one model.",
                   "objects": ["card with spend total", "horizontal bar for Claude Opus"], "people": [],
                   "text_visible": ["See spend by team, project or key where available.", "$884K spent this week"],
                   "ocr": ["See spend by team, project or key where available."], "described": True}}


class ElementTyping(unittest.TestCase):
    def test_what_each_element_needs(self):
        s = "During the first second, show the gift promise and the Cadbury Secret Santa search line."
        self.assertEqual(vc.needs("the gift promise", s), "printed")
        self.assertEqual(vc.needs("Cadbury Secret Santa search line", s), "printed")
        s2 = "Artwork must show a team, project or key-level ownership breakdown."
        self.assertEqual(vc.needs("team, project or key-level ownership breakdown", s2), "depicted")
        self.assertEqual(vc.needs("children playing with the product", "Show children playing with the product."), "depicted")

    def test_context_words_are_not_required(self):
        toks, ctx = vc.required_tokens("The flavor-first retailer placement requires a legible Salted Caramel Creme wrapper "
                                       "in the opening second.", set(), False)
        self.assertNotIn("retailer", toks)
        self.assertNotIn("opening", toks)
        self.assertIn("wrapper", toks)
        toks, _ = vc.required_tokens("For the next Nashik placement, the only cleared render of the common storefront photo "
                                     "is the top 76% of its height, with the supplied Nashik caption and CTA unchanged.",
                                     {"nashik"}, True)
        self.assertEqual(set(toks), {"storefront"})  # "common" names the shared asset, settled by its hash

    def test_polarity(self):
        self.assertEqual(vc.polarity(req("Artwork showing another store address is excluded.", negated=True)), "negative")
        self.assertEqual(vc.polarity(req("Use the cut only if the price is legible.")), "conditional")
        self.assertEqual(vc.polarity(req("Show the product.")), "positive")


class PrintedClaim(unittest.TestCase):
    """Printed words that claim a feature are not visual evidence of the feature (the case_75 failure)."""
    s = "Artwork must show a team, project or key-level ownership breakdown."

    def _run(self, elements):
        r = req(self.s)
        toks, _ = vc.required_tokens(self.s, set(), False)
        with mock.patch.object(tasks, "run_task", return_value={"elements": elements}):
            return vc.establish(None, [], "c", "2026-01-01", r, RAMP_RECORD, toks)

    def test_printed_claim_is_rejected(self):
        out = self._run([{"element": "team, project or key-level ownership breakdown", "status": "printed", "tile": 1,
                          "field": "text_visible", "quote": "See spend by team, project or key where available."}])
        self.assertFalse(out["ok"])
        self.assertIn("printed claim", out["why"])

    def test_relabelled_printed_text_is_rejected(self):
        out = self._run([{"element": "team, project or key-level ownership breakdown", "status": "depicted", "tile": 1,
                          "field": "objects", "quote": "See spend by team, project or key where available."}])
        self.assertFalse(out["ok"])

    def test_unrelated_depicted_object_is_rejected(self):
        out = self._run([{"element": "team, project or key-level ownership breakdown", "status": "depicted", "tile": 1,
                          "field": "objects", "quote": "horizontal bar for Claude Opus"}])
        self.assertFalse(out["ok"])
        self.assertIn("does not mention", out["why"])

    def test_genuine_depiction_passes(self):
        rec = {1: {"scene": "A bar chart of spend split by team and by project.", "objects": ["ownership breakdown chart by team"],
                   "people": [], "text_visible": [], "ocr": [], "described": True}}
        r = req(self.s)
        toks, _ = vc.required_tokens(self.s, set(), False)
        els = [{"element": "team, project or key-level ownership breakdown", "status": "depicted", "tile": 1, "field": "objects",
                "quote": "ownership breakdown chart by team"}]
        with mock.patch.object(tasks, "run_task", return_value={"elements": els}):
            out = vc.establish(None, [], "c", "d", r, rec, toks)
        self.assertTrue(out["ok"], out["why"])

    def test_text_requirement_needs_print(self):
        s = "During the first second, show the gift promise and the Cadbury Secret Santa search line."
        rec = {1: {"scene": "purple background", "objects": [], "people": [], "described": True,
                   "text_visible": ["Send a free gift secretly to someone special."], "ocr": ["Search Cadbury Secret Santa"]}}
        toks, _ = vc.required_tokens(s, set(), False)
        els = [{"element": "the gift promise", "status": "printed", "tile": 1, "field": "text_visible",
                "quote": "Send a free gift secretly to someone special."},
               {"element": "the Cadbury Secret Santa search line", "status": "printed", "tile": 1, "field": "ocr",
                "quote": "Search Cadbury Secret Santa"}]
        with mock.patch.object(tasks, "run_task", return_value={"elements": els}):
            out = vc.establish(None, [], "c", "d", req(s), rec, toks)
        self.assertTrue(out["ok"], out["why"])


class ModelViolations(unittest.TestCase):
    """A model "violated" verdict blocks only when the requirement-free record of the window corroborates it."""
    tiles = {1: ({"tile": 1, "asset": "v.mp4", "sha256": "x", "t_ms": 2500, "crop": None}, {}),
             2: ({"tile": 2, "asset": "v.mp4", "sha256": "x", "t_ms": 3500, "crop": None}, {})}
    s = "The played portion must fit the slot and show the order-ahead message."

    def _run(self, ok, negated=False, elements=True):
        with mock.patch.object(vc, "_evidence_record", return_value={1: {}, 2: {}}), \
                mock.patch.object(vc, "establish", return_value={"ok": ok, "why": "", "elements": [{}] if elements else []}):
            return vc._corroborate_violation(None, [], "c", "d", req(self.s, negated=negated), self.tiles, [], {}, set(), None)

    def test_violation_contradicted_by_the_record_stays_unresolved(self):
        self.assertEqual(self._run(ok=True)["status"], "unresolved")  # the message is established in the window

    def test_missing_observation_cannot_establish_absence(self):
        self.assertEqual(self._run(ok=False)["status"], "unresolved")

    def test_negative_restriction_blocks_only_when_the_forbidden_thing_is_present(self):
        self.assertEqual(self._run(ok=True, negated=True)["status"], "failed")
        self.assertEqual(self._run(ok=False, negated=True)["status"], "unresolved")

    def test_no_audit_no_block(self):
        self.assertEqual(self._run(ok=False, elements=False)["status"], "unresolved")


class Audio(unittest.TestCase):
    def rec(self, audible, silent):
        return {"kind": "video", "path": "v.mp4", "duration_ms": 10000, "has_audio_stream": True,
                "audio": {"audible": audible, "max_volume_db": 0.0 if audible else -90.0, "silent_intervals_ms": silent},
                "frames": [{"t_ms": 0, "ocr": [{"text": "Send a free gift secretly to someone special"}]}]}

    ad = {"ad_copy": "What if you could send a free gift, in secret, to someone special? Look out for a poster.", "cta": "Learn More"}

    def test_stream_presence_is_not_sound(self):
        f = audio_checks.facts([self.rec(False, [[0, 10007]])], 0, 10000)
        self.assertTrue(f["assets"][0]["stream_present"])
        self.assertTrue(f["silent_in_window"])

    def test_silent_and_on_screen_message_satisfies_sound_off(self):
        self.assertEqual(audio_checks.sound_off([self.rec(False, [[0, 10007]])], self.ad, 0, 10000)["status"], "satisfied")

    def test_audible_sound_leaves_sound_off_unresolved(self):
        out = audio_checks.sound_off([self.rec(True, [])], self.ad, 0, 10000)
        self.assertEqual(out["status"], "unresolved")

    def test_silence_inside_window_only(self):
        r = self.rec(True, [[0, 3000]])
        self.assertTrue(audio_checks.facts([r], 0, 3000)["silent_in_window"])
        self.assertFalse(audio_checks.facts([r], 0, 6000)["silent_in_window"])

    def test_spoken_content_is_never_concluded(self):
        out = audio_checks.audio_content(req("The voice-over must name the offer."), [self.rec(True, [])], 0, None)
        self.assertEqual(out["status"], "unresolved")

    def test_frame_reasoning_about_audio_is_rejected(self):
        self.assertTrue(vc.AUDIO_CLAIM.search("Tile 1 shows the logo without any sound or audio elements"))


class CropAbsence(unittest.TestCase):
    media = [{"kind": "image", "path": "a.jpg", "height": 1000,
              "ocr": [{"text": "YOUR FAVOURITE FLAVOURS, NOW CLOSER TO YOU.", "box": [0.1, 0.70, 0.8, 0.05]},
                      {"text": "PLOT NO.-29, GUTTA NO-170, WALUJ", "box": [0.1, 0.82, 0.8, 0.04]}]}]

    def ans(self, text):
        return {"evidence": [{"tile": 2, "observation": "address in removed part", "text_read": [text]}]}

    def test_forbidden_text_wholly_removed(self):
        chk = vc._crop_absence(req("Artwork showing another store address is excluded.", negated=True),
                               self.ans("PLOT NO.-29, GUTTA NO-170"), {}, self.media, 0.76)
        self.assertTrue(chk["all_in_removed_part"])
        self.assertFalse(chk["found_in_kept_text"])

    def test_forbidden_text_still_kept(self):
        chk = vc._crop_absence(req("No tagline.", negated=True), self.ans("YOUR FAVOURITE FLAVOURS"), {}, self.media, 0.76)
        self.assertFalse(chk["all_in_removed_part"])

    def test_guard_ignores_remarks_about_other_things(self):
        toks = ["common", "storefront"]
        self.assertIsNone(vc.contradiction("The kept portion shows the storefront and does not contain the address", toks))
        self.assertIsNotNone(vc.contradiction("The storefront is not visible in any tile", toks))


class Truncation(unittest.TestCase):
    def test_truncated_batch_is_split_and_never_used(self):
        calls = []

        def fake(gw, task, prompt, log, cid, **kw):
            calls.append(kw["item_id"])
            if kw.get("retry_truncated") and kw.get("max_output_tokens", 0) < 2000:
                kw = {**kw, "max_output_tokens": 2 * kw["max_output_tokens"], "retry_truncated": False}
                log.append({"task": task, "item_id": kw["item_id"], "status": "model_failed",
                            "error": "m: invalid JSON (output cut at num_predict) after 1 attempt(s)"})
                return fake(gw, task, prompt, log, cid, **kw)
            log.append({"task": task, "item_id": kw["item_id"], "status": "model_failed",
                        "error": "m: invalid JSON (output cut at num_predict) after 1 attempt(s)"})
            return None
        media = [{"kind": "image", "path": "a.jpg", "sha256": "x", "ocr": []}]
        items = [{"path": "p.png", "label": "l", "tiles": [{"tile": 1, "asset": "a.jpg", "sha256": "x", "t_ms": None,
                                                              "crop": None}]}]
        with mock.patch.object(tasks, "run_task", side_effect=fake), \
                mock.patch.object(vc.assetmod, "evidence_images", return_value=items):
            out = vc._verify_group(None, [], "c", "d", [req("Show A.", rid="a"), req("Show B.", rid="b")], {}, media,
                                   0, None, None, {}, set())
        # the batch, then each restriction alone, each retried once with a doubled cap; nothing partial is used
        self.assertEqual(len(calls), 5)
        self.assertTrue(all(v["status"] == "unresolved" and "truncated" in v["method"] for v in out.values()))

    def test_single_truncation_is_retried_with_a_doubled_cap(self):
        caps = []

        class GW:
            def complete(self, role, req):
                caps.append(req.max_output_tokens)
                if len(caps) == 1:
                    e = tasks.InferenceUnavailable("m: invalid JSON (output cut at num_predict) after 1 attempt(s)")
                    e.attempts = [{}]
                    raise e
                return SimpleNamespace(data={"items": []}, text="", model="m", from_cache=False, input_tokens=1,
                                       output_tokens=1, meta={"attempts": []})
        log = []
        out = tasks.run_task(GW(), "interpret_sentences", "{}", log, "c", max_output_tokens=170, item_id="question")
        self.assertEqual(caps, [170, 340])
        self.assertEqual(out, {"items": []})
        self.assertEqual([e["status"] for e in log], ["model_failed", "ok"])


class Interpretation(unittest.TestCase):
    def test_empty_or_missing_answer_stays_unresolved(self):
        self.assertEqual(grounding.disposition(None, "Find the delivery those requests came from.")[0], "unresolved")

    def test_constraint_wording_is_never_downgraded(self):
        it = {"kind": "context", "effect": "none"}
        self.assertEqual(grounding.disposition(it, "Use the reviewed counts and leave room where a booking cap binds.")[0],
                         "unresolved")

    def test_booking_constraint_is_resolved_only_when_applied(self):
        it = {"kind": "booking_constraint", "effect": "exclude", "applies_today": True}
        s = "Use the reviewed rejection counts and leave room where a booking cap binds."
        self.assertEqual(grounding.disposition(it, s, 0), ("unresolved", "allocation"))
        self.assertEqual(grounding.disposition(it, "Do not book scope_7 today.", 2)[0], "resolved_by_model")
        self.assertEqual(grounding.disposition({**it, "applies_today": False}, "Do not book scope_7 today.", 2)[0],
                         "unresolved")
        self.assertEqual(grounding.disposition({**it, "effect": "none"}, s, 0)[0], "unresolved")

    def test_output_request_stays_open(self):
        it = {"kind": "asks_for_output", "effect": "none"}
        self.assertEqual(grounding.disposition(it, "Translate the dealers' counts into attendance rates."),
                         ("unresolved", "explanation"))


class Designs(unittest.TestCase):
    obs = ["“Which tiramisu tea are you picking up?” keep this line"]

    def test_valid(self):
        ok, why = grounding.test_design({"varied_element": "headline or copy line", "change": "open with the flavour choice line",
                                         "basis_quote": "Which tiramisu tea are you picking up?",
                                         "answers_request": "which opening line drives pickups"}, self.obs, set())
        self.assertIsNotNone(ok, why)

    def test_figures_causation_and_unfounded_basis_are_rejected(self):
        base = {"varied_element": "headline or copy line", "change": "open with the flavour choice line",
                "basis_quote": "Which tiramisu tea are you picking up?", "answers_request": "which line works"}
        for ch in ({"change": "cut the price to 3 dollars"}, {"answers_request": "proves the line caused the lift"},
                   {"basis_quote": "an observation nobody made"}):
            self.assertIsNone(grounding.test_design({**base, **ch}, self.obs, set())[0], ch)


class DesignFigures(unittest.TestCase):
    obs = ["00:03-00:04 Test a cut that opens with the 00:03-00:04 moment, the segment with the highest CTA rate."]
    base = {"varied_element": "opening segment", "basis_quote": "Test a cut that opens with the 00:03-00:04 moment",
            "answers_request": "whether the opening moment lifts clicks"}

    def test_figures_copied_from_the_basis_are_allowed(self):
        ok, why = grounding.test_design({**self.base, "change": "open the cut on the 00:03-00:04 moment"}, self.obs, {"ad_12"},
                                        figure_sources=self.obs)
        self.assertIsNotNone(ok, why)

    def test_figures_from_model_written_text_are_rejected(self):
        # the basis is a verbatim observation, but only of model-written text (no deterministic source holds it)
        self.assertIsNone(grounding.test_design({**self.base, "change": "open the cut on the 00:03-00:04 moment"},
                                                self.obs, set(), figure_sources=["Which tiramisu tea?"])[0])
        self.assertIsNone(grounding.test_design({**self.base, "change": "cut to the segment starting at [1]=0.0s"},
                                                self.obs, set(), figure_sources=self.obs)[0])

    def test_new_figures_and_ids_are_rejected(self):
        self.assertIsNone(grounding.test_design({**self.base, "change": "open the cut on the 00:07 moment"}, self.obs, set())[0])
        self.assertIsNone(grounding.test_design({**self.base, "change": "make arm B (ad_12) open on the moment"},
                                                self.obs, {"ad_12"})[0])


class Statements(unittest.TestCase):
    def test_unsupported_allocation_statement(self):
        bad, why = grounding.summary({"summary": "Fund the Denver placement today because it fits the goal and the limit."},
                                     {"Austin"}, {"Austin", "Denver"}, True)
        self.assertIsNone(bad)
        ok, why = grounding.summary({"summary": "Fund the Austin placement and hold Denver until its creative is verified."},
                                    {"Austin"}, {"Austin", "Denver"}, True)
        self.assertIsNotNone(ok, why)

    def test_withholding_a_funded_market_or_calling_it_over_the_limit(self):
        for t in ("Fund Austin today, but do not fund Denver while its creative is unchecked.",
                  "Denver exceeds the limit, so the plan keeps spend in Austin."):
            self.assertIsNone(grounding.summary({"summary": t}, {"Austin", "Denver"}, {"Austin", "Denver"}, True)[0], t)

    def test_conditional_and_nothing_funded_wording(self):
        ok, why = grounding.summary({"summary": "Austin is funded today; Denver could be funded once its creative is verified."},
                                    {"Austin"}, {"Austin", "Denver"}, True)
        self.assertIsNotNone(ok, why)
        ok, why = grounding.summary({"summary": "No placement is funded until the creative restriction is verified on the media."},
                                    set(), {"Austin"}, False)
        self.assertIsNotNone(ok, why)

    def test_no_figures_in_model_words(self):
        self.assertIsNone(grounding.summary({"summary": "Fund Austin with sixty dollars, about 5 orders more than before."},
                                            {"Austin"}, {"Austin"}, True)[0])


if __name__ == "__main__":
    unittest.main()
