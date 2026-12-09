import hashlib
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from docx import Document

from apps.drafting.models import DraftDocument, DraftingSession
from apps.matters.models import Matter
from apps.sources.library import load_manifest
from apps.templates_app import publication
from apps.templates_app.content_library import sync_prepared_templates
from apps.templates_app.ingestion import ingest_docx
from apps.templates_app.publication import TemplatePublicationUnavailable
from apps.templates_app.refinements import RefinementError
from apps.templates_app.models import DocumentTemplate


class TemplatePreflightTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        # post_migrate can seed the test catalog from a previous fictional
        # rehearsal before the per-test provider settings below take effect.
        DocumentTemplate.objects.filter(slug__startswith="fable-").delete()
        self.organization = self.root / "organization"
        self.enterContext(self.settings(
            ORGANIZATION_CONTENT_LIBRARY_DIR=self.organization,
            CONTENT_LIBRARY_DIR=self.root / "public",
            PUBLISHED_CONTENT_LIBRARY_DIR=self.root / "published",
        ))

    def document(self, name, body):
        path = self.root / name
        doc = Document()
        doc.add_paragraph(body)
        doc.save(path)
        return path

    def preflight(self, *files, review=False):
        output = StringIO()
        with CaptureQueriesContext(connection) as queries:
            if review:
                with self.assertRaisesMessage(CommandError, "Resolve the reported findings"):
                    call_command("preflight_document_templates", *files, stdout=output)
            else:
                call_command("preflight_document_templates", *files, stdout=output)
        self.assertTrue(all(q["sql"].lstrip().upper().startswith("SELECT") for q in queries))
        return output.getvalue()

    def test_copy_and_changed_bytes_at_normalized_slug(self):
        original = self.document("Fable Slip.docx", "Fictional first edition")
        changed = self.document("FABLE - Slip.DOCX", "Fictional second edition")
        copy = self.root / "Fable copy.docx"
        shutil.copyfile(original, copy)
        before = {p: p.read_bytes() for p in self.root.iterdir()}

        report = self.preflight(original, copy, changed, review=True)

        self.assertNotIn("Preflight fingerprint:", report)
        digest = hashlib.sha256(before[original]).hexdigest()
        self.assertIn(f"{original}  slug=fable-slip  sha256={digest}", report)
        self.assertIn(f"{copy}  slug=fable-copy  sha256={digest}", report)
        self.assertIn(f"Duplicate batch input of {original}", report)
        self.assertEqual(report.count("Batch slug collision:"), 2)
        self.assertEqual({p: p.read_bytes() for p in self.root.iterdir()}, before)

    def test_existing_package_before_sync_and_catalog_after_package_removal(self):
        path = self.document("Fable Slip.docx", "Fictional original")
        original_digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertIn("No digest or slug conflicts", self.preflight(path))
        # Use the ordinary single-file import to establish each catalog state.
        call_command("ingest_document_templates", path, "--no-sync", stdout=StringIO())
        self.assertIn("Same source bytes:", self.preflight(path))
        changed = self.document("Fable-Slip.docx", "Fictional revision")
        assets = {p: p.read_bytes() for p in self.organization.rglob("*") if p.is_file()}
        report = self.preflight(changed, review=True)
        self.assertIn("Existing slug has different source bytes:", report)
        self.assertIn(original_digest, report)
        self.assertEqual({p: p.read_bytes() for p in self.organization.rglob("*") if p.is_file()}, assets)
        self.assertFalse(DocumentTemplate.objects.filter(slug="fable-slip").exists())

        call_command("ingest_document_templates", path, stdout=StringIO())
        self.organization.rename(self.root / "offline")
        self.assertIn("Same source bytes: indexed template", self.preflight(path))
        self.assertIn(f"indexed template sha256={original_digest}", self.preflight(changed, review=True))

    def test_admin_slug_and_package_without_provenance_require_review(self):
        path = self.document("Fable Slip.docx", "Fictional form")
        DocumentTemplate.objects.create(title="Fable Slip", slug="fable-slip")
        package = self.root / "published" / "document-templates" / "fable-slip"
        package.mkdir(parents=True)
        report = self.preflight(path, review=True)
        self.assertIn("admin-managed template", report)
        self.assertIn("no readable source digest", report)
        self.assertFalse(self.organization.exists())

    def fingerprint(self, *files):
        report = self.preflight(*files)
        return report.split("Preflight fingerprint: ")[1].strip()

    def confirm(self, fingerprint, *files):
        with CaptureQueriesContext(connection) as queries:
            call_command("confirm_document_templates", *files, "--fingerprint", fingerprint, stdout=StringIO())
        self.assertTrue(all(q["sql"].lstrip().upper().startswith("SELECT") for q in queries))

    def test_changed_bytes_with_same_size_and_timestamp_refuse_whole_batch(self):
        first = self.document("Fable First.docx", "Fictional first form")
        second = self.document("Fable Second.docx", "Fictional second form")
        with ZipFile(second, "a") as archive:
            archive.comment = b"A"
        before = second.stat()
        old = self.fingerprint(first, second)

        with ZipFile(second, "a") as archive:
            archive.comment = b"B"
        os.utime(second, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(before.st_size, second.stat().st_size)
        with self.assertRaisesMessage(CommandError, "Run a new preflight"):
            self.confirm(old, first, second)
        self.assertFalse(self.organization.exists())

        renewed = self.fingerprint(first, second)
        self.assertNotEqual(old, renewed)
        self.confirm(renewed, second, first)
        for source in (first, second):
            slug = source.stem.lower().replace(" ", "-")
            manifest = load_manifest(self.organization / "document-templates" / slug / "manifest.yaml")
            self.assertEqual(manifest["source"]["sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
            self.assertEqual(manifest["source"]["path"], str(source))

    def test_confirmation_requires_same_batch_destination_and_current_catalog(self):
        first = self.document("Fable First.docx", "Fictional first form")
        second = self.document("Fable Second.docx", "Fictional second form")
        reviewed = self.fingerprint(first, second)
        with self.assertRaisesMessage(CommandError, "Run a new preflight"):
            self.confirm(reviewed, first)
        other = self.root / "other-office"
        with self.settings(ORGANIZATION_CONTENT_LIBRARY_DIR=other):
            with self.assertRaisesMessage(CommandError, "Run a new preflight"):
                self.confirm(reviewed, first, second)
        self.assertFalse(other.exists())

        DocumentTemplate.objects.create(title="Fable Second", slug="fable-second")
        with self.assertRaisesMessage(CommandError, "Resolve the reported findings"):
            self.confirm(reviewed, first, second)
        self.assertFalse(self.organization.exists())

    def test_converter_reads_only_confirmed_snapshot_if_original_is_replaced(self):
        source = self.document("Fable Slip.docx", "Fictional reviewed text")
        expected = hashlib.sha256(source.read_bytes()).hexdigest()
        reviewed = self.fingerprint(source)

        def replace_before_conversion(*args, **kwargs):
            self.document(source.name, "Fictional replacement text")
            return ingest_docx(*args, **kwargs)

        with patch("apps.templates_app.management.commands.confirm_document_templates.ingest_docx",
                   side_effect=replace_before_conversion):
            self.confirm(reviewed, source)
        package = self.organization / "document-templates" / "fable-slip"
        manifest = load_manifest(package / "manifest.yaml")
        self.assertEqual(manifest["source"]["sha256"], expected)
        self.assertNotEqual(expected, hashlib.sha256(source.read_bytes()).hexdigest())
        snippet = self.organization / manifest["blocks"][0]["docx"]
        for output in (package / "template.docx", snippet):
            text = "\n".join(p.text for p in Document(output).paragraphs)
            self.assertIn("Fictional reviewed text", text)
            self.assertNotIn("replacement", text)

    def test_second_conversion_failure_publishes_neither_item(self):
        first = self.document("Fable A.docx", "First fictional form")
        last = self.document("Fable Z.docx", "Last fictional form")
        reviewed = self.fingerprint(last, first)
        refinements = self.organization / "template-refinements"
        refinements.mkdir(parents=True)
        (refinements / "fable-z.yaml").write_text(
            "schema_version: 1\nslug: fable-z\nedits:\n"
            "  - find: missing original wording\n    replace: reviewed wording\n"
        )
        with patch("apps.templates_app.management.commands.confirm_document_templates.ingest_docx",
                   wraps=ingest_docx) as convert:
            with self.assertRaises(RefinementError):
                self.confirm(reviewed, last, first)
        self.assertEqual([call.kwargs["source_identity"] for call in convert.call_args_list], [first, last])
        self.assertEqual(list(self.organization.iterdir()), [refinements])
        self.assertFalse(DocumentTemplate.objects.filter(slug__in=["fable-a", "fable-z"]).exists())

    def test_two_publishers_and_indexer_share_the_boundary(self):
        reviewed = self.document("Fable Slip.docx", "Fictional first edition")
        other = self.document("Fable-Slip.docx", "Fictional later edition")
        fingerprint = self.fingerprint(reviewed)
        publishing, release = Event(), Event()
        replace = os.replace

        def pause_after_first_move(source, target):
            replace(source, target)
            if not publishing.is_set():
                publishing.set()
                self.assertTrue(release.wait(10))

        with ThreadPoolExecutor(1) as executor:
            with patch("apps.templates_app.publication.os.replace", side_effect=pause_after_first_move):
                writer = executor.submit(call_command, "ingest_document_templates", other, "--no-sync", stdout=StringIO())
                try:
                    self.assertTrue(publishing.wait(10))
                    with self.assertRaisesMessage(TemplatePublicationUnavailable, "busy"):
                        sync_prepared_templates(timeout=0)
                    # Release only when confirmation reaches the same inode lock.
                    acquire = publication._acquire

                    def finish_competing_publication(descriptor, timeout):
                        release.set()
                        acquire(descriptor, timeout)

                    with patch.object(publication, "_acquire", side_effect=finish_competing_publication) as lock:
                        with self.assertRaisesMessage(CommandError, "Resolve the reported findings"):
                            self.confirm(fingerprint, reviewed)
                        lock.assert_called()
                finally:
                    release.set()
                writer.result(timeout=10)
        self.assertEqual([r["status"] for r in sync_prepared_templates()], ["created"])
        self.assertIn("later edition", DocumentTemplate.objects.get(slug="fable-slip").blocks.get().body)

    def test_interrupted_revision_refuses_sync_and_resumes_without_inputs(self):
        source = self.document("Fable Slip.docx", "First fictional edition")
        call_command("ingest_document_templates", source, stdout=StringIO())
        template = DocumentTemplate.objects.get(slug="fable-slip")
        previous = template.source_checksum
        self.document(source.name, "Second fictional edition")
        replace = os.replace

        def stop_at_manifest(staged, live):
            if staged.name == "manifest.yaml":
                raise OSError("interrupted publication")
            replace(staged, live)

        with patch("apps.templates_app.publication.os.replace", side_effect=stop_at_manifest):
            with self.assertRaisesMessage(OSError, "interrupted"):
                call_command("ingest_document_templates", source, stdout=StringIO())
            with self.assertRaisesMessage(OSError, "interrupted"):
                call_command("ingest_document_templates", "--recover-only", stdout=StringIO())
        with self.assertRaisesMessage(TemplatePublicationUnavailable, "recover-only"):
            sync_prepared_templates(deactivate_missing=True)
        self.client.force_login(get_user_model().objects.create_user("fable-reader"))
        unavailable = self.client.get("/api/templates/", HTTP_ACCEPT_LANGUAGE="fr")
        self.assertEqual(unavailable.status_code, 503)
        self.assertIn("recover-only", unavailable.json()["error"])
        template.refresh_from_db()
        self.assertEqual(template.source_checksum, previous)
        self.assertIn("First fictional edition", template.blocks.get().body)

        source.unlink()  # Recovery needs only the committed stage.
        for _ in range(2):
            call_command("ingest_document_templates", "--recover-only", stdout=StringIO())
        self.assertEqual([r["status"] for r in sync_prepared_templates()], ["updated"])
        template.refresh_from_db()
        self.assertIn("Second fictional edition", template.blocks.get().body)
        self.assertEqual([r["status"] for r in sync_prepared_templates()], ["unchanged"])

    def test_recover_pending_edition_before_checking_next_claim(self):
        source = self.document("Fable Slip.docx", "Fictional confirmed edition")
        other = self.document("Fable-Slip.docx", "Fictional ordinary import")
        token = self.fingerprint(source)
        self.confirm(token, source)
        replace = os.replace

        def interrupt(staged, live):
            if staged.name == "manifest.yaml":
                raise OSError("interrupted before manifest")
            replace(staged, live)

        with patch("apps.templates_app.publication.os.replace", side_effect=interrupt):
            with self.assertRaisesMessage(OSError, "interrupted"):
                call_command("ingest_document_templates", other, "--no-sync", stdout=StringIO())
        with self.assertRaisesMessage(CommandError, "Resolve the reported findings"):
            self.confirm(token, source)
        self.assertEqual([r["status"] for r in sync_prepared_templates()], ["created"])
        template = DocumentTemplate.objects.get(slug="fable-slip")
        self.assertEqual(template.metadata["source"]["path"], str(other))
        self.assertIn("Fictional ordinary import", template.blocks.get().body)

    def test_same_input_repairs_missing_assets_and_preserves_new_locator_privately(self):
        source = self.document("Fable Slip.docx", "Fictional slip number [CASE NUMBER].")
        self.confirm(self.fingerprint(source), source)
        package = self.organization / "document-templates" / "fable-slip"
        manifest_path = package / "manifest.yaml"
        snippet = self.organization / load_manifest(manifest_path)["blocks"][0]["docx"]
        snippet.unlink()
        self.confirm(self.fingerprint(source), source)
        self.assertTrue(snippet.is_file())
        # Same approved bytes from a newly recorded location.
        folder = self.root / "fictional-intake-shelf"
        folder.mkdir()
        moved = source.rename(folder / source.name)
        self.confirm(self.fingerprint(moved), moved)
        metadata = load_manifest(manifest_path)
        self.assertEqual(metadata["source"]["path"], str(moved))

        self.assertEqual(self.client.get("/api/templates/").status_code, 401)
        user = get_user_model().objects.create_user("fable-reviewer")
        self.client.force_login(user)
        response = self.client.get("/api/templates/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(str(folder).encode(), response.content)
        public = next(row for row in response.json()["templates"] if row["slug"] == "fable-slip")
        template = DocumentTemplate.objects.get(pk=public["id"])
        self.assertEqual(template.metadata["source"]["path"], str(moved))
        self.assertEqual(public["metadata"]["source"]["sha256"], hashlib.sha256(moved.read_bytes()).hexdigest())
        matter = Matter.objects.create(external_id="FABLE", source_system="Manual", raw_payload={"created_by_user_id": user.id})
        session = DraftingSession.objects.create(
            matter=matter, template=template, mode="draft_from_template", template_data={"case_number": "FABLE-104"},
        )
        draft = DraftDocument.objects.create(session=session, template=template, title="Fictional slip")
        output = self.client.get(f"/api/drafts/{draft.id}/export/?saveToLegalServer=0")
        self.assertEqual(output.status_code, 200)
        self.assertIn("Fictional slip number FABLE-104.", [p.text for p in Document(BytesIO(output.content)).paragraphs])
        with ZipFile(BytesIO(output.content)) as archive:
            for name in archive.namelist():
                self.assertNotIn(str(folder).encode(), archive.read(name))
