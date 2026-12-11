# Repeatable development updates

Use `scripts/redeploy_containerapp.py` from an approved Azure CLI session to update
an existing single-container development app. It does not recreate infrastructure,
initialize the database, seed users or content, rotate secrets, or enable writeback.
Private target configuration and reports stay outside version control.

Build an explicitly reviewed Git commit using a clean `git archive` build context
and the existing Dockerfile in Azure Container Registry. Do not build the working
directory: it may contain credentials, private content or unrelated changes. Resolve
the resulting image to its immutable `registry/repository@sha256:...` digest. Never
use `latest` as the release input. The existing main-branch deployment workflow may
target another deployment; this tool does not repoint it or grant CI access.

The private JSON configuration contains `environment` (`dev`), `tenant_id`,
`subscription_id`, `resource_group`, `app_name`, `registry_name`, `image_repository`,
`release_job_name`, `expected_database`, `expected_legalserver_url`,
`prompt_catalog_dir`, `required_secret_env` (environment variable names whose
values must be Key Vault references), and `required_storage_names`.

```sh
python3 scripts/redeploy_containerapp.py --config /private/dev-target.json \
  --image REGISTRY.azurecr.io/REPOSITORY@sha256:DIGEST \
  --report /private/release.json
# After reviewing the plan, repeat with --apply.
```

The plan validates the Azure tenant/subscription, dev database and LegalServer
endpoint, persistent mounts, prompt catalog and managed-identity Key Vault refs.
All LegalServer write/default-save flags must already be false. It refuses unsafe
configuration rather than silently repairing it during a release.

Applying creates/updates a manual release job using the candidate image and the
existing app identity/storage configuration. Only Django/database secret refs are
copied to that job. Its default command is `manage.py migrate --check`: missing
migrations stop the release before the web image changes. Content ingestion and
first-time initialization never run. Explicit reviewed schema changes use
`--migrate --backup-reference REFERENCE` after a verified database/file checkpoint
and compatible rollback plan. A reference records that checkpoint; it does not
create or independently verify the backup.

The web update changes only the image and revision suffix. A before/after
fingerprint checks configuration, environment, secret refs, identity, mounts,
resources, probes, scale, ingress and domains. The exact new revision must become
ready and return HTTP 200 from `/healthz` and `/readyz`. The report records the old
image/revision for deliberate rollback. A changed database schema may require a
database restore or corrective migration; rolling back an image alone is not a
general rollback procedure. Run one release at a time.

Afterwards, verify the existing signed-in session, a saved synthetic draft and file
checksums through the application. Prompt catalog/content updates are separate,
reviewed publish steps: image replacement deliberately preserves those files.
Keep automatic managed database backups; take file checkpoints before significant
changes. Credential backup files must be refreshed deliberately after rotations.
