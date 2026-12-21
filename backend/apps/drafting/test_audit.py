import hashlib
import json
import zipfile
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree as ET

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.drafting.audit import draft_ai_audit
from apps.drafting.components import record_sections
from apps.drafting.models import DraftDocument, DraftExportReview, DraftingSession, SourceBinding
from apps.exporting.services import render_docx_bytes
from apps.exporting.docx_metadata import REVIEW_REFERENCE_PROPERTY, embed_review_reference, strip_ai_audit_metadata
from apps.matters.models import Matter
from apps.sources.connectors.legalserver import LegalServerError
from apps.matters.legalserver_notes import ai_audit_case_note


CUSTOM_NS = "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"


def custom_properties(archive):
    document = ET.fromstring(archive.read("docProps/custom.xml"))
    return {element.get("name"): next(iter(element)).text for element in document}


class DraftAIAuditTests(TestCase):
    def setUp(self):
        matter = Matter.objects.create(
            external_id="LS-AUDIT",
            client_name="Jane Tenant",
            matter_type="Eviction",
            jurisdiction="Housing Court",
        )
        session = DraftingSession.objects.create(mode="draft_from_template", matter=matter)
        self.draft = DraftDocument.objects.create(
            session=session,
            title="Answer",
            sections=[],
            plain_text="",
        )
        record_sections(
            self.draft,
            [{"key": "defense", "label": "Defense", "body": "First AI paragraph.\n\nSecond AI paragraph."}],
            origin="ai",
            instruction="Explain the notice defect.",
        )
        version = self.draft.components.get(stable_key="defense").current_version
        SourceBinding.objects.create(
            component_version=version,
            source_key="orc-5321",
            source_kind="statute",
            role="legal_authority",
            support_type="direct",
            label="Ohio Revised Code",
            citation="R.C. 5321.04",
            locator={"section": "5321.04"},
            excerpt="A landlord shall maintain fit premises.",
        )

    def test_audit_keeps_ai_output_after_a_human_rewrites_the_component(self):
        record_sections(
            self.draft,
            [{"key": "defense", "label": "Defense", "body": "Attorney-approved replacement."}],
            origin="human",
        )

        audit = draft_ai_audit(self.draft)

        self.assertEqual(len(audit["aiInteractions"]), 1)
        interaction = audit["aiInteractions"][0]
        self.assertFalse(interaction["isCurrentVersion"])
        self.assertEqual(
            [paragraph["text"] for paragraph in interaction["paragraphs"]],
            ["First AI paragraph.", "Second AI paragraph."],
        )
        self.assertEqual(interaction["instruction"], "Explain the notice defect.")
        self.assertEqual(interaction["sources"][0]["sourceKey"], "orc-5321")
        note = ai_audit_case_note(audit)
        self.assertIn("AI version 1 (superseded)", note)
        self.assertIn("R.C. 5321.04", note)
        self.assertIn("has not been reviewed by an attorney", note)
        self.assertTrue(note.endswith("not a substitute for checking current law."))

    def test_model_supplied_review_claim_does_not_clear_export_review_notice(self):
        record_sections(
            self.draft,
            [{"key": "defense", "label": "Defense", "body": "Model replacement.",
              "reviewed": True, "needs_attorney_review": False, "origin": "human"}],
            origin="ai",
        )
        current = self.draft.components.get(stable_key="defense").current_version
        self.assertEqual(current.origin, "ai")
        audit = draft_ai_audit(self.draft)
        self.assertEqual(len(audit["aiInteractions"]), 2)
        self.assertIn("has not been reviewed by an attorney", ai_audit_case_note(audit))

    def test_auto_repair_does_not_clear_export_review_notice_or_ai_provenance(self):
        from apps.validation.repair import apply_repairs

        before = draft_ai_audit(self.draft)["aiInteractions"]
        self.draft.plain_text = "Stale projection"
        self.draft.save(update_fields=["plain_text"])
        apply_repairs(self.draft, [{"severity": "error", "action": {"type": "refresh_plain_text"}}])
        self.draft.refresh_from_db()
        self.assertIn("First AI paragraph.", self.draft.plain_text)
        audit = draft_ai_audit(self.draft)
        self.assertEqual(audit["aiInteractions"], before)
        self.assertIn("has not been reviewed by an attorney", ai_audit_case_note(audit))

    def test_docx_custom_properties_carry_the_same_json_audit(self):
        payload = render_docx_bytes(self.draft)

        with zipfile.ZipFile(BytesIO(payload)) as archive:
            custom = ET.fromstring(archive.read("docProps/custom.xml"))
            properties = {
                child.get("name"): next(iter(child)).text
                for child in custom.findall(f"{{{CUSTOM_NS}}}property")
            }
            content_types = archive.read("[Content_Types].xml").decode("utf-8")
            relationships = archive.read("_rels/.rels").decode("utf-8")

        embedded = json.loads(properties["Legal Drafting Tool AI Audit JSON"])
        self.assertEqual(embedded["document"]["draftId"], self.draft.id)
        self.assertEqual(embedded["aiInteractions"][0]["paragraphs"][0]["text"], "First AI paragraph.")
        self.assertEqual(properties["Legal Drafting Tool AI Paragraph Count"], "2")
        self.assertIn("custom-properties", content_types)
        self.assertIn("custom-properties", relationships)


    @override_settings(ENABLE_DEMO_MATTERS=True, LEGALSERVER_ALLOW_WRITES=False)
    def test_marked_download_and_confirmed_export_at_exact_revisions(self):
        self.draft.session.matter.source_system = "Demo"
        self.draft.session.matter.save(update_fields=["source_system"])
        reviewer = User.objects.create_user(username="test-reviewer")
        self.client.force_login(reviewer)
        self.draft.refresh_from_db()
        url = f"/api/drafts/{self.draft.pk}/export/"
        payload = {
            "reviewed": True,
            "revision": self.draft.revision,
            "sessionRevision": self.draft.session.revision,
            "saveToLegalServer": False,
        }

        marked = self.client.get(url, {"reviewed": "true", "saveToLegalServer": "0"})
        self.assertEqual(marked.status_code, 200)
        with zipfile.ZipFile(BytesIO(marked.content)) as archive:
            xml = archive.read("word/document.xml").decode()
            self.assertIn("AI-ASSISTED DRAFT — DO NOT FILE", xml)
            self.assertIn("First AI paragraph.", xml)
            self.assertIn("Legal Drafting Tool AI Audit JSON", archive.read("docProps/custom.xml").decode())
            self.assertNotIn(REVIEW_REFERENCE_PROPERTY, custom_properties(archive))
        self.assertEqual(self.client.post(url, {**payload, "reviewed": "true"}, content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(url, {**payload, "revision": payload["revision"] + 1}, content_type="application/json").status_code, 409)
        self.assertEqual(self.client.post(url, {**payload, "sessionRevision": payload["sessionRevision"] + 1}, content_type="application/json").status_code, 409)
        self.assertFalse(DraftExportReview.objects.exists())

        approved = self.client.post(url, payload, content_type="application/json")
        self.assertEqual(approved.status_code, 200)
        self.assertIn("-reviewed.docx", approved["Content-Disposition"])
        self.assertEqual(approved["Cache-Control"], "private, no-store")
        with zipfile.ZipFile(BytesIO(approved.content)) as archive:
            xml = archive.read("word/document.xml").decode()
            self.assertIn("First AI paragraph.", xml)
            self.assertNotIn("DO NOT FILE", xml)
            for info in archive.infolist():
                self.assertNotIn(b"Legal Drafting Tool AI Audit JSON", archive.read(info))
        self.assertEqual(len(draft_ai_audit(self.draft)["aiInteractions"]), 1)
        logged = DraftExportReview.objects.get()
        self.assertEqual(logged.reviewer, reviewer)
        self.assertEqual(logged.draft_revision, self.draft.revision)
        self.assertEqual(logged.content_sha256, hashlib.sha256(approved.content).hexdigest())
        self.assertEqual(logged.reference.version, 4)
        with zipfile.ZipFile(BytesIO(approved.content)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(custom_properties(archive), {REVIEW_REFERENCE_PROPERTY: str(logged.reference)})
            self.assertIn(b"custom-properties", archive.read("_rels/.rels"))
            self.assertIn(b'<Relationships xmlns="', archive.read("_rels/.rels"))
            self.assertIn(b"custom-properties+xml", archive.read("[Content_Types].xml"))
            self.assertIn(b'<Types xmlns="', archive.read("[Content_Types].xml"))
        with self.assertRaises(DraftExportReview.DoesNotExist):
            DraftExportReview.objects.get(reference=uuid4())

        record_sections(self.draft, [{"key": "defense", "body": "Later human edit."}], origin="human")
        self.assertEqual(self.client.post(url, payload, content_type="application/json").status_code, 409)
        new_draft = self.client.get(url, {"saveToLegalServer": "0"})
        with zipfile.ZipFile(BytesIO(new_draft.content)) as archive:
            self.assertIn("DO NOT FILE", archive.read("word/document.xml").decode())
        self.assertEqual(DraftExportReview.objects.count(), 1)

    @override_settings(LEGALSERVER_ALLOW_WRITES=True)
    def test_reviewed_export_uploads_clean_docx_and_separate_case_note(self):
        matter = self.draft.session.matter
        matter.source_system = "LegalServer"
        matter.raw_payload = {"matter_uuid": "30f3c285-511b-4ce7-b155-3f484fa5e2e4", "matter_database_id": 713}
        matter.save(update_fields=["source_system", "raw_payload"])
        reviewer = User.objects.create_user(username="test-delivery-reviewer", is_superuser=True)
        self.client.force_login(reviewer)
        record_sections(self.draft, [
            {"key": "defense", "label": "Defense", "body": "First AI paragraph.\n\nSecond AI paragraph."},
            {"key": "alternative", "label": "Alternative", "body": "Alternative AI suggestion."},
        ], origin="ai")
        record_sections(self.draft, [
            {"key": "defense", "label": "Defense", "body": "Reviewed human override."},
            {"key": "unrelated", "label": "Human-only section", "body": "Unrelated human text."},
        ], origin="human")
        self.draft.refresh_from_db()
        url = f"/api/drafts/{self.draft.pk}/export/"
        payload = {
            "reviewed": True,
            "revision": self.draft.revision,
            "sessionRevision": self.draft.session.revision,
            "saveToLegalServer": True,
        }
        with (
            patch("apps.drafting.views.user_can_access_matter", return_value=True),
            patch("apps.matters.services.user_can_access_matter", return_value=True),
            patch("apps.matters.legalserver_delivery.LegalServerClient") as connector,
        ):
            remote = connector.return_value
            remote.configured = True
            remote.upload_matter_document.return_value = {"id": "test-document"}
            remote.create_note.return_value = {"id": "test-note"}
            approved = self.client.post(url, payload, content_type="application/json")
            self.assertEqual(approved.status_code, 200)
            self.assertEqual(approved["X-LegalServer-Delivery"], "saved")
            self.assertEqual(approved["X-LegalServer-AI-Audit"], "saved")
            remote.upload_matter_document.assert_called_once()
            remote.create_note.assert_called_once()
            note = remote.create_note.call_args.kwargs
            self.assertEqual(remote.create_note.call_args.args, ("713",))
            self.assertIn("AI suggestion, version 1 (not current)", note["body"])
            self.assertIn("First AI paragraph.", note["body"])
            self.assertIn("Human edit, version 2 (in reviewed document)", note["body"])
            self.assertIn("Reviewed human override.", note["body"])
            self.assertIn("Alternative AI suggestion.", note["body"])
            self.assertIn("Section removed before review", note["body"])
            self.assertIn("Reviewed by: test-delivery-reviewer", note["body"])
            self.assertIn(hashlib.sha256(approved.content).hexdigest(), note["body"])
            self.assertNotIn("Unrelated human text.", note["body"])
            self.assertNotIn("Explain the notice defect.", note["body"])
            self.assertNotIn("A landlord shall maintain fit premises.", note["body"])
            review = DraftExportReview.objects.get(draft=self.draft, reviewer=reviewer)
            self.assertNotIn(str(review.reference), note["body"])
            self.assertFalse(note["upsert"])
            sent = remote.upload_matter_document.call_args.kwargs
            self.assertEqual(remote.upload_matter_document.call_args.args, (matter.raw_payload["matter_uuid"],))
            self.assertEqual(sent["content"], approved.content)
            self.assertTrue(sent["filename"].endswith("-reviewed.docx"))
            with zipfile.ZipFile(BytesIO(sent["content"])) as archive:
                xml = archive.read("word/document.xml")
                self.assertEqual(custom_properties(archive), {REVIEW_REFERENCE_PROPERTY: str(review.reference)})
                self.assertNotIn(str(review.reference).encode(), xml)
                self.assertIn(b"Reviewed human override.", xml)
                self.assertNotIn(b"DO NOT FILE", xml)
                self.assertNotIn(b"First AI paragraph.", xml)
                for info in archive.infolist():
                    self.assertNotIn(b"Legal Drafting Tool AI Audit JSON", archive.read(info))
            self.assertEqual(len(draft_ai_audit(self.draft)["aiInteractions"]), 2)
            self.assertTrue(DraftExportReview.objects.filter(draft=self.draft, reviewer=reviewer).exists())

            # A failed note write does not break the clean download or mask
            # the distinction between an uploaded document and a failed note.
            remote.create_note.side_effect = LegalServerError("simulated note failure")
            retried = self.client.post(url, payload, content_type="application/json")
            self.assertEqual(retried.status_code, 200)
            self.assertEqual(retried["X-LegalServer-Delivery"], "saved")
            self.assertEqual(retried["X-LegalServer-AI-Audit"], "failed")
            self.assertEqual(remote.create_note.call_args.kwargs["external_id"], note["external_id"])
            self.assertTrue(remote.create_note.call_args.kwargs["upsert"])

            remote.reset_mock(side_effect=True)
            with patch.object(User, "has_perm", side_effect=lambda perm: perm == "matters.write_legalserver_documents"):
                limited = self.client.post(url, payload, content_type="application/json")
            self.assertEqual(limited.status_code, 200)
            self.assertEqual(limited["X-LegalServer-Delivery"], "saved")
            self.assertEqual(limited["X-LegalServer-AI-Audit"], "skipped")
            self.assertIn("case note was not saved", limited["X-LegalServer-AI-Audit-Message"])
            remote.create_note.assert_not_called()

            remote.reset_mock(side_effect=True)
            plain = self.client.post(url, {**payload, "saveToLegalServer": False}, content_type="application/json")
            self.assertEqual(plain.status_code, 200)
            remote.create_note.assert_not_called()
            remote.upload_matter_document.assert_not_called()

            marked = self.client.get(url, {"saveToLegalServer": "1"})
            self.assertEqual(marked.status_code, 200)
            remote.create_note.assert_called_once()
            self.assertNotEqual(remote.create_note.call_args.kwargs["external_id"], note["external_id"])

    def test_reference_replaces_old_reference_but_keeps_non_clara_properties(self):
        original = render_docx_bytes(self.draft)
        source = BytesIO()
        with zipfile.ZipFile(BytesIO(original)) as archive, zipfile.ZipFile(source, "w") as updated:
            for info in archive.infolist():
                content = archive.read(info)
                if info.filename == "docProps/custom.xml":
                    xml = ET.fromstring(content)
                    version = ET.SubElement(xml, f"{{{CUSTOM_NS}}}property", {"name": "Internal Form Version", "pid": "100"})
                    ET.SubElement(version, "text").text = "v2"
                    content = ET.tostring(xml)
                if info.filename in {"[Content_Types].xml", "_rels/.rels"}:
                    # Older CLARA exports used ElementTree's generated prefixes.
                    content = ET.tostring(ET.fromstring(content))
                updated.writestr(info, content)
        first, second = uuid4(), uuid4()
        referenced = embed_review_reference(embed_review_reference(source.getvalue(), first), second)
        with zipfile.ZipFile(BytesIO(referenced)) as archive:
            self.assertEqual(custom_properties(archive), {"Internal Form Version": "v2", REVIEW_REFERENCE_PROPERTY: str(second)})
            self.assertNotIn(str(first).encode(), archive.read("docProps/custom.xml"))
            self.assertIn(b'<Types xmlns="', archive.read("[Content_Types].xml"))
            self.assertIn(b'<Relationships xmlns="', archive.read("_rels/.rels"))

    def test_admin_reference_search_is_exact_and_requires_permission(self):
        target = DraftExportReview.objects.create(
            draft=self.draft, draft_revision=1, session_revision=1, content_sha256="a" * 64, reference=uuid4(),
        )
        other = DraftExportReview.objects.create(
            draft=self.draft, draft_revision=1, session_revision=1, content_sha256="b" * 64, reference=uuid4(),
        )
        changelist = reverse("admin:drafting_draftexportreview_changelist")
        self.client.force_login(User.objects.create_user(username="ordinary-user"))
        self.assertEqual(self.client.get(changelist, {"q": str(target.reference)}).status_code, 302)
        self.client.force_login(User.objects.create_user(username="staff-no-review-permission", is_staff=True))
        self.assertEqual(self.client.get(changelist, {"q": str(target.reference)}).status_code, 403)
        self.client.force_login(User.objects.create_user(username="review-admin", is_staff=True, is_superuser=True))
        response = self.client.get(changelist, {"q": str(target.reference).upper()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["cl"].result_list), [target])
        self.assertNotContains(response, str(other.reference))

    def test_strip_audit_preserves_other_custom_properties(self):
        embedded = render_docx_bytes(self.draft)
        output = BytesIO()
        with zipfile.ZipFile(BytesIO(embedded)) as source, zipfile.ZipFile(output, "w") as updated:
            for info in source.infolist():
                content = source.read(info)
                if info.filename == "docProps/custom.xml":
                    xml = ET.fromstring(content)
                    ET.SubElement(xml, f"{{{CUSTOM_NS}}}property", {"name": "Internal Form Version", "pid": "100"})
                    content = ET.tostring(xml)
                updated.writestr(info, content)
        with zipfile.ZipFile(BytesIO(strip_ai_audit_metadata(output.getvalue()))) as archive:
            xml = archive.read("docProps/custom.xml").decode()
            self.assertIn("Internal Form Version", xml)
            self.assertNotIn("Legal Drafting Tool AI ", xml)
