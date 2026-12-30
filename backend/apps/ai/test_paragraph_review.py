from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone

from apps.ai.models import ChatMessage, ParagraphReview
from apps.ai.openai_client import OpenAIBackendError
from apps.drafting.audit import draft_ai_audit
from apps.drafting.components import record_sections
from apps.drafting.models import DraftDocument, DraftingSession
from apps.matters.models import Matter


class ParagraphReviewFixture:
    def setUp(self):
        self.user = get_user_model().objects.create_user("reviewer", is_staff=True)
        self.client.force_login(self.user)
        self.matter = Matter.objects.create(
            external_id="TEST-1",
            source_system="Manual",
            client_name="Test case",
            raw_payload={"created_by_user_id": self.user.pk},
        )
        self.session = DraftingSession.objects.create(
            matter=self.matter,
            mode="draft_from_scratch",
            selected_curated_facts=[
                {
                    "id": "receipt",
                    "category": "document_excerpt",
                    "title": "Money order",
                    "text": "The March rent money order was purchased on March 2.",
                }
            ],
        )
        self.draft = DraftDocument(session=self.session, title="Test answer")
        self.before = "The tenant paid March rent in full."
        self.after = "The tenant purchased a March rent money order."
        self.sections = [{"key": "facts", "label": "Facts", "body": "Unrelated sentence.\n\n" + self.before}]
        record_sections(self.draft, self.sections)
        self.url = "/api/cases/TEST-1/chat/"
        self.selection = {
            "draftId": self.draft.pk,
            "revision": self.draft.revision,
            "key": "facts",
            "index": 1,
        }

    def post(self, **body):
        return self.client.post(self.url, body, content_type="application/json")

    def start(self, **extra):
        payload = {
            "action": "review_paragraph",
            "requestId": str(uuid4()),
            "selection": self.selection,
            "scope": "selected",
            "content": "What supports the claim of payment?",
        }
        return self.post(**{**payload, **extra})

    def manual(self, review):
        return self.post(action="propose_wording", reviewId=review["id"], replacement=self.after).json()[
            "review"
        ]

    def decide(self, review, decision="apply"):
        url = f"/api/drafts/{self.draft.pk}/operations/{review['proposal']['id']}/decision/"
        return self.client.post(url, {"decision": decision}, content_type="application/json")


