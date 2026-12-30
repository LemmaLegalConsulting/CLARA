from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature

from apps.ai.test_paragraph_review import ParagraphReviewFixture
from apps.drafting.review_excerpts import ExcerptChanged
from apps.drafting.services import create_draft, regeneration_context
from apps.sources.models import ManagedSource, ManagedSourceChunk, ManagedSourceVersion


class ExcerptFixture(ParagraphReviewFixture):
    def discovered(self):
        self.matter.raw_payload["documents"] = [
            {
                "filename": "March rent money order",
                "body": "The March rent receipt records only a purchase of a money order.",
            }
        ]
        self.matter.save(update_fields=["raw_payload"])
        started = self.start(scope="case_file", content="Private discovery question about March rent").json()
        passage = next(
            p for p in started["review"]["result"]["passages"] if p.get("discoveredFrom") == "case_file"
        )
        return {
            "action": "select_excerpt",
            "threadId": started["threadId"],
            "reviewId": started["review"]["id"],
            "passageId": passage["id"],
            "excerptChecksum": passage["excerptChecksum"],
        }, passage


@override_settings(AI_DRAFTING_ENABLED=False)
class ExcerptSelectionTests(ExcerptFixture, TestCase):
    def test_explicit_handoff_preserves_source_and_never_promotes_chat_finding(self):
        body, passage = self.discovered()
        original = self.session.revision
        with patch("apps.ai.paragraph_review.OpenAICompatibleClient") as provider:
            first = self.post(**body)
            self.assertEqual(first.status_code, 200, first.content)
            self.assertTrue(first.json()["added"])
            self.assertFalse(self.post(**body).json()["added"])
            provider.assert_not_called()
        self.session.refresh_from_db()
        self.assertEqual(self.session.revision, original + 1)
        selected = self.session.selected_curated_facts[-1]
        self.assertEqual(selected["text"], passage["text"])
        self.assertEqual(selected["metadata"]["selectedBy"], self.user.pk)
        self.assertEqual(selected["metadata"]["startWord"], passage["startWord"])
        self.assertNotIn(body["reviewId"], str(selected))
        self.assertNotIn("Private discovery question", str(selected))
        self.assertFalse(self.draft.operations.exists())
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.sections, self.sections)
        result = self.start().json()["review"]["result"]
        self.assertTrue(any(p["text"] == passage["text"] for p in result["passages"]))
        self.session.selected_curated_facts.pop()
        self.session.save(update_fields=["selected_curated_facts"])
        self.assertEqual(self.post(**body).status_code, 409)

    def test_source_change_wrong_digest_archived_or_forged_fields_cannot_select(self):
        body, passage = self.discovered()
        self.assertEqual(self.post(**{**body, "text": "Forged."}).status_code, 400)
        self.assertEqual(self.post(**{**body, "excerptChecksum": "wrong"}).status_code, 409)
        self.matter.raw_payload["documents"][0]["body"] = "Corrected source."
        self.matter.save(update_fields=["raw_payload"])
        self.assertEqual(self.post(**body).status_code, 409)
        other = get_user_model().objects.create_superuser("colleague", "colleague@example.com")
        self.client.force_login(other)
        with patch("apps.matters.views.matter_for_user", return_value=self.matter):
            self.assertEqual(self.post(**{**body, "threadId": None}).status_code, 404)
        self.client.force_login(self.user)
        self.post(action="new_thread", threadId=body["threadId"])
        self.assertEqual(self.post(**body).status_code, 409)

    def test_changed_word_locators_and_private_reviews_cannot_share_evidence(self):
        from apps.ai.models import ParagraphReview
        from apps.ai.paragraph_runs import select_excerpt
        from apps.ai.chat_history import ThreadChanged

        body, passage = self.discovered()
        other = get_user_model().objects.create_user("other-reviewer")
        with self.assertRaises(LookupError):
            select_excerpt(matter=self.matter, user=other, body=body)
        self.post(action="new_thread", threadId=body["threadId"])
        with self.assertRaises(ThreadChanged):
            select_excerpt(matter=self.matter, user=self.user, body=body)
        body, passage = self.discovered()
        run = ParagraphReview.objects.get(pk=body["reviewId"])
        stored = next(p for p in run.result["passages"] if p["id"] == passage["id"])
        for start, end in [(0, 1), (2, 1), (1, passage["endWord"] + 1), (2, passage["endWord"])]:
            with self.subTest(start=start, end=end):
                stored.update(startWord=start, endWord=end)
                run.save(update_fields=["result"])
                self.assertEqual(self.post(**body).status_code, 409)

    def test_edited_case_excerpt_does_not_claim_its_old_source_words(self):
        body, _ = self.discovered()
        self.assertTrue(self.post(**body).json()["added"])
        self.session.refresh_from_db()
        entry = self.session.selected_curated_facts[-1]
        entry["text"] = "The attorney records a different amount for March rent."
        self.session.save(update_fields=["selected_curated_facts"])
        reviewed = self.start().json()["review"]["result"]
        changed = next(p for p in reviewed["passages"] if p["text"] == entry["text"])
        self.assertEqual(changed["kind"], "Edited drafting selection")
        self.assertNotIn("selectedExcerpt", changed["provenance"])
        self.assertFalse(changed["documentId"])

    def test_edited_attribution_is_withdrawn_and_changed_case_sources_block_generation(self):
        from apps.drafting.review_excerpts import facts_for_drafting

        body, passage = self.discovered()
        self.assertTrue(self.post(**body).json()["added"])
        self.session.refresh_from_db()
        entry = self.session.selected_curated_facts[-1]
        for changed in [
            {**entry, "citation": "Another record"},
            {**entry, "metadata": {**entry["metadata"], "startWord": 9}},
        ]:
            (fact,) = facts_for_drafting([changed], self.matter.pk)
            self.assertEqual(fact["citation"], "Attorney-edited drafting material")
            self.assertNotIn("metadata", fact)
        self.matter.raw_payload["documents"][0]["body"] = "Source withdrawn and replaced."
        self.matter.save()
        self.session.refresh_from_db()
        with self.assertRaises(ExcerptChanged):
            create_draft(self.session)
        result = self.start(wantsEdit=True).json()["review"]["result"]
        self.assertTrue(any("changed" in gap for gap in result["gaps"]))
        self.assertFalse(any(p["text"] == passage["text"] for p in result["passages"]))

    def test_selection_during_generation_cannot_change_active_job_inputs(self):
        from apps.drafting.models import DraftGenerationJob

        body, _ = self.discovered()
        DraftGenerationJob.objects.create(session=self.session, status=DraftGenerationJob.PENDING)
        self.assertEqual(self.post(**body).status_code, 409)
        self.session.refresh_from_db()
        self.assertEqual(len(self.session.selected_curated_facts), 1)

    def test_summary_hit_pins_original_ocr_and_checks_drafting_approval(self):
        from apps.caselaw.models import CaseLawChunk, CaseLawDecision, CaseLawSearchDocument
        from apps.drafting.review_excerpts import check_selected_libraries

        decision = CaseLawDecision.objects.create(
            title="Synthetic opinion", approved_for_drafting=True, source_sha256="b" * 64
        )
        summary = CaseLawSearchDocument.objects.create(
            decision=decision, document_type="summary", search_text="Index description of a receipt."
        )
        chunks = []
        for ordinal, text in enumerate(["Unrelated evidence.", "The violet receipt records tender."]):
            chunk = CaseLawChunk.objects.create(
                decision=decision, ordinal=ordinal, text=text, page_start=ordinal + 4, page_end=ordinal + 4
            )
            CaseLawSearchDocument.objects.create(
                decision=decision, document_type="ocr_chunk", chunk=chunk, search_text=text
            )
            chunks.append(chunk)
        hit = {
            "id": f"case:{decision.pk}:{summary.pk}",
            "open": {"kind": "caselaw", "decisionId": decision.pk},
            "metadata": {
                "sourceSha256": decision.source_sha256,
                "approvedForDrafting": True,
                "treatmentStatus": decision.treatment_status,
                "supersededOrCriticized": False,
            },
            "corpus": "cases",
            "corpusLabel": "Cases",
            "title": decision.title,
            "citation": "Example opinion",
        }
        with patch("apps.ai.review_library.lookup", return_value=([hit], {"gaps": []})):
            reply = self.start(scope="library", libraryQuery="violet receipt").json()
        passage = next(
            p for p in reply["review"]["result"]["passages"] if p.get("discoveredFrom") == "library"
        )
        self.assertEqual(passage["open"]["ocrChunkId"], chunks[1].pk)
        self.assertEqual((passage["text"], passage["pages"]), (chunks[1].text, [5]))
        body = {
            "action": "select_excerpt",
            "threadId": reply["threadId"],
            "reviewId": reply["review"]["id"],
            "passageId": passage["id"],
            "excerptChecksum": passage["excerptChecksum"],
        }
        decision.approved_for_drafting = False
        decision.save()
        self.assertEqual(self.post(**body).status_code, 409)
        decision.approved_for_drafting = True
        decision.save()
        self.assertTrue(self.post(**body).json()["added"])
        self.session.refresh_from_db()
        chunks[0].text = chunks[1].text
        chunks[0].save()
        check_selected_libraries(self.session.selected_source_results)
        chunks[1].delete()
        with self.assertRaises(ExcerptChanged):
            check_selected_libraries(self.session.selected_source_results)

    def test_promoted_library_reference_remains_background_and_is_rechecked_before_use(self):
        source = ManagedSource.objects.create(
            slug="sample-manual", title="Sample handbook", kind="treatise", state="published"
        )
        version = ManagedSourceVersion.objects.create(
            source=source, number=1, sha256="a" * 64, status="published"
        )
        source.current_version = version
        source.save()
        ManagedSourceChunk.objects.create(
            version=version,
            ordinal=1,
            text="A synthetic violet receipt records tender.",
            page_start=3,
            page_end=4,
        )
        hit = {
            "id": f"managed:{source.pk}:{version.pk}:1",
            "open": {"kind": "managed", "sourceId": source.pk, "versionId": version.pk, "pages": [3, 4]},
            "metadata": {"chunkOrdinal": 1, "sourceSha256": version.sha256},
            "corpus": "treatises",
            "corpusLabel": "Treatises",
            "title": "Sample handbook",
            "citation": "Sample handbook",
        }
        with patch(
            "apps.ai.review_library.lookup",
            return_value=(
                [hit],
                {
                    "query": "violet",
                    "jurisdiction": "",
                    "total": 1,
                    "gaps": [],
                    "coverage": "",
                    "returned": 1,
                },
            ),
        ):
            response = self.start(scope="library", libraryQuery="violet").json()
        p = next(p for p in response["review"]["result"]["passages"] if p.get("discoveredFrom") == "library")
        body = {
            "action": "select_excerpt",
            "reviewId": response["review"]["id"],
            "passageId": p["id"],
            "excerptChecksum": p["excerptChecksum"],
            "threadId": response["threadId"],
        }
        self.assertTrue(self.post(**body).json()["added"])
        self.session.refresh_from_db()
        (selected,) = self.session.selected_source_results
        self.assertEqual(selected["purpose"], "background_reference")
        self.assertEqual(selected["metadata"]["pages"], [3, 4])
        regeneration_context(self.session)
        source.state = "retired"
        source.save()
        # Reopening an existing draft or rendering its approved wording uses a
        # context too. Only a new generation should fail on the retired source.
        regeneration_context(self.session)
        with self.assertRaises(ExcerptChanged):
            create_draft(self.session)
        url = f"/api/drafting-sessions/{self.session.pk}/plan/"
        self.assertEqual(self.client.post(url, {}, content_type="application/json").status_code, 409)
        result = self.start(wantsEdit=True).json()["review"]["result"]
        self.assertTrue(any("changed" in gap for gap in result["gaps"]))
        self.assertFalse(any(p["title"] == "Sample handbook" for p in result["passages"]))
        self.assertFalse(self.draft.operations.exists())


@skipUnlessDBFeature("has_select_for_update")
@override_settings(AI_DRAFTING_ENABLED=False)
class ConcurrentExcerptTests(ExcerptFixture, TransactionTestCase):
    def test_simultaneous_selection_appends_one_copy_and_bumps_once(self):
        body, _ = self.discovered()
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(self.user)
        barrier = Barrier(2, timeout=10)

        def confirm(client):
            try:
                barrier.wait()
                return client.post(self.url, body, content_type="application/json").json()["added"]
            finally:
                connections.close_all()

        revision = self.session.revision
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(confirm, clients)), [False, True])
        self.session.refresh_from_db()
        self.assertEqual(self.session.revision, revision + 1)
