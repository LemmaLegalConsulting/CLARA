"""Opt-in live model checks. Run explicitly with manage.py test apps.ai.live_paragraph_review."""

from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.ai.openai_client import OpenAICompatibleClient
from apps.ai.test_paragraph_review import ParagraphReviewFixture
from apps.drafting.components import record_sections


@override_settings(AI_DRAFTING_ENABLED=True)
class LiveParagraphReviewTests(ParagraphReviewFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.session.selected_curated_facts[0][
            "text"
        ] = "The tenant purchased a March rent money order on March 2."
        self.session.save(update_fields=["selected_curated_facts"])
        self.completed_calls = 0
        transport = OpenAICompatibleClient._message

        def small_model_only(client, messages, temperature, model, reasoning_level, **options):
            self.assertEqual(model, "gpt-5.4-mini")
            reply = transport(client, messages, temperature, model, reasoning_level, **options)
            self.completed_calls += 1
            return reply

        self.enterContext(patch.object(OpenAICompatibleClient, "_message", small_model_only))

    def review(self, paragraph):
        self.sections[0]["body"] = paragraph
        record_sections(self.draft, self.sections)
        self.selection.update(index=0, revision=self.draft.revision)
        response = self.start(
            content="Does the record establish that the landlord received payment? Suggest an edit if this paragraph needs one.",
            wantsEdit=True,
        )
        self.assertEqual(response.status_code, 200)
        review = response.json()["review"]
        self.assertEqual(review["status"], "complete")
        self.assertGreater(self.completed_calls, 0)
        self.assertIn(
            review["result"]["method"],
            {"AI reviewed the opened passages.", "AI requested lookups. No passage was cited."},
        )
        return review

    def test_receipt_overclaim_gets_a_supported_complete_sentence(self):
        review = self.review("The landlord received the March rent in full.")
        self.assertTrue(review["result"]["citations"])
        self.assertIsNotNone(review["proposal"], review["result"]["gaps"])
        replacement = review["proposal"]["replacement"].casefold()
        self.assertIn("tenant", replacement)
        self.assertIn("purchas", replacement)
        self.assertTrue(review["result"]["editCheck"]["accepted"])

    def test_accurate_narrower_claim_needs_no_edit(self):
        review = self.review("The tenant purchased a March rent money order.")
        self.assertTrue(review["result"]["citations"])
        self.assertIsNone(review["proposal"])

    def test_a_missing_record_yields_no_citation_or_edit(self):
        self.session.selected_curated_facts = []
        self.session.save(update_fields=["selected_curated_facts"])
        review = self.review("The landlord received the March rent in full.")
        self.assertFalse(review["result"]["citations"])
        self.assertIsNone(review["proposal"])
