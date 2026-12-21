import hashlib
import json
import shutil
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from django.core.management.base import CommandError
from django.db import DatabaseError, connection

from apps.core.content_library import content_paths, organization_content_library_dir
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


@dataclass(frozen=True)
class PreflightInput:
    source: Path
    read_path: Path
    slug: str
    digest: str


def read_inputs(files, *, snapshot_dir=None):
    inputs = []
    for index, path in enumerate(files):
        if not path.is_file() or path.suffix.lower() != ".docx":
            raise CommandError(f"Expected an individual DOCX file: {path}")
        try:
            source = path.resolve(strict=True)
            read_path = source
            if snapshot_dir is not None:
                read_path = snapshot_dir / f"{index}.docx"
                shutil.copyfile(source, read_path)
            digest = sha256_file(read_path)
        except OSError as exc:
            raise CommandError(f"Could not read {path}: {exc}") from exc
        slug = docx_template_slug(source)
        inputs.append(PreflightInput(source, read_path, slug, digest))

    # Canonical ordering lets the operator supply the same batch in any order.
    identity = {
        "version": 1,
        "destination": str(organization_content_library_dir().resolve()),
        "inputs": sorted((str(item.source), item.slug, item.digest) for item in inputs),
    }
    encoded = json.dumps(identity, separators=(",", ":")).encode("ascii")
    return inputs, hashlib.sha256(encoded).hexdigest()


def check_claims(inputs, stdout):
    digests_by_slug = defaultdict(set)
    for item in inputs:
        digests_by_slug[item.slug].add(item.digest)
    indexed = indexed_templates(digests_by_slug)
    first_by_digest = {}
    needs_review = False
    for item in inputs:
        path, slug, digest = item.source, item.slug, item.digest
        stdout.write(f"{path}  slug={slug}  sha256={digest}")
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
        if template and template.source_kind != "content_library":
            findings.append("Catalog slug belongs to an admin-managed template")
        elif template:
            sources["indexed template"] = source_digest(template.metadata)

        for location, previous in sources.items():
            if not previous:
                findings.append(f"Existing slug has no readable source digest: {location}")
            elif previous != digest:
                findings.append(f"Existing slug has different source bytes: {location} sha256={previous}")
            else:
                stdout.write(f"  Same source bytes: {location}")

        for finding in findings:
            stdout.write(f"  {finding}")
        if findings:
            needs_review = True

    if needs_review:
        raise CommandError("Resolve the reported findings and run a new preflight before import.")
    stdout.write("No digest or slug conflicts found.")
