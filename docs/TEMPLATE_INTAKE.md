# Local intake of clinic templates and court forms

Use a separate local catalog for the review. The maintained-template importer takes files selected by an operator. It infers the package slug from the filename and ordinarily indexes every package it finds. It has no per-file permission record. A directory import recursively collects DOCX and XLSX files and can silently omit other formats. Supply individual reviewed files.

## Decide which files can enter

1. Have the supplying office confirm who can open the named folder. Record the site, library and folder as a lead. A successful sign-in establishes access for that account only. Ask the content owner for a file-by-file decision on finality, blank reusable content and permitted audience/use.
2. Keep a private intake sheet with one row per candidate edition. Record the owner, source locator, remote item ID and version/eTag when available, original filename, modified time, review/import dates, approval evidence and scope, intended catalog and stable slug. For court forms include issuing court, form number, revision date and official source. Verify that edition and whether the court requires its supplied format. Leave unknown values pending.
3. An authorized custodian supplies only an approved blank master for local preparation. Check the whole file, including sample answers, comments, tracked changes, hidden text, properties, embedded objects, headers and footers. If cleaning is needed, have the owner supply and approve the cleaned edition. Record SHA-256 of the exact approved bytes. A substantive revision or different hash needs its own decision.
4. Compare that digest against other cleared inputs and the source digest of existing packages (`manifest.source.sha256`). The database's `DocumentTemplate.source_checksum` is the **manifest** digest. Check the normalized filename slug against the candidate batch, all provider manifests and admin-owned catalog rows. The organization provider takes precedence over published and public providers. Treat a matching slug with different bytes as a possible revision or collision and resolve its identity before writing.

| Disposition | Decision | Local action |
| --- | --- | --- |
| Draft / pending | Owner is revising it, the item or access is unconfirmed, or approval for this edition/use is missing | Record the reason and owner. Hold outside every provider. |
| Final approved | Cleared blank edition, supported for its intended use, with a resolved catalog identity | Prepare one named input in an isolated provider. Review the output before indexing. |
| Duplicate | Exact bytes of a previously cleared item for the same use, even under a different filename | Cross-reference the canonical row and digest. Preserve each source locator and its own permission decision. |
| Unsupported | The intended workflow cannot preserve or use this format, or validation fails | Record the format and reason. Request an approved supported master or keep the official form as a reference link. |

Run `manage.py preflight_document_templates FILE.docx [FILE.docx ...]` against a migrated local catalog. It prints each input's exact SHA-256 and converter slug, checks the named inputs for copies and conflicting slugs, then checks each configured provider's package at that slug and the indexed template. Identical source bytes at an existing slug are reported. A batch duplicate, conflicting bytes, an admin-owned slug or missing source provenance requires review and gives a nonzero exit. The command only reads. Its scope is file identity and slug occupancy. The operator still verifies approval, DOCX validity, visual fidelity and any match to an older package under another slug. On success, keep the printed **Preflight fingerprint** with the reviewed report.

### Confirm the reviewed DOCX batch

In the same isolated local catalog, run `manage.py confirm_document_templates --fingerprint REVIEWED_FINGERPRINT FILE.docx [FILE.docx ...]`. Supply the value from the earlier preflight. The command copies the named inputs to a temporary directory, repeats the slug and catalog checks, and compares the batch fingerprint before preparing any package. Every conversion read uses the checked copy. Each manifest retains the original source path and the digest of the bytes actually converted. The command prepares packages and snippets for inspection without syncing the index.

The fingerprint covers the resolved source paths, slugs, SHA-256 of each file and the resolved organization provider path. File order can change. Changing a file, adding or dropping an input, or switching destinations requires a new preflight and review. A current catalog conflict requires resolution even if the input fingerprint still matches. The fingerprint carries no owner approval, expiration or replacement permission. Keep the review report local because it contains filenames, paths and digests.

### Publication and recovery on a local filesystem

Confirmation, ordinary file and directory imports (including `--no-sync`), and prepared-template indexing take an advisory lock on the organization provider directory. All participants must see the same directory inode on a POSIX filesystem supporting `flock` and atomic same-filesystem renames. Keep that mount in place throughout the operation. Confirmation checks current claims under the lock, then stages the entire reviewed batch in slug order. The ordinary importer can deliberately replace an edition. Both commands read each DOCX from a private copy and preserve its original locator.

