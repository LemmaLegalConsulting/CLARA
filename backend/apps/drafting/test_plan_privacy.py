"""Reopen and render a pre-redaction plan using a generated Word form."""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from docx import Document

from apps.drafting.models import DraftingSession
from apps.drafting.plan_snapshots import public_plan, retain_saved_snapshots
from apps.matters.models import Matter
from apps.sources.library import load_manifest
from apps.templates_app.models import DocumentTemplate


class PlanProjectionTests(SimpleTestCase):
    def test_irregular_snapshot_shapes_keep_provenance_private_on_read_and_edit(self):
        private = {"path": "private-shelf", "refinements": {"path": "private-shelf"}}
        rows = [
            {"sourceKind": kind, "metadata": {"source": private}}
            for kind in ("database", "unknown", None)
        ]
        for value in (rows, {"legacy": rows}, [rows], [{"metadata": [private]}]):
            with self.subTest(shape=type(value).__name__):
                saved = {"available_templates": value}
                public = public_plan(saved)
                self.assertNotIn("private-shelf", repr(public))
                self.assertEqual(public_plan(public), public)
                self.assertEqual(retain_saved_snapshots(saved, public), saved)

    def test_partial_replacement_preserves_surviving_editions(self):
        rows = [
            {"slug": slug, "metadata": {"source": {"path": slug, "converter_version": slug}}}
            for slug in ("first", "second", "third")
        ]
        saved = {"available_templates": rows}
        first, second, third = public_plan(saved)["available_templates"]
        new = {"slug": "new"}
        submitted = {"available_templates": [third, new, first]}
        self.assertEqual(retain_saved_snapshots(saved, submitted)["available_templates"], [rows[2], new, rows[0]])
        indistinguishable = deepcopy(rows[0])
        indistinguishable["metadata"]["source"]["path"] = "other-shelf"
        ambiguous = {"available_templates": [rows[0], indistinguishable, rows[1]]}
        with self.assertRaises(ValueError):
            retain_saved_snapshots(ambiguous, {"available_templates": [first, second]})

    def test_only_the_imported_source_is_projected(self):
        rows = [
            {"sourceKind": "database", "metadata": {"source": "Fictional collection"}},
            {"slug": "already-public", "metadata": {"source": {"sha256": "a" * 64}}},
            {"slug": "no-metadata"},
        ]
        plan = {
            "available_templates": [*rows, {"metadata": {"source": {"converter": {"path": "/example"}}}}],
            "document_items": [{"drafting_instructions": "Keep the /example text."}],
        }
        expected = deepcopy(plan)
        expected["available_templates"][-1]["metadata"]["source"] = {}
        self.assertEqual(public_plan(plan), expected)
        self.assertEqual(public_plan(expected), expected)
        self.assertEqual(retain_saved_snapshots(plan, expected), plan)
        # Existing callers can still deliberately remove or replace the list.
        for replacement in ({}, {"available_templates": rows}):
            self.assertEqual(retain_saved_snapshots(plan, replacement), replacement)
        self.assertIn("converter", plan["available_templates"][-1]["metadata"]["source"])


