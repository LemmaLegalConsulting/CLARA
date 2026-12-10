from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from apps.ai import case_commands
from apps.ai.models import ChatMessage
from apps.ai.test_paragraph_review import ParagraphReviewFixture
from apps.drafting.models import DraftDocument, DraftingSession
from apps.matters.models import Matter


@override_settings(AI_DRAFTING_ENABLED=False)
class CaseCommandTests(ParagraphReviewFixture, TestCase):
    def test_inventory_is_bounded_and_authorized_before_counting(self):
        for i in range(12):
            DraftDocument.objects.create(session=self.session, title=f"Saved draft {i}")
        other = Matter.objects.create(external_id="different-matter", source_system="Manual")
        unrelated = DraftingSession.objects.create(matter=other, mode="draft_from_scratch")
        DraftDocument.objects.create(session=unrelated, title="Private title")
        template = DraftingSession.objects.create(matter=self.matter, mode="template_fill")
        DraftDocument.objects.create(session=template, title="Template fields")
        with patch("apps.matters.views.case_chat_reply") as provider:
            reply = self.post(content="/DRAFTS").json()
            provider.assert_not_called()
        self.assertEqual(reply["inventory"]["total"], 13)
        items = reply["inventory"]["items"]
        self.assertEqual(len(items), 10)
        self.assertEqual([item["label"] for item in items[:2]], ["Saved draft 11", "Saved draft 10"])
        self.assertEqual(set(items[0]), {"label", "draftId", "sessionId", "kind"})
        self.assertEqual(self.client.get(self.url).json()["messages"][-1]["inventory"], reply["inventory"])

    def test_only_my_pending_decisions_appear(self):
        review = self.manual(self.start().json()["review"])
        reply = self.post(content="/reviews").json()
        (item,) = reply["inventory"]["items"]
        self.assertEqual(item["reviewId"], review["id"])
        self.assertEqual(item["threadId"], reply["threadId"])
        other = get_user_model().objects.create_superuser("second", "second@example.com")
        with patch("apps.matters.views.matter_for_user", return_value=self.matter):
            self.client.force_login(other)
            self.assertEqual(self.post(content="/reviews").json()["inventory"]["total"], 0)
            self.assertEqual(self.client.get(self.url, {"threadId": item["threadId"]}).status_code, 404)
        self.client.force_login(self.user)
        self.decide(review, "reject")
        self.assertEqual(self.post(content="/reviews").json()["inventory"]["total"], 0)

    def test_unknown_commands_arguments_and_signatures(self):
        with patch("apps.matters.views.case_chat_reply", return_value={"message": "Reply."}) as provider:
            for content in ["/unfamiliar", "/drafts extra"]:
                self.assertIn("/reviews", self.post(content=content).json()["message"])
            provider.assert_not_called()
            self.assertFalse(case_commands.is_command("How should I use /drafts?"))
            self.post(content="/s/ Advocate")
            history = provider.call_args.kwargs["messages"]
            self.assertEqual([message["content"] for message in history], ["/s/ Advocate"])

    def test_retry_and_archive(self):
        request_id = str(uuid4())
        first = self.post(content="/drafts", requestId=request_id).json()
        self.assertEqual(self.post(content="/drafts", requestId=request_id).json(), first)
        self.assertEqual(self.post(content="/reviews", requestId=request_id).status_code, 400)
        self.assertEqual(ChatMessage.objects.count(), 2)
        self.post(action="new_thread")
        self.assertEqual(self.post(content="/drafts", requestId=request_id).status_code, 409)
        self.assertEqual(self.post(content="/drafts", threadId=first["threadId"]).status_code, 409)
        self.assertEqual(ChatMessage.objects.count(), 2)

    def test_failed_second_write_rolls_back_first(self):
        create = ChatMessage.objects.create

        def write(**kwargs):
            if kwargs["role"] == "assistant":
                raise RuntimeError("Simulated interruption")
            return create(**kwargs)

        with patch.object(ChatMessage.objects, "create", side_effect=write), self.assertRaises(RuntimeError):
            self.post(content="/drafts")
        self.assertFalse(ChatMessage.objects.exists())

    def test_find_matches_source_text_only_and_keeps_private_results_out_of_model_input(self):
        self.matter.raw_payload.update(
            {
                "notes": [
                    {
                        "subject": "Original note",
                        "body": "🟠 Paid [MÄRZ]. Paid [März].",
                        "date_posted": "2024-03-01",
                    },
                    {"subject": "Case chat: Private", "body": "Excluded [März]."},
                    {"subject": "Document received", "body": "Document received via webhook [März]."},
                ],
                "documents": [
                    {"filename": "March", "description": "Unverified [März]."},
                    {"filename": "Download", "download_url": "https://example.invalid/original"},
                ],
            }
        )
        self.matter.save()
        token = str(uuid4())
        with patch("apps.matters.views.case_chat_reply") as provider, patch(
            "apps.matters.document_context.LegalServerClient.download_document"
        ) as download:
            reply = self.post(content="/FIND [märz]", requestId=token).json()
            provider.assert_not_called()
            download.assert_not_called()
        result = reply["evidenceSearch"]
        self.assertEqual(
            (result["matched"], result["searched"], result["remoteOnly"], result["unavailable"]), (1, 1, 1, 1)
        )
        (hit,) = result["hits"]
        self.assertEqual(
            (hit["match"], hit["startCharacter"], hit["endCharacter"], hit["dateLabel"]),
            ("[MÄRZ]", 8, 13, "Posted: 2024-03-01"),
        )
        self.matter.raw_payload["notes"] = []
        self.matter.save()
        self.assertEqual(self.post(content="/FIND [märz]", requestId=token).json(), reply)
        self.assertEqual(self.client.get(self.url).json()["messages"][-1]["evidenceSearch"], result)
        with patch("apps.matters.views.case_chat_reply", return_value={"message": "Reply."}) as provider:
            self.post(content="Next question")
        self.assertEqual(
            provider.call_args.kwargs["messages"], [{"role": "user", "content": "Next question"}]
        )

    def test_ordinary_model_turn_does_not_inherit_paragraph_questions_or_findings(self):
        self.start(content="Private question about a specific paragraph.")
        self.post(content="/find secret strategy")
        with patch(
            "apps.matters.views.case_chat_reply", return_value={"message": "A general answer."}
        ) as reply:
            self.post(content="General question")
            self.post(content="Follow-up")
        self.assertEqual(
            reply.call_args.kwargs["messages"],
            [
                {"role": "user", "content": "General question"},
                {"role": "assistant", "content": "A general answer."},
                {"role": "user", "content": "Follow-up"},
            ],
        )

    def test_malformed_tool_requests_do_not_fall_through_to_model(self):
        with patch("apps.matters.views.case_chat_reply") as reply:
            for body in ([], {"action": "missing_tool", "content": "question"}, {"messages": ["bad"]}):
                self.assertEqual(
                    self.client.post(self.url, body, content_type="application/json").status_code, 400
                )
            self.assertEqual(
                self.client.post(self.url, "{", content_type="application/json").status_code, 400
            )
        reply.assert_not_called()

    def test_find_phrase_across_a_line_wrap_preserves_source_offsets(self):
        self.matter.raw_payload["documents"] = [
            {"filename": "Sample notice", "body": "The notice to\nquit arrived."}
        ]
        self.matter.save()
        result = self.post(content="/find NOTICE TO QUIT").json()["evidenceSearch"]
        (hit,) = result["hits"]
        self.assertEqual(
            (hit["match"], hit["startCharacter"], hit["endCharacter"]), ("notice to\nquit", 5, 18)
        )

    def test_find_reports_partial_coverage_and_caps_results(self):
        from apps.matters import evidence_search

        self.matter.raw_payload["documents"] = [
            {"filename": str(i), "body": "First. Late."} for i in range(12)
        ]
        self.matter.save()
        with patch.object(evidence_search, "MAX_DOCUMENTS", 10), patch.object(
            evidence_search, "MAX_CHARACTERS", 6
        ):
            result = self.post(content="/find first.").json()["evidenceSearch"]
            self.assertEqual(
                (result["matched"], len(result["hits"]), result["truncated"], result["overLimit"]),
                (10, 8, 10, 2),
            )
            self.assertEqual(self.post(content="/find Late").json()["evidenceSearch"]["matched"], 0)
        self.assertEqual(self.post(content="/find").status_code, 400)
        self.assertEqual(self.post(content="/find " + "x" * 161).status_code, 400)
