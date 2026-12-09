import hashlib
import shutil
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from docx import Document

from apps.templates_app.models import DocumentTemplate


class TemplatePreflightTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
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