@override_settings(AI_DRAFTING_ENABLED=False, DRAFT_GENERATION_BACKGROUND=False)
class SavedPlanPrivacyTests(TestCase):
    def test_reopen_edit_generate_and_download_legacy_plan(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        organization = root / "organization"
        self.enterContext(self.settings(
            CONTENT_LIBRARY_DIR=root / "public",
            PUBLISHED_CONTENT_LIBRARY_DIR=root / "published",
            ORGANIZATION_CONTENT_LIBRARY_DIR=organization,
        ))
        original = root / "fictional-original-shelf" / "Fable Slip.docx"
        original.parent.mkdir()
        doc = Document()
        doc.add_paragraph("Fictional slip reference [CASE NUMBER].")
        doc.save(original)
        refinement = organization / "template-refinements" / "fable-slip.yaml"
        refinement.parent.mkdir(parents=True)
        refinement.write_text(
            "schema_version: 1\nslug: fable-slip\nedits:\n"
            "  - find: Fictional slip reference\n    replace: Fictional slip number\n",
            encoding="utf-8",
        )
        refinement_path = refinement.relative_to(organization).as_posix()
        refinement_sha = sha256(refinement.read_bytes()).hexdigest()
        private_markers = (original.parent.name.encode(), b"fictional-refinement-shelf", refinement.name.encode())
        call_command("ingest_document_templates", original, stdout=StringIO())
        template = DocumentTemplate.objects.get(slug="fable-slip")
        original.unlink()  # Only the prepared package can supply the rendered form.

        user = get_user_model().objects.create_user("fable-plan-owner")
        matter = Matter.objects.create(source_system="Manual", external_id="FABLE-104",
                                       raw_payload={"created_by_user_id": user.pk})
        session = DraftingSession.objects.create(
            mode="draft_from_template", template=template, matter=matter, template_data={"case_number": "FABLE-104"},
        )
        url = f"/api/drafting-sessions/{session.pk}/"
        self.assertEqual(self.client.get(url).status_code, 401)
        self.client.force_login(get_user_model().objects.create_user("fable-other-user"))
        self.assertEqual(self.client.get(url + "plan/").status_code, 404)
        self.client.force_login(user)
        created = self.client.post(url + "plan/", {"templateId": template.pk}, content_type="application/json")
        self.assertEqual(created.status_code, 200)
        fresh = created.json()["plan"]
        self.assertEqual(fresh, created.json()["session"]["draftPlan"])
        for marker in private_markers:
            self.assertNotIn(marker, created.content)
        snapshot = next(row for row in fresh["available_templates"] if row["id"] == template.pk)
        public_source = snapshot["metadata"]["source"]
        self.assertEqual(public_source["sha256"], template.metadata["source"]["sha256"])
        self.assertEqual(public_source["refinements"], {"sha256": refinement_sha})

        # A second, older edition is no longer in the catalog and predates sourceKind.
        historic = deepcopy(snapshot)
        historic.pop("sourceKind")
        historic["slug"] = "retired-fable-slip"
        historic["metadata"]["source"] = {
            "path": str(original), "converter_version": "fable-edition-1",
            "refinements": {"path": "fictional-refinement-shelf/edition.yaml", "sha256": "a" * 64},
        }
        legacy = {**fresh, "available_templates": [deepcopy(snapshot), historic]}
        legacy["available_templates"][0]["metadata"]["source"] = template.metadata["source"]
        DraftingSession.objects.filter(pk=session.pk).update(draft_plan=legacy)

        def safe_response(response, status=200):
            self.assertEqual(response.status_code, status)
            for marker in private_markers:
                self.assertNotIn(marker, response.content, "Returned private template provenance")
            return response.json()

        def check_plan(plan):
            current, retired = plan["available_templates"]
            self.assertEqual(current["metadata"]["source"], public_source)
            self.assertEqual(retired["metadata"]["source"], {
                "converter_version": "fable-edition-1", "refinements": {"sha256": "a" * 64},
            })
            self.assertEqual(plan["document_items"], fresh["document_items"])

        # Exercise the authenticated response and both aliases with off-schema archived data.
        for malformed, expected in [
            ({"entries": [historic]}, []),
            ([{**historic, "sourceKind": "unknown"}], [{**historic, "sourceKind": "unknown", "metadata": {
                **historic["metadata"], "source": {"converter_version": "fable-edition-1",
                                                   "refinements": {"sha256": "a" * 64}},
            }}]),
        ]:
            stored = {**legacy, "available_templates": malformed}
            DraftingSession.objects.filter(pk=session.pk).update(draft_plan=stored)
            result = safe_response(self.client.get(url + "plan/"))
            self.assertEqual(result["plan"]["available_templates"], expected)
            self.assertEqual(result["session"]["draftPlan"], result["plan"])
            session.refresh_from_db()
            self.assertEqual(session.draft_plan, stored)
        DraftingSession.objects.filter(pk=session.pk).update(draft_plan=legacy)

        reopened = safe_response(self.client.get(url))
        self.assertEqual(reopened["resume"]["recommendedView"], "plan")
        check_plan(reopened["session"]["draftPlan"])
        listed = safe_response(self.client.get("/api/drafting-sessions/"))
        check_plan(next(row for row in listed["sessions"] if row["id"] == session.pk)["draftPlan"])
        result = safe_response(self.client.get(url + "plan/"))
        check_plan(result["plan"])
        self.assertEqual(result["plan"], result["session"]["draftPlan"])
        session.refresh_from_db()
        self.assertEqual(session.draft_plan, legacy)
        conflict = safe_response(self.client.patch(url, {"revision": session.revision + 1},
                                                  content_type="application/json"), 409)
        check_plan(conflict["session"]["draftPlan"])

        edited = {**result["plan"], "summary": "Reviewed fictional slip."}
        response = safe_response(self.client.patch(url + "plan/", {"draftPlan": edited, "revision": session.revision},
                                                  content_type="application/json"))
        self.assertEqual(response["plan"], response["session"]["draftPlan"])
        self.assertEqual(response["plan"], edited)

        session.refresh_from_db()
        self.assertEqual(session.draft_plan["available_templates"], legacy["available_templates"])

        # Two saved originals that look identical to the client cannot be matched on a partial edit.
        twin = deepcopy(legacy["available_templates"][0])
        twin["metadata"]["source"]["path"] = str(original.with_name("Other slip.docx"))
        ambiguous = {**session.draft_plan, "available_templates": [*legacy["available_templates"], twin]}
        DraftingSession.objects.filter(pk=session.pk).update(draft_plan=ambiguous)
        subset = {**edited, "available_templates": edited["available_templates"][:1]}
        rejected = safe_response(self.client.patch(url + "plan/", {"draftPlan": subset, "revision": session.revision},
                                                  content_type="application/json"), 400)
        self.assertIn("cannot distinguish", rejected["error"])
        session.refresh_from_db()
        self.assertEqual(session.draft_plan, ambiguous)
        DraftingSession.objects.filter(pk=session.pk).update(draft_plan={**legacy, "summary": edited["summary"]})

        # A partial catalog replacement keeps the surviving edition's private provenance.
        partial = safe_response(self.client.patch(url + "plan/", {"draftPlan": subset, "revision": session.revision},
                                                 content_type="application/json"))
        self.assertEqual(partial["plan"], subset)
        self.assertEqual(partial["session"]["draftPlan"], subset)
        session.refresh_from_db()
        self.assertEqual(session.draft_plan["available_templates"], legacy["available_templates"][:1])

        reopened_subset = safe_response(self.client.get(url + "plan/"))
        self.assertEqual(reopened_subset["plan"], subset)
        self.assertEqual(reopened_subset["session"]["draftPlan"], subset)

        generated = safe_response(self.client.post(url + "drafts/", {}, content_type="application/json"), 201)
        draft_id = generated["drafts"][0]["id"]
        self.assertEqual(safe_response(self.client.get(url + "drafts/"))["drafts"][0]["id"], draft_id)
        output = self.client.get(f"/api/drafts/{draft_id}/export/?saveToLegalServer=0")
        self.assertEqual(output.status_code, 200)
        self.assertIn("Fictional slip number FABLE-104.", [p.text for p in Document(BytesIO(output.content)).paragraphs])
        with ZipFile(BytesIO(output.content)) as archive:
            for member in archive.namelist():
                part = archive.read(member)
                for marker in private_markers:
                    self.assertNotIn(marker, member.encode())
                    self.assertNotIn(marker, part)
        session.refresh_from_db()
        template.refresh_from_db()
        self.assertEqual(session.draft_plan["available_templates"], legacy["available_templates"][:1])
        self.assertEqual(session.draft_plan["summary"], edited["summary"])
        self.assertEqual(load_manifest(organization / template.content_path)["source"], template.metadata["source"])
        self.assertEqual(template.metadata["source"]["path"], str(original))
        self.assertEqual(template.metadata["source"]["refinements"], {"path": refinement_path, "sha256": refinement_sha})
