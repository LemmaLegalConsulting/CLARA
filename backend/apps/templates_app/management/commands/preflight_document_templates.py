from pathlib import Path

from django.core.management.base import BaseCommand

from apps.core.content_library import organization_content_library_dir
from apps.templates_app.preflight import check_claims, read_inputs
from apps.templates_app.publication import provider_lock, require_complete


class Command(BaseCommand):
    help = "Compare explicit DOCX inputs with each other and the local template catalog without importing."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("files", nargs="+", type=Path, help="Individual DOCX files for review.")

    def handle(self, *args, **options):
        root = organization_content_library_dir()
        inputs, fingerprint = read_inputs(options["files"])
        with provider_lock(root):
            require_complete(root)
            check_claims(inputs, self.stdout)
        self.stdout.write(f"Preflight fingerprint: {fingerprint}")
