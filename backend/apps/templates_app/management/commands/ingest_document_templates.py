from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.core.content_library import organization_content_library_dir
from apps.templates_app.content_library import sync_prepared_templates
from apps.templates_app.ingestion import ingest_directory, ingest_docx
from apps.templates_app.publication import finish_publication, provider_lock, stage_publication
from apps.templates_app.spreadsheets import ingest_xlsx


class Command(BaseCommand):
    help = "Convert original DOCX and XLSX files into formatting-preserving Jinja2 template packages."

    def add_arguments(self, parser):
        parser.add_argument(
            "paths",
            nargs="*",
            help="DOCX/XLSX files or directories; defaults to ORGANIZATION_CONTENT_LIBRARY_DIR/original_templates.",
        )
        parser.add_argument("--recover-only", action="store_true", help="Finish a pending publication without converting or indexing.")
        parser.add_argument("--force", action="store_true", help="Regenerate packages even when the source checksum is unchanged.")
        parser.add_argument("--no-sync", action="store_true", help="Do not update the database index after conversion.")

    def handle(self, *args, **options):
        content_root = organization_content_library_dir()
        if options["recover_only"]:
            if options["paths"] or options["force"]:
                raise CommandError("--recover-only accepts no input paths or --force.")
            with provider_lock(content_root):
                finish_publication(content_root)
            self.stdout.write("No template publication remains pending. Catalog sync is separate.")
            return
        with provider_lock(content_root, create=True):
            finish_publication(content_root)
            with stage_publication(content_root) as stage:
                manifests = self.prepare(options, content_root, stage)
        if not options["no_sync"]:
            sync_prepared_templates()
        self.stdout.write(self.style.SUCCESS(f"Prepared {len({path.parent.name for path in manifests})} template package(s)."))

    def prepare(self, options, content_root, stage):
        prepared_root = stage / "document-templates"
        snippets_root = stage / "docx-snippets"
        conversion = {"force": options["force"], "provider_root": content_root}
        requested = [Path(value) for value in options["paths"]] or [content_root / "original_templates"]
        manifests = []
        for path in requested:
            if not path.is_absolute():
                path = Path.cwd() / path
            if not path.exists():
                raise CommandError(f"Input does not exist: {path}")
            if path.is_dir():
                manifests.extend(ingest_directory(path, prepared_root, snippets_root, **conversion))
            elif path.suffix.lower() == ".docx":
                manifests.append(ingest_docx(path, prepared_root, snippets_root, **conversion))
            elif path.suffix.lower() == ".xlsx":
                manifests.append(ingest_xlsx(path, prepared_root, **conversion))
            else:
                self.stderr.write(f"Skipping unsupported template source: {path}")

        return manifests