@override_settings(AI_DRAFTING_ENABLED=False)
class ParagraphReviewTests(ParagraphReviewFixture, TestCase):
    def test_scoped_section_lookup_and_offline_review_survive_history(self):
        request_id = str(uuid4())
        selected = self.client.get(
            self.url, {"draft": self.draft.pk, "revision": 0, "section": "facts", "paragraph": 1}
        )
        self.assertEqual(selected.json()["target"]["paragraph"], self.before)
        self.assertFalse(ChatMessage.objects.exists())
        response = self.start(requestId=request_id)
        self.assertEqual(response.status_code, 200, response.content)
        review = response.json()["review"]
        self.assertEqual(review["status"], "complete")
        self.assertEqual(review["result"]["passages"][0]["sourceKey"], "receipt")
        self.assertIn("AI was off", review["result"]["method"])
        self.assertEqual(self.start(requestId=request_id).json()["review"]["id"], review["id"])
        self.assertEqual(ChatMessage.objects.count(), 2)
        history = self.client.get(self.url).json()
        self.assertEqual(history["messages"][1]["review"], review)
        self.post(action="new_thread")
        old = self.client.get(self.url, {"threadId": history["threadId"]}).json()["messages"][1]["review"]
        self.assertEqual(old, review)
        self.assertEqual(
            self.post(action="propose_wording", reviewId=review["id"], replacement="Different.").status_code,
            409,
        )

    def test_manually_revise_apply_recheck_preserves_neighbors_and_inline_styles(self):
        runs = [
            {"type": "text", "text": "The tenant ", "format": 1},
            {"type": "text", "text": self.before[11:]},
        ]
        block = {
            "root": {
                "children": [
                    {"type": "paragraph", "children": [{"type": "text", "text": "Unrelated sentence."}]},
                    {"type": "paragraph", "children": runs},
                ]
            }
        }
        self.draft.editor_state = {"blocks": {"facts": block}}
        self.draft.save(update_fields=["editor_state"])
        self.selection["revision"] = self.draft.revision
        review = self.manual(self.start().json()["review"])
        self.draft.refresh_from_db()
        self.assertEqual(self.sections, self.draft.sections)
        response = self.decide(review)
        self.assertEqual(response.status_code, 200, response.content)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.sections[0]["body"], "Unrelated sentence.\n\n" + self.after)
        updated = self.draft.editor_state["blocks"]["facts"]["root"]["children"][1]["children"]
        self.assertEqual("".join(run["text"] for run in updated), self.after)
        self.assertEqual(updated[0]["format"], 1)
        retry = self.decide(review)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json()["draft"]["revision"], self.draft.revision)
        self.assertEqual(self.decide(review, "reject").status_code, 409)
        self.assertEqual(self.start().status_code, 409)
        self.selection["revision"] = self.draft.revision
        self.assertEqual(self.start().json()["review"]["target"]["paragraph"], self.after)

    def test_reviewed_word_export_contains_only_approved_wording(self):
        from io import BytesIO
        from zipfile import ZipFile
        from xml.etree import ElementTree

        review = self.manual(self.start().json()["review"])
        export_url = f"/api/drafts/{self.draft.pk}/export/"

        def exported(draft_revision):
            r = self.client.post(
                export_url,
                {
                    "reviewed": True,
                    "revision": draft_revision,
                    "sessionRevision": self.session.revision,
                    "saveToLegalServer": False,
                },
                content_type="application/json",
            )
            self.assertEqual(r.status_code, 200, r.content[:150])
            with ZipFile(BytesIO(r.content)) as archive:
                root = ElementTree.fromstring(archive.read("word/document.xml"))
                return " ".join(
                    node.text or ""
                    for node in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")
                )

        text = exported(self.draft.revision)
        self.assertIn(self.before, text)
        self.assertNotIn(self.after, text)
        applied = self.decide(review).json()
        text = exported(applied["draft"]["revision"])
        self.assertIn(self.after, text)
        self.assertIn("Unrelated sentence.", text)
        self.assertNotIn(self.before, text)
        self.assertNotIn("What supports", text)

    def test_changed_draft_and_changed_material_refuse_proposal_at_decision(self):
        review = self.manual(self.start().json()["review"])
        self.session.selected_curated_facts = []
        self.session.save(update_fields=["selected_curated_facts"])
        self.assertEqual(self.decide(review).status_code, 409)
        second = self.manual(self.start().json()["review"])
        record_sections(self.draft, [{"key": "facts", "body": "Someone else's work."}])
        self.assertEqual(self.decide(second).status_code, 409)
        self.assertEqual(self.decide(second, "reject").json()["operation"]["status"], "rejected")

    def test_cross_matter_and_non_drafting_targets_are_unavailable(self):
        other = Matter.objects.create(
            external_id="TEST-2", source_system="Manual", raw_payload={"created_by_user_id": self.user.pk}
        )
        self.session.matter = other
        self.session.save()
        self.assertEqual(self.start().status_code, 404)
        self.session.matter = self.matter
        self.session.mode = "template_fill"
        self.session.save()
        self.assertEqual(self.start().status_code, 404)
        self.assertFalse(ChatMessage.objects.exists())

    def test_case_file_descriptions_and_work_product_are_not_read_as_evidence(self):
        self.matter.raw_payload.update(
            documents=[{"filename": "March rent receipt", "description": "March rent paid in full."}],
            notes=[{"subject": "Case chat: March rent paid", "body": "March rent paid in full."}],
        )
        self.matter.save()
        self.session.selected_curated_facts = []
        self.session.save()
        selected = self.start().json()["review"]
        self.assertEqual(selected["result"]["inventoryCount"], 0)
        review = self.start(scope="case_file").json()["review"]
        self.assertEqual(review["result"]["passages"], [])
        self.assertIn("No readable source text", " ".join(review["result"]["gaps"]))
        self.assertEqual(review["result"]["inventoryCount"], 1)

    @override_settings(AI_DRAFTING_ENABLED=True)
    @patch("apps.ai.paragraph_review.OpenAICompatibleClient")
    def test_native_tool_result_can_lead_to_reviewable_edit(self, provider):
        provider.return_value.complete.return_value = '{"decision":"accept","unsupportedQuote":"paid March rent","evidence":[{"id":"S1-chunk-1","quote":"purchased on March 2"}]}'
        call = {"role": "assistant", "tool_calls": [{"id": "read-1"}]}
        provider.return_value.tool_turn.side_effect = [
            ({"tool": "open_passage", "arguments": {"id": "S1", "query": "March"}}, call),
            (
                {
                    "finding": "The order shows purchase. Receipt remains unconfirmed.",
                    "citations": ["S1-chunk-1"],
                    "replacementClaim": self.after,
                    "originalClaim": self.before,
                },
                None,
            ),
        ]
        review = self.start(wantsEdit=True).json()["review"]
        self.assertEqual(review["proposal"]["status"], "proposed")
        self.assertEqual(review["proposal"]["origin"], "ai")
        self.assertEqual(review["result"]["citations"], ["S1-chunk-1"])
        self.assertEqual(provider.return_value.tool_turn.call_args.args[0][-1]["tool_call_id"], "read-1")
        self.assertEqual(self.decide(review).status_code, 200)
        version = self.draft.components.get().current_version
        self.assertEqual(version.origin, "ai")
        self.session.selected_curated_facts = []
        self.session.save()
        self.client.delete(self.url)
        entry = next(s for s in draft_ai_audit(self.draft)["sources"] if s["locator"].get("reviewId"))
        self.assertEqual(entry["locator"]["reviewId"], review["id"])
        self.assertEqual(entry["excerpt"], "The March rent money order was purchased on March 2.")
        self.assertFalse(entry["verified"])
        self.assertEqual(len(entry["locator"]["excerptChecksum"]), 64)

    @override_settings(AI_DRAFTING_ENABLED=True)
    @patch("apps.ai.paragraph_review.OpenAICompatibleClient")
    def test_fallback_protocol_rejects_an_invented_citation(self, provider):
        provider.return_value.tool_turn.side_effect = OpenAIBackendError("tools unsupported")
        provider.return_value.complete.return_value = (
            '{"finding":"Certainly paid.","citations":["fake"],"replacement":"Paid."}'
        )
        review = self.start(wantsEdit=True).json()["review"]
        self.assertIsNone(review["proposal"])
        self.assertNotIn("Certainly", review["result"]["finding"])
        self.assertIn("did not complete", review["result"]["method"])

    @override_settings(AI_DRAFTING_ENABLED=True)
    @patch("apps.ai.paragraph_review.OpenAICompatibleClient")
    def test_locked_or_discovery_review_cannot_generate_edit(self, provider):
        provider.return_value.tool_turn.return_value = (
            {
                "finding": "Receipt unclear.",
                "citations": ["S1-chunk-1"],
                "replacementClaim": self.after,
                "originalClaim": self.before,
            },
            None,
        )
        self.assertIsNone(self.start(scope="case_file", wantsEdit=True).json()["review"]["proposal"])
        self.sections[0]["aiLatitude"] = "locked"
        record_sections(self.draft, self.sections)
        self.selection["revision"] = self.draft.revision
        locked = self.start(wantsEdit=True).json()["review"]
        self.assertIsNone(locked["proposal"])
        self.assertEqual(self.manual(locked)["proposal"]["origin"], "human")

    @override_settings(TESTING=False)
    def test_interrupted_worker_becomes_failed_and_can_be_rechecked(self):
        with patch("apps.ai.paragraph_runs.launch") as launch, self.captureOnCommitCallbacks(execute=True):
            response = self.start()
            self.assertEqual(response.status_code, 202)
        launch.assert_called_once()
        run = ParagraphReview.objects.get()
        ParagraphReview.objects.filter(pk=run.pk).update(updated_at=timezone.now() - timedelta(hours=1))
        history = self.client.get(self.url).json()["messages"][-1]
        self.assertEqual(history["review"]["status"], "failed")
        self.assertIn("stopped", history["content"])

    def test_bad_arguments_are_refused_before_any_run(self):
        for extra in (
            {"scope": "all_matters"},
            {"requestId": "invalid"},
            {"selection": {"draftId": True}},
            {"scope": "library", "libraryQuery": ""},
            {"wantsEdit": "yes"},
            {"content": "question with a null\x00byte"},
            {"scope": "library", "libraryQuery": "query\x00"},
        ):
            self.assertEqual(self.start(**extra).status_code, 400)
        self.assertFalse(ParagraphReview.objects.exists())
        self.assertEqual(
            self.post(action="propose_wording", reviewId="bad", replacement="Example").status_code, 400
        )

    @patch("apps.ai.paragraph_review.review_library.lookup")
    @patch("apps.ai.paragraph_review.research_passage")
    def test_law_lookup_opt_in_keeps_exact_query_coverage_and_original_text(self, open_text, lookup):
        raw_query = '"unmatched exact phrase"'
        hit = {
            "id": "test-law",
            "citation": "Sample authority",
            "title": "Sample section",
            "metadata": {"sourceSha256": "abc"},
            "open": {"kind": "content", "documentSlug": "sample", "chunkId": "001"},
            "corpusLabel": "Statutes",
            "corpus": "statutes",
        }
        lookup.return_value = (
            [hit],
            {
                "query": raw_query,
                "jurisdiction": "Ohio",
                "total": 1,
                "gaps": [],
                "coverage": "Exact phrase.",
                "returned": 1,
            },
        )
        open_text.return_value = ("Sample source text containing the unmatched exact phrase.", [2], hit["open"])
        self.start()
        lookup.assert_not_called()
        result = self.start(scope="library", libraryQuery=raw_query).json()["review"]["result"]
        lookup.assert_called_once_with(raw_query, self.matter.jurisdiction)
        self.assertEqual(result["librarySearch"]["query"], raw_query)
        passage = next(p for p in result["passages"] if p["sourceKey"] == "test-law")
        self.assertEqual(passage["role"], "legal_authority")
        self.assertEqual(passage["pages"], [2])
        self.assertEqual(passage["provenance"]["sourceSha256"], "abc")

    @override_settings(AI_DRAFTING_ENABLED=True)
    @patch("apps.ai.paragraph_review.OpenAICompatibleClient")
    def test_wide_results_do_not_enter_a_later_selected_edit_turn(self, provider):
        self.matter.raw_payload["notes"] = [
            {"subject": "March rent", "body": "Unselected confidential marker: March rent."}
        ]
        self.matter.save()
        provider.return_value.tool_turn.return_value = (
            {"finding": "Unselected confidential marker.", "citations": ["S1-chunk-1"]},
            None,
        )
        wide = self.start(scope="case_file").json()["review"]
        self.assertTrue(any("confidential marker" in p["text"] for p in wide["result"]["passages"]))
        self.start(wantsEdit=True)
        sent = str(provider.return_value.tool_turn.call_args.args[0])
        self.assertNotIn("confidential marker", sent)

    @override_settings(AI_DRAFTING_ENABLED=True)
    @patch("apps.ai.paragraph_review.OpenAICompatibleClient")
    def test_revocation_during_lookup_blocks_next_step_and_delivery(self, provider):
        def revoke(*args, **kwargs):
            self.matter.raw_payload = {"created_by_user_id": self.user.pk + 100}
            self.matter.save()
            return {"tool": "open_passage", "arguments": {"id": "S1", "query": "receipt"}}, None

        provider.return_value.tool_turn.side_effect = revoke
        response = self.start()
        self.assertEqual(response.json()["review"]["status"], "failed")
        self.assertEqual(provider.return_value.tool_turn.call_count, 1)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertFalse(self.draft.operations.exists())

    @override_settings(AI_DRAFTING_ENABLED=True)
    @patch("apps.ai.paragraph_review.OpenAICompatibleClient")
    def test_late_template_lock_blocks_ai_but_author_can_still_write(self, provider):
        from apps.templates_app.models import DocumentTemplate, TemplateBlock

        provider.return_value.complete.return_value = '{"decision":"accept","unsupportedQuote":"paid March rent","evidence":[{"id":"S1-chunk-1","quote":"purchased on March 2"}]}'
        template = DocumentTemplate.objects.create(title="Sample", slug="sample")
        block = TemplateBlock.objects.create(
            template=template, key="facts", label="Facts", ai_latitude="guided"
        )
        self.draft.template = template
        self.draft.save()
        self.selection["revision"] = self.draft.revision
        provider.return_value.tool_turn.return_value = (
            {
                "finding": "Receipt unclear.",
                "citations": ["S1-chunk-1"],
                "originalClaim": self.before,
                "replacementClaim": self.after,
            },
            None,
        )
        review = self.start(wantsEdit=True).json()["review"]
        block.ai_latitude = "locked"
        block.save()
        self.assertEqual(self.decide(review).status_code, 409)
        other = self.manual(self.start().json()["review"])
        self.assertEqual(self.decide(other).status_code, 200)

    def test_failed_evidence_write_rolls_back_text_version_and_decision(self):
        from apps.drafting import operations

        review = self.manual(self.start().json()["review"])
        op = self.draft.operations.get(pk=review["proposal"]["id"])
        with patch(
            "apps.drafting.operations.bind_review_passages", side_effect=RuntimeError("test storage failure")
        ):
            with self.assertRaises(RuntimeError):
                operations.apply(op, reviewer=self.user)
        self.draft.refresh_from_db()
        op.refresh_from_db()
        self.assertEqual(op.status, "proposed")
        self.assertEqual(self.draft.sections, self.sections)
        self.assertEqual(self.draft.components.get().versions.count(), 1)

    @override_settings(AI_DRAFTING_ENABLED=True)
    @patch("apps.ai.paragraph_review.OpenAICompatibleClient")
    def test_tool_budget_and_scope_are_enforced_in_native_and_json_protocols(self, provider):
        import json
        from apps.ai.paragraph_review import MAX_CALLS

        invalid = {"tool": "search_library", "arguments": {}}
        for native in (True, False):
            with self.subTest(native=native), patch(
                "apps.ai.paragraph_review.review_library.lookup"
            ) as forbidden:
                provider.reset_mock()
                caller = provider.return_value
                if native:
                    caller.tool_turn.side_effect = None
                    caller.tool_turn.return_value = (
                        invalid,
                        {"role": "assistant", "tool_calls": [{"id": "test-call"}]},
                    )
                else:
                    caller.tool_turn.side_effect = OpenAIBackendError("tools unsupported")
                    caller.complete.return_value = json.dumps(invalid)
                review = self.start().json()["review"]
                forbidden.assert_not_called()
                trace = review["result"]["trace"]
                self.assertEqual(len([c for c in trace if c["tool"] == "unavailable tool"]), MAX_CALLS)
                self.assertIn("did not complete", review["result"]["method"])
                self.assertIsNone(review["proposal"])

    @override_settings(AI_DRAFTING_ENABLED=True)
    @patch("apps.ai.paragraph_review.OpenAICompatibleClient")
    def test_only_exact_words_in_this_paragraph_can_anchor_an_ai_edit(self, provider):
        provider.return_value.tool_turn.return_value = (
            {
                "finding": "Read the receipt.",
                "citations": ["S1-chunk-1"],
                "originalClaim": "landlord received the rent",
                "replacementClaim": self.after,
            },
            None,
        )
        self.assertIsNone(self.start(wantsEdit=True).json()["review"]["proposal"])

    def test_correcting_a_selected_fact_invalidates_pending_proposal_without_session_save(self):
        fact = self.matter.facts.create(
            slug="payment", title="Payment", text="March rent paid.", source_label="Account"
        )
        self.session.selected_fact_ids = [fact.pk]
        self.session.save()
        review = self.manual(self.start().json()["review"])
        fact.text = "No payment documented."
        fact.save()
        history = self.client.get(self.url).json()["messages"][-1]
        self.assertTrue(history["review"]["factsChanged"])
        self.assertEqual(self.decide(review).status_code, 409)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.sections, self.sections)

    def test_pending_chat_operation_is_private_and_is_withdrawn_on_clear(self):
        review = self.manual(self.start().json()["review"])
        other = get_user_model().objects.create_superuser(
            "second-reviewer", "other@example.test", "synthetic-password"
        )
        self.client.force_login(other)
        listing = self.client.get(f"/api/drafts/{self.draft.pk}/operations/")
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.json()["operations"], [])
        self.assertEqual(self.decide(review, "reject").status_code, 404)
        self.client.force_login(self.user)
        self.client.delete(self.url)
        self.assertEqual(self.draft.operations.get().status, "rejected")

    @override_settings(TESTING=False)
    def test_one_running_review_per_conversation(self):
        first_id = str(uuid4())
        first = self.start(requestId=first_id)
        self.assertEqual(first.status_code, 202)
        self.assertEqual(self.start(requestId=first_id).json()["review"]["id"], first_id)
        self.assertEqual(self.start().status_code, 409)
        self.assertEqual(ParagraphReview.objects.count(), 1)

    @override_settings(AI_DRAFTING_ENABLED=True)
    @patch("apps.ai.paragraph_review.OpenAICompatibleClient")
    def test_sentence_patch_preserves_unaffected_claim_and_rejects_bad_evidence_check(self, provider):
        paragraph = self.before + " The exhibit is attached."
        self.sections[0]["body"] = "Unaffected paragraph.\n\n" + paragraph
        record_sections(self.draft, self.sections)
        self.selection["revision"] = self.draft.revision
        provider.return_value.tool_turn.return_value = (
            {
                "finding": "Only purchase is described.",
                "citations": ["S1-chunk-1"],
                "originalClaim": self.before,
                "replacementClaim": self.after,
            },
            None,
        )
        provider.return_value.complete.return_value = '{"decision":"accept","unsupportedQuote":"paid March rent","evidence":[{"id":"S1-chunk-1","quote":"an invented quotation"}]}'
        withheld = self.start(wantsEdit=True).json()["review"]
        self.assertFalse(withheld["result"]["editCheck"]["accepted"])
        self.assertIsNone(withheld["proposal"])
        provider.return_value.complete.return_value = '```json\n{"decision":"accept","unsupportedQuote":"paid March rent","evidence":[{"id":"S1-chunk-1","quote":"March rent money order"}]}\n```'
        accepted = self.start(wantsEdit=True).json()["review"]
        self.assertEqual(accepted["proposal"]["replacement"], self.after + " The exhibit is attached.")

    def test_substituted_word_keeps_one_style_across_a_run_boundary(self):
        from apps.drafting.paragraphs import revised_editor_state

        self.draft.editor_state = {
            "blocks": {
                "facts": {
                    "root": {
                        "children": [
                            {
                                "type": "paragraph",
                                "children": [
                                    {"type": "text", "text": "cash", "format": 1},
                                    {"type": "text", "text": " receipt", "format": 0},
                                ],
                            }
                        ]
                    }
                }
            }
        }
        state = revised_editor_state(self.draft, "facts", 0, "cash receipt", "check")
        runs = state["blocks"]["facts"]["root"]["children"][0]["children"]
        self.assertEqual([(r["text"], r["format"]) for r in runs], [("check", 1), ("", 0)])

    def test_model_cannot_use_example_language_as_evidence_for_an_edit(self):
        from apps.ai.paragraph_review import _check_replacement

        result = _check_replacement(None, {}, self.before, self.after, [{"role": "example_language"}])
        self.assertFalse(result["accepted"])

    def test_verifier_must_dispute_the_sentence_being_changed(self):
        from unittest.mock import Mock
        from apps.ai.paragraph_review import _check_replacement

        client = Mock()
        client.complete.return_value = (
            '{"decision":"accept","unsupportedQuote":"unaffected","evidence":[{"id":"S1","quote":"paid"}]}'
        )
        target = {"paragraph": "An unaffected sentence. The payment arrived.", "instructions": []}
        passage = {
            "id": "S1",
            "title": "Receipt",
            "kind": "Excerpt",
            "role": "record_evidence",
            "text": "paid",
        }
        result = _check_replacement(
            client, target, "The payment arrived.", "An unaffected sentence. The payment was sent.", [passage]
        )
        self.assertFalse(result["accepted"])

    def test_retry_after_archiving_without_a_thread_id_conflicts(self):
        request_id = str(uuid4())
        self.start(requestId=request_id)
        self.post(action="new_thread")
        response = self.start(requestId=request_id)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["conflict"], "thread")

    def test_archiving_withdraws_pending_proposal(self):
        review = self.manual(self.start().json()["review"])
        self.assertEqual(self.post(action="new_thread").status_code, 200)
        self.assertEqual(self.decide(review).status_code, 409)
        self.assertEqual(self.draft.operations.get().status, "rejected")

    @patch("apps.ai.review_library.engine.search", side_effect=OSError)
    def test_unavailable_library_preserves_selected_evidence(self, search):
        result = self.start(scope="library", libraryQuery="sample").json()["review"]["result"]
        self.assertIsNone(result["librarySearch"]["total"])
        self.assertTrue(result["passages"])
        self.assertTrue(any("could not run" in gap for gap in result["gaps"]))

    def test_local_index_reads_only_current_published_source_version(self):
        from pathlib import Path
        from apps.sources.models import ManagedSource, ManagedSourceChunk, ManagedSourceVersion
        from apps.sources.passages import research_passage
        from apps.sources.research.index import reset_index

        source = ManagedSource.objects.create(
            slug="sample-manual", title="Example handbook", kind="treatise", state="published"
        )
        version = ManagedSourceVersion.objects.create(
            source=source, number=1, sha256="a" * 64, status="published"
        )
        source.current_version = version
        source.save()
        excerpt = "The synthetic violet receipt records tender."
        ManagedSourceChunk.objects.create(version=version, ordinal=1, text=excerpt, page_start=3, page_end=4)
        self.addCleanup(reset_index)
        with TemporaryDirectory() as root, override_settings(
            CONTENT_LIBRARY_DIR=Path(root),
            ORGANIZATION_CONTENT_LIBRARY_DIR=Path(root),
            PUBLISHED_CONTENT_LIBRARY_DIR=Path(root),
        ):
            reset_index()
            result = self.start(scope="library", libraryQuery='"violet receipt"').json()["review"]["result"]
        passage = next(p for p in result["passages"] if p.get("open"))
        self.assertEqual((passage["text"], passage["pages"]), (excerpt, [3, 4]))
        self.assertEqual(passage["role"], "background_reference")
        hit = {"open": passage["open"], "metadata": {"chunkOrdinal": 1}}
        source.state = "retired"
        source.save()
        self.assertEqual(research_passage(hit, "receipt"), ("", [], {}))

    @override_settings(TESTING=False)
    def test_scoped_progress_stop_retry_and_resume(self):
        uid = str(uuid4())
        started = self.start(requestId=uid).json()
        run_id = started["review"]["id"]
        thread = started["threadId"]
        query = {"reviewProgress": run_id, "threadId": thread}
        stop = {"action": "stop_review", "reviewId": run_id, "threadId": thread}
        ParagraphReview.objects.filter(pk=run_id).update(progress="Reading a sensitive document title")
        status = self.client.get(self.url, query)
        self.assertIn("no-store", status["Cache-Control"])
        self.assertEqual(
            status.json(),
            {
                "id": run_id,
                "status": "running",
                "stage": "Reviewing the saved paragraph",
                "refreshThread": False,
            },
        )
        self.assertEqual(self.client.get(self.url, {**query, "threadId": thread + 1}).status_code, 404)
        self.assertEqual(self.post(**{**stop, "threadId": thread + 1}).status_code, 404)
        other = get_user_model().objects.create_superuser("colleague", "colleague@example.com")
        self.client.force_login(other)
        with patch("apps.matters.views.matter_for_user", return_value=self.matter):
            self.assertEqual(self.client.get(self.url, query).status_code, 404)
            self.assertEqual(self.post(**stop).status_code, 404)
        self.client.force_login(self.user)
        self.assertEqual(self.post(**stop).json(), {"status": "cancelled"})
        self.assertEqual(self.post(**stop).status_code, 200)
        self.assertEqual(self.start(requestId=uid).json()["review"]["status"], "cancelled")
        self.assertEqual(self.client.get(self.url, query).json()["refreshThread"], True)
        with patch("apps.ai.paragraph_runs.review_paragraph") as model:
            from apps.ai.paragraph_runs import execute

            execute(run_id)
            model.assert_not_called()
        self.assertEqual(self.client.get(self.url).json()["messages"][-1]["review"]["status"], "cancelled")
        self.assertEqual(self.start().status_code, 202)

    def test_stop_after_completion_leaves_result_available(self):
        finished = self.start().json()
        response = self.post(
            action="stop_review", reviewId=finished["review"]["id"], threadId=finished["threadId"]
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(ParagraphReview.objects.get().status, "complete")


@override_settings(AI_DRAFTING_ENABLED=False)
@skipUnlessDBFeature("has_select_for_update")
class ConcurrentParagraphDecisionTests(ParagraphReviewFixture, TransactionTestCase):
    def race(self, first, second):
        barrier = Barrier(2, timeout=10)
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(self.user)

        def run(action, client):
            try:
                barrier.wait()
                return action(client).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, action, client) for action, client in zip((first, second), clients)]
            return [future.result(timeout=30) for future in futures]

    def decisions(self):
        proposal = self.manual(self.start().json()["review"])["proposal"]
        url = f"/api/drafts/{self.draft.pk}/operations/{proposal['id']}/decision/"

        def decide(action):
            return lambda client: client.post(url, {"decision": action}, content_type="application/json")

        return decide

    def test_simultaneous_applies_write_one_revision(self):
        decide = self.decisions()
        revision = self.draft.revision
        self.assertEqual(self.race(decide("apply"), decide("apply")), [200, 200])
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.revision, revision + 1)

    def test_simultaneous_opposing_decisions_allow_one_terminal_state(self):
        decide = self.decisions()
        self.assertEqual(sorted(self.race(decide("apply"), decide("reject"))), [200, 409])
        self.draft.refresh_from_db()
        applied = self.draft.operations.get().status == "applied"
        self.assertEqual(self.after in self.draft.sections[0]["body"], applied)

    def test_editor_save_racing_with_apply_cannot_lose_a_change(self):
        decide = self.decisions()

        def save(client):
            return client.patch(
                f"/api/drafts/{self.draft.pk}/",
                {
                    "revision": self.draft.revision,
                    "sections": [{"key": "facts", "body": "Concurrent editor change."}],
                },
                content_type="application/json",
            )

        self.assertEqual(sorted(self.race(decide("apply"), save)), [200, 409])

    def close_during_proposal(self, close_action):
        from threading import Event
        from apps.ai import chat_history, paragraph_runs

        review = self.start().json()["review"]
        chat = {"user": self.user, "kind": "case", "scope_key": str(self.matter.pk)}
        proposal_saved, closing = Event(), Event()
        create_proposal = paragraph_runs._proposal
        withdraw_proposals = chat_history._withdraw_review_proposals

        def pause_proposal(*args):
            operation = create_proposal(*args)
            proposal_saved.set()
            self.assertTrue(closing.wait(10))
            return operation

        def ready_to_withdraw(conversation):
            # The closing transaction now holds the user and conversation locks,
            # while the proposal transaction holds the review and must check its FKs.
            closing.set()
            return withdraw_proposals(conversation)

        def propose():
            try:
                paragraph_runs.propose_wording(
                    user=self.user, matter=self.matter, run_id=review["id"], replacement=self.after
                )
            finally:
                connections.close_all()

        def close():
            try:
                self.assertTrue(proposal_saved.wait(10))
                close_action(**chat)
            finally:
                connections.close_all()

        with patch.object(paragraph_runs, "_proposal", pause_proposal), patch.object(
            chat_history, "_withdraw_review_proposals", ready_to_withdraw
        ):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(action) for action in (propose, close)]
                for future in futures:
                    future.result(timeout=30)
        self.assertEqual(self.draft.operations.get().status, "rejected")

    def test_clear_while_proposal_commits(self):
        from apps.ai.chat_history import clear_messages

        self.close_during_proposal(clear_messages)

    def test_archive_while_proposal_commits(self):
        from apps.ai.chat_history import archive_current_conversation

        self.close_during_proposal(archive_current_conversation)

    @override_settings(TESTING=False)
    def test_stopped_inflight_worker_drops_its_result_and_proposal(self):
        from threading import Event
        from apps.ai import paragraph_runs

        with patch.object(paragraph_runs, "launch"):
            started = self.start().json()
        run_id = started["review"]["id"]
        started_step, stopped = Event(), Event()

        def inflight(*args):
            started_step.set()
            self.assertTrue(stopped.wait(10))
            return {"finding": "Late result", "gaps": []}, self.after

        def worker():
            try:
                paragraph_runs.execute(run_id)
            finally:
                connections.close_all()

        with patch.object(paragraph_runs, "review_paragraph", inflight), ThreadPoolExecutor(
            max_workers=1
        ) as pool:
            future = pool.submit(worker)
            try:
                self.assertTrue(started_step.wait(10))
                self.assertEqual(
                    self.post(
                        action="stop_review", reviewId=run_id, threadId=started["threadId"]
                    ).status_code,
                    200,
                )
            finally:
                stopped.set()
            future.result(timeout=30)
        run = ParagraphReview.objects.get(pk=run_id)
        self.assertEqual(run.status, "cancelled")
        self.assertIsNone(run.operation_id)
        self.assertEqual(run.result, {})
        self.assertNotIn("Late result", run.message.content)

    def test_export_and_apply_use_consistent_revisions(self):
        decide = self.decisions()

        def export(client):
            return client.post(
                f"/api/drafts/{self.draft.pk}/export/",
                {
                    "reviewed": True,
                    "revision": self.draft.revision,
                    "sessionRevision": self.session.revision,
                    "saveToLegalServer": False,
                },
                content_type="application/json",
            )

        applied, exported = self.race(decide("apply"), export)
        self.assertEqual(applied, 200)
        self.assertIn(exported, (200, 409))
