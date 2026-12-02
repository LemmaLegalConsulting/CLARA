from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management.base import BaseCommand, CommandError

from apps.core.content_library import organization_content_library_dir
from apps.templates_app.ingestion import ingest_docx
from apps.templates_app.preflight import check_claims, read_inputs
from apps.templates_app.publication import finish_publication, provider_lock, stage_publication


class Command(BaseCommand):
    help = "Prepare the DOCX batch from a successful local preflight without syncing the catalog."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--fingerprint", required=True, help="Fingerprint from the reviewed preflight output.")
        parser.add_argument("files", nargs="+", type=Path, help="The same individual DOCX files reviewed in preflight.")

    def handle(self, *args, **options):
        root = organization_content_library_dir()
        with TemporaryDirectory() as scratch:
            inputs, current = read_inputs(options["files"], snapshot_dir=Path(scratch))
            if current != options["fingerprint"]:
                raise CommandError("Preflight fingerprint changed or invalid. Run a new preflight and review the batch.")
            # Preserve an absent destination on a rejected first import. Any
            # claim observed here is checked again under the publication lock.
            if not root.exists():
                findings = StringIO()
                try:
                    check_claims(inputs, findings)
                except CommandError:
                    self.stdout.write(findings.getvalue())
                    raise
            with provider_lock(root, create=True):
                finish_publication(root)
                check_claims(inputs, self.stdout)
                with stage_publication(root) as stage:
                    for item in sorted(inputs, key=lambda item: item.slug):
                        ingest_docx(
                            item.read_path, stage / "document-templates", stage / "docx-snippets",
                            source_identity=item.source, provider_root=root,
                        )
        self.stdout.write(f"Confirmed {len(inputs)} DOCX input(s). Packages prepared without catalog sync.")