A conversion failure leaves the live files as they were. The rename of the finished staging tree to `.template-import-pending` commits the decision to publish. Under the lock the writer installs each file by rename, with manifests last. An interrupted installation retains the remaining files in that directory. Indexing refuses the pending edition. A template-list request also holds the lock while it reads block assets and returns HTTP 503 with recovery or retry guidance if publication is incomplete or the catalog stays busy.

1. After a stopped writer, run `manage.py ingest_document_templates --recover-only` against the same provider. This completes the committed batch without the input documents or a database update. Resolve a filesystem error and repeat the command if necessary. Use an account with access to the private pending directory and keep it intact until recovery finishes.
2. Inspect the full DOCX and the snippets named in its manifest. Run `manage.py sync_content_library` when ready to index. Catalog changes commit in a separate database transaction. A repeat sync should report the prepared templates unchanged through `sync_prepared_templates()`.
3. A process killed before the commit rename can leave a private `.template-import-stage-*` directory. An operator may remove that abandoned scratch directory with all writers stopped. The next ordinary or confirmed import also finishes a pending publication before staging new output.

Keep using a disposable provider and catalog for review. Exports outside the template-list request read stable filenames without pinning an edition. Quiesce those readers when switching a served provider. Admin edits, manual copies, changes to other providers, and spec builders run outside this import lock. Only files emitted by conversion are replaced. An older unreferenced snippet can remain beside the current ones. Keep backups for rollback and power loss. The recovery guarantee covers process interruption on the same filesystem.

Original paths and digests remain in the operator's report, local manifest and database. Newly serialized content-library templates expose edition digests and conversion information. The original and refinement locators are omitted from that response. A draft plan saved by an earlier version can still contain an older serialized template. A supplied Word file can also carry its own metadata or links. Keep the intake and package directories private.

**Choose the destination by use.**

- A maintained pleading or editable DOCX court form goes through `backend/apps/templates_app/management/commands/ingest_document_templates.py`. Its converter in `ingestion.py` writes `document-templates/<slug>/{manifest.yaml,template.docx}` and `docx-snippets/<slug>/blocks/*.docx`. Keep original wording, layout and blanks. Render with fictional answers and compare the form to its approved master, including choices, tables, page breaks and signatures. Hold it if controls, layout or court acceptance cannot be confirmed.
- A client advice letter belongs in the section catalog. The command `ingest_advice_letters APPROVED_BUNDLE --no-sync` expects the maintained `Model Letter.docx`, `Letter Sub-Sections/` and catalog spreadsheet. Use a complete approved bundle in a scratch organization provider. Inspect `advice-letters/catalog.yaml`, section documents and any accepted tracked changes. After review, `apps.templates_app.advice_letter_library.sync_advice_letters()` updates the local index and preserves locally edited sections. A partial catalog can deactivate missing rows. If a standalone letter needs editorial mapping, hold it for the working group. Flagged indexed sections can already be offered to advocates.
- PDF court forms (fillable, flat or scanned), legacy Word files and images have no fillable-template import path here. A PDF approved separately for **research reference** can go through Django admin → Sources → Managed sources, or `manage_content_source import SLUG FILE --kind other --title TITLE --label EDITION --source-locator LOCATOR`, in the disposable environment below. Review the validated version. Scans without readable text fail validation. This path indexes extracted text and does not preserve form fields for filling. Its versions, identical-upload detection, publish, retire and rollback belong to `backend/apps/sources/publication.py`. The SharePoint source command binds a managed source to one approved drive item. A folder URL cannot supply that binding.

**Review and version boundaries.** `backend/apps/templates_app/content_library.py` validates package assets and syncs a `DocumentTemplate` and its `TemplateBlock` rows by slug. Django admin exposes these rows and blocks. Sync reports conflicts with admin-owned slugs. A changed content-library package updates the same rows. Save the approved original, refinements, package and snippets together in authorized versioned storage, with their digests and approval record, before replacing an edition. Restore that set and re-sync to return to an earlier edition. The DOCX converter skips an unchanged source when its locator, converter, refinements and output checksums match. A legacy manifest without the full DOCX digest is regenerated on the next import. `--no-sync` still writes files, and `signals.py` can sync on the next request or migration. Keep scratch outputs outside any running application's provider roots.

