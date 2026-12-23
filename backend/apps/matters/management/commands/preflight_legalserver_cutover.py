"""Read-only, local checks for a frozen CLE deployment before admitting users.

Run separately against the old demo runtime and the migrated, unused live
target. This cannot attest to remote account permissions, PAT rotation,
external storage isolation, or whether every worker has actually stopped.
"""

import json
import re

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import DomainNameValidator
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.argument_gym.models import GymRun
from apps.drafting.models import DraftGenerationJob, TemplateFillJob
from apps.sources.connectors.legalserver import LegalServerClient
from apps.sources.models import SourceConfiguration


# Only the endpoints reviewed for this cutover. In particular a path passed
# to urljoin must never replace the expected origin or change the write target.
REQUIRED_PATHS = {
    "matters_path": "/api/v2/matters",
    "users_path": "/api/v1/users",
    "matter_documents_path": "/api/v1/matters/{matter_id}/documents",
    "matter_profile_path": "/matter/dynamic-profile/view/{matter_id}",
    "notes_path": "/api/v2/notes",
    "documents_path": "/api/v2/documents",
}
WRITE_FLAGS = (
    "LEGALSERVER_ALLOW_WRITES",
    "LEGALSERVER_SAVE_DOCUMENTS_DEFAULT",
    "LEGALSERVER_SAVE_RESEARCH_DEFAULT",
    "LEGALSERVER_SAVE_TRIAGE_DEFAULT",
)

# Check before creating any local accounts or mappings. Shared reference
# content and Django's seeded permissions are expected after migration.
EMPTY_ON_LIVE = (
    settings.AUTH_USER_MODEL, "sessions.Session", "core.OAuthTransaction",
    "core.Office365Principal", "sources.UserSourceIdentity", "sources.UserOAuthConnection",
    "sources.UserResource", "sources.RetrievedDocument", "matters.Matter",
    "matters.MatterRouteAlias", "matters.LegalServerDelivery", "matters.TriageAssessment",
    "drafting.DraftingSession", "drafting.DraftDocument", "templates_app.FillTemplateUpload",
    "argument_gym.GymWorkspace", "ai.ChatConversation", "rules.RuleRunLog",
)


def _site(url):
    # Collapse case, trailing slash, and default port for the demo/live comparison.
    match = re.fullmatch(r"https://([a-z0-9.-]+)(?::443)?/?", url or "", re.I | re.ASCII)
    if not match:
        return None
    host = match[1].lower()
    try:
        DomainNameValidator(accept_idna=False)(host)
    except ValidationError:
        return None
    return host.rstrip(".")


def _postgres_database():
    if connection.vendor != "postgresql":
        return None
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        return cursor.fetchone()[0]


def _runtime_checks(expected_site, live):
    # The client tolerates an unreadable configuration table. Explicitly
    # query it so a lookup failure cannot be mistaken for an empty table.
    configs = SourceConfiguration.objects.filter(kind="legalserver")
    if live and configs.exists():
        yield "live_legalserver_configuration_present"
    if configs.filter(enabled=True).exclude(
        legalserver_base_url="", legalserver_api_token="", legalserver_matters_path="",
        legalserver_matter_documents_path="", legalserver_user_filter_param="",
    ).exists():
        yield "enabled_source_override"
    client = LegalServerClient()
    if not expected_site or _site(client.base_url) != expected_site:
        yield "unexpected_site"
    if (
        not client.api_token
        or any(char.isspace() for char in client.api_token)
        or (not client.site_bound and client.api_token != settings.LEGALSERVER_API_TOKEN)
    ):
        yield "missing_or_overridden_pat"
    if client.api_username or client.api_password:
        yield "fallback_credentials"
    for field, path in REQUIRED_PATHS.items():
        if getattr(client, field) != path:
            yield f"unexpected_{field}"
    if live:
        if not settings.LEGALSERVER_REQUIRE_SITE_SECRET:
            yield "live_site_secret_required"
        if not client.document_type.strip():
            yield "missing_document_type"
        if not client.case_note_type.strip():
            yield "missing_case_note_type"
        if settings.ENABLE_DEMO_MATTERS:
            yield "demo_matters_enabled"
    for flag in WRITE_FLAGS:
        if getattr(settings, flag) is not False:
            yield flag
    if settings.LEGALSERVER_WRITE_SCOPE != "documents_and_notes":
        yield "unsafe_write_scope"


def _checks(phase, expected_url, expected_database, demo_url, demo_database):
    live = phase == "live"
    expected_site = _site(expected_url)
    if live:
        demo_site = _site(demo_url)
        if not demo_site or expected_site == demo_site:
            yield "missing_or_same_demo_site"
        if not demo_database.strip() or demo_database.strip() == expected_database.strip():
            yield "missing_or_same_demo_database"
    elif demo_url or demo_database:
        yield "unexpected_demo_arguments"
    if not expected_database.strip() or _postgres_database() != expected_database:
        yield "unexpected_postgres_database"
        return
    executor = MigrationExecutor(connection)
    executor.loader.check_consistent_history(connection)
    if executor.migration_plan(executor.loader.graph.leaf_nodes()):
        yield "pending_migrations"
        return
    yield from _runtime_checks(expected_site, live)
    for model in (DraftGenerationJob, TemplateFillJob, GymRun):
        if model.objects.exclude(status__in=["complete", "failed"]).exists():
            yield f"unfinished:{model._meta.label}"
    if live:
        for label in EMPTY_ON_LIVE:
            if apps.get_model(label).objects.exists():
                yield f"nonempty:{label}"


class Command(BaseCommand):
    help = "Check local LegalServer cutover prerequisites without contacting LegalServer or changing data."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--phase", choices=["demo", "live"], required=True)
        parser.add_argument("--expected-url", required=True, help="Approved HTTPS site origin, without credentials.")
        parser.add_argument("--expected-database", required=True, help="Approved PostgreSQL database name.")
        parser.add_argument("--demo-url", default="", help="Original demo origin, required in live phase.")
        parser.add_argument("--demo-database", default="", help="Original demo database, required in live phase.")

    def handle(self, *, phase, expected_url, expected_database, demo_url, demo_database, **options):
        try:
            blockers = list(_checks(phase, expected_url, expected_database, demo_url, demo_database))
        except Exception:
            # Driver exceptions can contain connection details. Never include
            # exceptions, record contents, CLI arguments or runtime values.
            blockers = ["inspection_failed"]
        self.stdout.write(json.dumps({
            "phase": phase, "status": "blocked" if blockers else "pass", "blockers": blockers,
        }))
        if blockers:
            raise CommandError("LegalServer cutover preflight blocked.")
