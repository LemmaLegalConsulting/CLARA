# LegalServer cutover readiness

Use this procedure for the future switch of the existing main application
from a test site to a live site. The development application remains on demo.
Keep both applications read-only during testing. Ordinary image releases and
changes to a provisioning CSV never constitute approval to switch.

`preflight_legalserver_cutover` reads the active Django configuration and
PostgreSQL database. It makes no LegalServer requests, changes no data and
prints a JSON status with blocker codes. A nonzero exit stops the procedure.
Passing this check does **not** rotate a token, freeze traffic, verify remote
permissions or authorize a switch. The Azure switch and a full rollback
rehearsal still require separate operator work and approval.

## Before the maintenance window

1. Record the reviewed release SHA and immutable image digest, app and worker
   revisions, current database and storage paths, vault secret **version IDs**,
   rollback owner, rollback deadline and approved target in the private change
   record. Keep credentials out of arguments, logs, CSV files and GitHub. Test
   restore into an isolated environment using synthetic records.
2. Obtain separate demo and live API users and tokens. Have the site owner
   confirm the live account, authorized matter and user reads, document reads,
   site-specific document and case-note types and the two creation permissions.
   Exclude blanket case access and matter updates. Pick a synthetic authorized
   user, a denied user and a designated test matter. Verify the identity of
   each endpoint and account using the site's approved read-only procedure.
3. Keep the existing public host, Microsoft registration, AI service, content
   sources, managed identities and storage service. Allocate a **new database**
   and restricted database user on the existing server. Allocate empty private
   storage paths or shares for case files, uploads, caches and derived content.
   Do not connect the target to demo files, sessions, queues or cache keys.
   Only reviewed reference content can be shared.
4. Prepare a separate secret name and pinned version in Key Vault for the live
   token. Use secure entry and record the version only. Never replace a secret
   still used by dev. If a demo token is shared, give dev an independent demo
   credential and verify its reads before retiring the shared credential.

## Freeze and check

Stop new sessions and task producers. Drain or cancel jobs and retries,
including external schedulers and old workers. Verify that no replica can
resume a queued delivery. Snapshot the database and relevant file shares
and verify recovery before proceeding. Use the reviewed image in a private
operator session with the effective configuration of each target. Avoid
rerunning provisioning or content bootstrap.

Set `LEGALSERVER_ALLOW_WRITES`, `LEGALSERVER_SAVE_DOCUMENTS_DEFAULT`,
`LEGALSERVER_SAVE_RESEARCH_DEFAULT` and `LEGALSERVER_SAVE_TRIAGE_DEFAULT`
explicitly to `false`. Select `LEGALSERVER_WRITE_SCOPE=documents_and_notes`
for both checks. Keep `ENABLE_DEMO_MATTERS=false`. Require a site-specific
PAT, no username/password fallback and the stock
read and creation paths. Review and remove or disable all source overrides
on demo. Do not import any LegalServer source configuration into live.

Demo may continue using `LEGALSERVER_API_TOKEN`. For live, remove that
setting, set `LEGALSERVER_REQUIRE_SITE_SECRET=true` independently on the
app and every job, and inject `LEGALSERVER_SITE_SECRET` from the new pinned vault
version. Use a JSON object with exactly three string fields. Set `origin`
to the approved HTTPS origin without a trailing slash, `database` to the
fresh PostgreSQL name and `token` to its dedicated PAT. Enter this object
only through a secure vault form. The bound client ignores database overrides
and refuses a changed URL, a different database, fallback credentials,
redirects or a different write scope. Requiring the binding keeps the client
disabled if a secret is missing. A binding cannot prove the PAT belongs
to the intended remote account. Verify that separately.

Supply the approved HTTPS origins and database names independently from the
runtime values being checked. Run this in the frozen demo environment.

```sh
python backend/manage.py preflight_legalserver_cutover --phase demo \
  --expected-url "$DEMO_ORIGIN" --expected-database "$DEMO_DB"
```

In the isolated live configuration, point only the preparation process at the
new database, file paths and site-specific token reference. Set the confirmed
`LEGALSERVER_DOCUMENT_TYPE` and `LEGALSERVER_CASE_NOTE_TYPE`. Run migrations
without importing a demo backup. Before creating any users or mappings, run
the live check.

```sh
python backend/manage.py migrate --noinput
python backend/manage.py preflight_legalserver_cutover --phase live \
  --expected-url "$LIVE_ORIGIN" --expected-database "$LIVE_DB" \
  --demo-url "$DEMO_ORIGIN" --demo-database "$DEMO_DB"
```

The live check requires different site and database names and rejects prior
users, mappings, sessions, matters, aliases, drafts, retrieved documents,
delivery history and other work records. Never reuse a case based on its
number or UUID alone. A populated target requires investigation. Do not
delete records just to make the check pass. Keep the successful pre-login
report since an initialized live system should fail the emptiness check.

## Future operator gates and rollback

1. Obtain explicit approval of the exact live origin, release digest, fresh
   database, files and credential version. Switch the main app and its relevant
   jobs together while access is frozen. Do not touch dev. Keep writes off.
   Stop old revisions and clear process caches. Verify effective settings,
   health, readiness, storage isolation and the correct remote API identity.
2. Recreate only approved mappings. Verify Microsoft sign-in on the same host.
   Test allowed and denied case and document reads, including a synthetic case
   number also present on demo. Confirm no demo history or files appear.
3. Keep writes disabled until separately authorized. For controlled testing,
   retain the create-only scope and all save defaults off. Only after approval,
   enable the master switch on the main app for the restricted test. Verify
   one new document and one new matter note on the intended matter. Check
   denied users, replacement attempts and matter updates are refused. Review
   delivery history and remote results before any retry or wider release.
4. On failure, freeze again, disable writes, drain all workers and reconcile
   any remote deliveries with the site owner. A database rollback cannot undo
   remote actions. Restore the previous image, database, storage and token
   version **together**. Verify read-only demo access before reopening. Never
   run parallel writers. After acceptance and expiry of the rollback window,
   revoke retired demo credentials and securely retire rollback copies per
   the approved retention policy.

The default `legacy` write scope preserves older installations. In
`documents_and_notes` mode the master switch must be explicitly enabled.
Only standard create requests may proceed, subject to user permissions.
Replacements, redirects, matter updates and triage field changes are blocked.
Unknown scopes disable all writes. See [LegalServer access checks](LEGALSERVER_SECURITY.md).
