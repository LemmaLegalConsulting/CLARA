from django.test import TestCase

from apps.templates_app.models import DocumentTemplate
from apps.templates_app.seed import seed_templates


class StarterSignatureTests(TestCase):
    def setUp(self):
        seed_templates()
        self.template = DocumentTemplate.objects.get(slug="motion-continuance-cleveland")
        self.signature = self.template.blocks.get(key="motion-signature")
        self.corrected = self.signature.body
        self.legacy = self.corrected.replace("{{ advocate_name_and_bar }}", "{{ advocate_name }}")

    def test_untouched_legacy_signature_adopts_the_bar_variable(self):
        self.signature.body = self.legacy
        self.signature.save()
        seed_templates()
        self.signature.refresh_from_db()
        self.assertEqual(self.signature.body, self.corrected)
        self.assertIn("{{ advocate_name_and_bar }}", self.signature.body)
        seed_templates()
        self.signature.refresh_from_db()
        self.assertEqual(self.signature.body, self.corrected)

    def test_edited_signature_is_preserved(self):
        edited = "Reviewed wording\n" + self.legacy
        self.signature.body = edited
        self.signature.save()
        seed_templates()
        self.signature.refresh_from_db()
        self.assertEqual(self.signature.body, edited)

    def test_template_marked_locally_edited_is_preserved(self):
        self.template.metadata = {"is_locally_edited": True}
        self.template.save()
        self.signature.body = self.legacy
        self.signature.save()
        seed_templates()
        self.signature.refresh_from_db()
        self.assertEqual(self.signature.body, self.legacy)
