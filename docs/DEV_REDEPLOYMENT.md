# Repeatable development updates

Use `scripts/redeploy_containerapp.py` from an approved Azure CLI session to update
an existing single-container development app. It does not recreate infrastructure,
initialize the database, seed users or content, rotate secrets, or enable writeback.
Private target configuration and reports stay outside version control.

Choose an explicitly reviewed Git commit. The tool's `--commit` mode builds a clean
`git archive` context with the existing Dockerfile in Azure Container Registry and
resolves the result to an immutable `registry/repository@sha256:...` digest. It never
builds the working directory, which may contain credentials, private content or
unrelated changes. Alternatively, provide an already reviewed immutable image with
`--image`. Never use `latest` as the release input. The existing main-branch deployment workflow may
target another deployment; this tool does not repoint it or grant CI access.

The private JSON configuration contains `environment` (`dev`), `tenant_id`,
`subscription_id`, `resource_group`, `app_name`, `registry_name`, `image_repository`,
`release_job_name`, `expected_database`, `expected_legalserver_url`,
`prompt_catalog_dir`, `required_secret_env` (environment variable names whose
values must be Key Vault references using an already assigned user-managed
identity), and `required_storage_names`. Optional `expected_mount_paths` maps
volume names to their approved container mount paths. The user-managed identity
already needs registry pull and Key Vault read access; this tool grants no roles.

```sh
python3 scripts/redeploy_containerapp.py --config /private/dev-target.json \
  --image REGISTRY.azurecr.io/REPOSITORY@sha256:DIGEST \
  --report /private/release.json
# After reviewing the plan, repeat with --apply.

# Or build and release an explicit full commit available in this source checkout:
python3 scripts/redeploy_containerapp.py --config /private/dev-target.json \
  --commit FULL_40_CHARACTER_REVIEWED_SHA --source /path/to/source-checkout \
  --report /private/release.json
# This is read-only. Repeat with --apply to build in ACR and then run the release.
```

The checkout must already contain that exact commit. Fetch it explicitly if needed;
the release tool never switches branches, pulls a moving branch, or initializes
private submodules. Only files from the reviewed commit enter the ACR build context.
It rejects tracked runtime/private paths and non-example `.env` files. An untracked
credential file or an uncommitted edit is excluded even if it exists in the checkout.
Source release tags use `dev-<full commit>`; release reports record the resolved
digest because a later build of the same source can resolve different dependency
versions. Do not confuse pinned source with a byte-identical rebuild.

The plan validates the Azure tenant/subscription, dev database and LegalServer
endpoint, actual persistent mounts, prompt catalog and managed-identity Key Vault refs.
All LegalServer write/default-save flags must already be false. It refuses unsafe
configuration rather than silently repairing it during a release. Inline credential
values and duplicate environment names are rejected. Single-revision mode with all
ingress traffic following the latest revision is required, so a ready candidate
cannot be mistaken for a release still routing traffic to an old revision.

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
general rollback procedure. Run one release at a time. Job-execution checks and a
fresh app comparison detect common overlap, but this command does not provide a
cross-session deployment lock or an atomic Azure compare-and-swap transaction.
Use a serialized operator session or a serialized CI environment.

Azure can return an unchanged secret-reference environment entry with an added
`value: ""` or `value: null` after an image-only update. The fingerprint treats
those representations as equivalent only when that entry has a nonempty
`secretRef`. Empty literal environment values remain significant, changing the
secret reference is detected, and any nonempty inline value alongside a secret
reference is rejected. No scale defaults or other configuration values are
normalized away.

Checkpoints are written atomically with restrictive permissions on Unix and contain
configuration fingerprints and rollback references rather than raw app settings or
credentials. A stopped run records the last stage. If a CLI request times out,
inspect the actual job/revision and checkpoint before retrying: Azure may have
accepted the operation. If a migration job has started, database schema changes may
already exist even when the web image has not rolled. Reports can be used from
Windows, but production operator commands are intended for the approved Linux
Cloud Shell/Python 3.12+ environment; do not repoint a differently signed-in local
Azure CLI at the subscription.

Afterwards, verify the existing signed-in session, a saved synthetic draft and file
checksums through the application. Prompt catalog/content updates are separate,
reviewed publish steps: image replacement deliberately preserves those files.
Keep automatic managed database backups; take file checkpoints before significant
changes. Credential backup files must be refreshed deliberately after rotations.

The bootstrap response reports `legalserverSave.writesEnabled` separately from
the checkbox defaults. A read-only server keeps saving unavailable even if a
default is on; the UI applies this policy before loading case lists. Drafting
session checkpoints also save the session's author details, including when those
are the only edits, so a newly generated signature uses the reviewed profile.


## GitHub Actions on release branches

Use a protected `cle-dev` environment restricted to a reviewed release branch.
Set environment variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and
`AZURE_SUBSCRIPTION_ID` for the federated deployment identity and the environment
secret `CLE_DEV_TARGET_JSON` to the private target configuration described above.
The workflow sets `existing_release_job_only` to true so it can use a scoped
job assignment without listing or creating jobs.

On a `feature-cle-release-*` branch a regular push runs verification only.
Start a commit title with `[cle-dev preflight] ` followed by a description to
check Azure sign-in, registry and job visibility, and the app configuration.
Use `[cle-dev deploy] ` for an explicitly reviewed image update. Approve the
exact commit in the environment review after verification. A push never
applies pending migrations. Manual dispatch, once registered on the default
branch, defaults to preflight. Select deploy and supply a verified backup
reference only for reviewed migrations. Check the job summary for the
commit and revisions. Keep the private rollback report in the operator checkpoint.