[Issue #67](https://github.com/LemmaLegalConsulting/CLARA/issues/67) covers the summary-judgment and dismissal templates. The two motions and their two replies already have public starter specs in `content/filing-templates/` and packages in `content/document-templates/`. Compare incoming candidates before reusing a slug. [Issue #68](https://github.com/LemmaLegalConsulting/CLARA/issues/68) covers the non-AI Fill template workflow. Its case uploads have a separate prepared-DOCX review, a `reviewed_for_sharing` admin publish action, withdrawal and per-session snapshots. That review does not authorize importing a maintained master. See [Fill template](../backend/apps/drafting/TEMPLATE_FILL.md) and [managed-source versioning](CONTENT_MAINTENANCE.md).

## Rehearse in a disposable catalog

Run the blocks in order from the repository root, in one Bash session with the repository requirements installed. Set `PY` to the virtualenv's absolute Python path if it lives elsewhere. The exercise uses fictional documents and a local database with the ordinary migration seeds. The temporary settings direct the database, media, document store and all three content providers to a fresh local directory.

```bash
set -eu
PY=${PY:-"$PWD/.venv/bin/python"}
export INTAKE=$(mktemp -d)
export PYTHONPATH="$INTAKE:$PWD/backend" DJANGO_SETTINGS_MODULE=intake_settings
export POSTGRES_HOST='' DOCUMENT_STORAGE_BACKEND=filesystem AI_DRAFTING_ENABLED=false
cat > "$INTAKE/intake_settings.py" <<'PYTHON'
from config.settings import *

scratch = Path(__file__).parent
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": scratch / "catalog.sqlite3"}}
CONTENT_LIBRARY_DIR = scratch / "public"
PUBLISHED_CONTENT_LIBRARY_DIR = scratch / "published"
ORGANIZATION_CONTENT_LIBRARY_DIR = scratch / "organization"
DOCUMENT_STORAGE_ROOT = scratch / "store"
MEDIA_ROOT = scratch / "media"
PYTHON
manage() { "$PY" backend/manage.py "$@"; }
manage migrate --noinput --verbosity 0
```

The fictional owner cleared the clinic motion and the editable court slip. The motion copy has the same permitted use. A second edition of the motion is still in review.

```bash
"$PY" - <<'PYTHON'
import os
from pathlib import Path
from shutil import copyfile
from docx import Document

inbox = Path(os.environ["INTAKE"]) / "inbox"
(inbox / "working").mkdir(parents=True)
for name, line in [
    ("Fable Clinic Motion", "Fictional clinic exercise for [DEFENDANT]."),
    ("Fable Court Slip", "Fictional court exercise. Case No. [CASE NUMBER]"),
    ("working/Fable Clinic Motion", "Fictional working revision. Still under review."),
]:
    doc = Document()
    doc.add_paragraph(line)
    doc.save(inbox / (name + ".docx"))
copyfile(inbox / "Fable Clinic Motion.docx", inbox / "Volunteer copy.docx")
PYTHON
inbox="$INTAKE/inbox"
# The mixed batch should report the copy and the conflicting motion editions.
if manage preflight_document_templates "$inbox"/*.docx "$inbox/working/"*.docx; then exit 1; fi
manage preflight_document_templates "$inbox/Fable Clinic Motion.docx" "$inbox/Fable Court Slip.docx"
# Review the report above and enter its fingerprint.
read -r -p "Reviewed preflight fingerprint: " reviewed
manage confirm_document_templates --fingerprint "$reviewed" "$inbox/Fable Clinic Motion.docx" "$inbox/Fable Court Slip.docx"
```

Inspect the isolated package and render both forms with fictional values. Exercise the index and a repeat import. Only the two approved slugs should enter the content-library index.

```bash
"$PY" - <<'PYTHON'
import os
from pathlib import Path
import django

django.setup()
from docx import Document
from apps.exporting.services import _render_docx_template
from apps.templates_app.content_library import iter_manifests, load_manifest, sync_prepared_templates
from apps.templates_app.ingestion import sha256_file
from apps.templates_app.models import DocumentTemplate

scratch = Path(os.environ["INTAKE"])
expected = {"fable-clinic-motion": "Fable Tenant", "fable-court-slip": "FABLE-001"}
assert not DocumentTemplate.objects.filter(source_kind="content_library").exists()
assert {p.parent.name for p in iter_manifests()} == set(expected)
for path in iter_manifests():
    manifest, _ = load_manifest(path)
    source = scratch / "inbox" / (manifest["title"] + ".docx")
    assert manifest["source"]["sha256"] == sha256_file(source)
    context = {"defendant": "Fable Tenant", "case_number": "FABLE-001",
               "blocks": {b["key"]: {"revision": ""} for b in manifest["blocks"]}}
    output = scratch / (manifest["slug"] + ".docx")
    _render_docx_template(path.parent / manifest["render"]["docx"], context, output)
    body = " ".join(p.text for p in Document(output).paragraphs)
    assert expected[manifest["slug"]] in body and "Fictional" in body and "{{" not in body, body
assert {r["status"] for r in sync_prepared_templates()} == {"created"}
PYTHON
manage confirm_document_templates --fingerprint "$reviewed" "$inbox/Fable Clinic Motion.docx" "$inbox/Fable Court Slip.docx"
manage shell -c 'from apps.templates_app.content_library import sync_prepared_templates; rows = sync_prepared_templates(); assert len(rows) == 2 and all(r["status"] == "unchanged" for r in rows)'
```

For a subsequent approved revision, rehearse against a **copy** of the prior isolated provider and database. Review the rendered changes and the sync result (`updated` for the same library slug). Retain the prior set for rollback. The intake sheet records the disposition for every item, including files deliberately omitted from the command.

To exercise a revision locally, the fictional court has approved a second edition of its slip. The working clinic motion is still on hold. This subshell keeps the first catalog available for comparison.

```bash
(
first="$INTAKE"
export INTAKE=$(mktemp -d)
cp -a "$first/intake_settings.py" "$first/catalog.sqlite3" "$first/organization" "$INTAKE/"
export PYTHONPATH="$INTAKE:$PWD/backend"
"$PY" - <<'PYTHON'
import os
from pathlib import Path
from docx import Document

source = Path(os.environ["INTAKE"]) / "Fable Court Slip.docx"
doc = Document()
doc.add_paragraph("Fictional court exercise, second edition. Case No. [CASE NUMBER]")
doc.save(source)
PYTHON
# This separate replacement rehearsal exercises the ordinary importer.
# A conflicting replacement cannot pass guarded confirmation.
if manage preflight_document_templates "$INTAKE/Fable Court Slip.docx"; then exit 1; fi
manage ingest_document_templates --no-sync "$INTAKE/Fable Court Slip.docx"
"$PY" - <<'PYTHON'
import os
from pathlib import Path
import django

django.setup()
from apps.templates_app.content_library import sync_prepared_templates
from apps.templates_app.ingestion import sha256_file
from apps.templates_app.models import DocumentTemplate

slip = DocumentTemplate.objects.get(slug="fable-court-slip")
old_hash = slip.metadata["source"]["sha256"]
assert {r["slug"]: r["status"] for r in sync_prepared_templates()} == {
    "fable-court-slip": "updated", "fable-clinic-motion": "unchanged"}
slip.refresh_from_db()
new_hash = sha256_file(Path(os.environ["INTAKE"]) / "Fable Court Slip.docx")
assert slip.metadata["source"]["sha256"] == new_hash != old_hash
assert "second edition" in slip.blocks.get().body
PYTHON
)
```

## Regression checks

Run these from `backend/` using the repository virtualenv. The fixtures generate fictional DOCX files.

```bash
../.venv/bin/python manage.py test apps.templates_app.test_preflight apps.templates_app.test_refinements.RefinedIngestionTests apps.templates_app.tests.TemplateIngestionTests
```

The publication regressions exercise an overlapping ordinary import and guarded confirmation, interrupted installation and repeated recovery, a second-item conversion failure, and repair of a missing snippet. The HTTP regression checks the authenticated template list, the retained database locator and the rendered DOCX download.
