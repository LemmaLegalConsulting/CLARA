from collections import defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection

from apps.core.content_library import content_paths
from apps.sources.library import load_manifest
from apps.templates_app.content_library import PREPARED_TEMPLATE_DIR
from apps.templates_app.ingestion import docx_template_slug, sha256_file
from apps.templates_app.models import DocumentTemplate


def source_digest(metadata):
    source = metadata.get("source") if isinstance(metadata, dict) else None
    return source.get("sha256") if isinstance(source, dict) else None


def indexed_templates(slugs):
    # Opening a missing SQLite database normally creates it, even for a SELECT.
    if connection.vendor == "sqlite" and not connection.is_in_memory_db():
        if not Path(connection.settings_dict["NAME"]).is_file():
            raise CommandError("Local SQLite catalog unavailable. Use an existing migrated catalog.")
    try:
        return DocumentTemplate.objects.filter(slug__in=slugs).only("slug", "metadata", "source_kind").in_bulk(
            field_name="slug"
        )
    except DatabaseError as exc:
        raise CommandError(f"Could not check the template catalog: {exc}") from exc


class Command(BaseCommand):
    help = "Compare explicit DOCX inputs with each other and the local template catalog without importing."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("files", nargs="+", type=Path, help="Individual DOCX files for review.")

    def handle(self, *args, **options):
        inputs = []
        digests_by_slug = defaultdict(set)
        for path in options["files"]:
            if not path.is_file() or path.suffix.lower() != ".docx":
                raise CommandError(f"Expected an individual DOCX file: {path}")
            try:
                digest = sha256_file(path)
            except OSError as exc:
                raise CommandError(f"Could not read {path}: {exc}") from exc
            slug = docx_template_slug(path)
            inputs.append((path, slug, digest))
            digests_by_slug[slug].add(digest)

        indexed = indexed_templates(digests_by_slug)
        first_by_digest = {}
        needs_review = False
        for path, slug, digest in inputs:
            self.stdout.write(f"{path}  slug={slug}  sha256={digest}")
            findings = []
            if digest in first_by_digest:
                findings.append(f"Duplicate batch input of {first_by_digest[digest]}")
            first_by_digest.setdefault(digest, path)
            if len(digests_by_slug[slug]) > 1:
                findings.append("Batch slug collision: different input bytes map to this slug")

            sources = {}
            for package in content_paths(PREPARED_TEMPLATE_DIR, slug):
                if package.exists():
                    manifest = load_manifest(package / "manifest.yaml")
                    sources[str(package)] = source_digest(manifest)
            template = indexed.get(slug)
            if template and template.source_kind == "database":
                findings.append("Catalog slug belongs to an admin-managed template")
            elif template:
                sources["indexed template"] = source_digest(template.metadata)

            for location, previous in sources.items():
                if not previous:
                    findings.append(f"Existing slug has no readable source digest: {location}")
                elif previous != digest:
                    findings.append(f"Existing slug has different source bytes: {location} sha256={previous}")
                else:
                    self.stdout.write(f"  Same source bytes: {location}")

            for finding in findings:
                self.stdout.write(f"  {finding}")
            if findings:
                needs_review = True

        if needs_review:
            raise CommandError("Resolve the reported findings before import.")
        self.stdout.write("No digest or slug conflicts found.")
