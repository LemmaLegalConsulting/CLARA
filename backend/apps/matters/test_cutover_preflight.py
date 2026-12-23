import json
import secrets
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from apps.drafting.models import DraftingSession, TemplateFillJob
from apps.matters.management.commands import preflight_legalserver_cutover as preflight
from apps.matters.models import LegalServerDelivery, Matter, MatterRouteAlias
from apps.sources.connectors.legalserver import LegalServerClient, LegalServerError
from apps.sources.models import RetrievedDocument, SourceConfiguration, UserSourceIdentity


DEMO = "https://demo.example.invalid"
LIVE = "https://live.example.invalid"


@override_settings(
    LEGALSERVER_BASE_URL=DEMO,
    LEGALSERVER_SITE_SECRET="",
    LEGALSERVER_REQUIRE_SITE_SECRET=False,
    LEGALSERVER_API_TOKEN=secrets.token_urlsafe(),
    LEGALSERVER_API_USERNAME="",
    LEGALSERVER_API_PASSWORD="",
    LEGALSERVER_ALLOW_WRITES=False,
    LEGALSERVER_SAVE_DOCUMENTS_DEFAULT=False,
    LEGALSERVER_SAVE_RESEARCH_DEFAULT=False,
    LEGALSERVER_SAVE_TRIAGE_DEFAULT=False,
    LEGALSERVER_WRITE_SCOPE="documents_and_notes",
    LEGALSERVER_DOCUMENT_TYPE="Test document",
    LEGALSERVER_CASE_NOTE_TYPE="Test note",
    LEGALSERVER_MATTERS_PATH="/api/v2/matters",
    LEGALSERVER_USERS_PATH="/api/v1/users",
    LEGALSERVER_MATTER_DOCUMENTS_PATH="/api/v1/matters/{matter_id}/documents",
    LEGALSERVER_MATTER_PROFILE_PATH="/matter/dynamic-profile/view/{matter_id}",
    LEGALSERVER_NOTES_PATH="/api/v2/notes",
    LEGALSERVER_DOCUMENTS_PATH="/api/v2/documents",
    ENABLE_DEMO_MATTERS=False,
)
class CutoverPreflightTests(TestCase):
    def check_runtime(self, *, live=False, blocked=True, actual_db="target", bind=True, **kwargs):
        options = {
            "phase": "live" if live else "demo",
            "expected_url": LIVE if live else DEMO,
            "expected_database": "target",
        }
        if live:
            options.update(demo_url=DEMO, demo_database="previous")
        output, errors = StringIO(), StringIO()
        token = secrets.token_urlsafe()
        binding = json.dumps({"origin": LIVE, "database": connection.settings_dict["NAME"], "token": token})
        bound_settings = dict(LEGALSERVER_SITE_SECRET=binding, LEGALSERVER_API_TOKEN="",
                              LEGALSERVER_REQUIRE_SITE_SECRET=True) if live and bind else {}
        with (
            self.settings(**bound_settings),
            patch.object(preflight, "_postgres_database", return_value=actual_db),
            patch("requests.Session.request") as request,
            CaptureQueriesContext(connection) as captured,
        ):
            if blocked:
                with self.assertRaises(CommandError) as exc:
                    call_command("preflight_legalserver_cutover", **(options | kwargs), stdout=output, stderr=errors)
                self.assertEqual(str(exc.exception), "LegalServer cutover preflight blocked.")
            else:
                call_command("preflight_legalserver_cutover", **(options | kwargs), stdout=output, stderr=errors)
        request.assert_not_called()
        for query in captured:
            self.assertNotRegex(query["sql"], r"(?i)^\s*(INSERT|UPDATE|DELETE|ALTER|CREATE|DROP|TRUNCATE)\b")
        self.assertEqual(errors.getvalue(), "")
        self.assertNotIn(DEMO, output.getvalue())
        self.assertNotIn(LIVE, output.getvalue())
        self.assertNotIn(token, output.getvalue())
        if settings.LEGALSERVER_API_TOKEN.strip():
            self.assertNotIn(settings.LEGALSERVER_API_TOKEN, output.getvalue())
        report = json.loads(output.getvalue())
        self.assertEqual(report["status"], "blocked" if blocked else "pass")
        self.assertEqual(report["phase"], options["phase"])
        self.assertEqual(bool(report["blockers"]), blocked)
        return report["blockers"]

    def test_existing_demo_is_allowed_if_idle(self):
        matter = Matter.objects.create(external_id="test")
        session = DraftingSession.objects.create(matter=matter, mode="template_fill")
        job = TemplateFillJob.objects.create(session=session, kind="export")
        self.assertIn("unfinished:drafting.TemplateFillJob", self.check_runtime())
        job.status = "complete"
        job.save()
        self.check_runtime(blocked=False)

    @override_settings(LEGALSERVER_BASE_URL=LIVE + "/")
    def test_clean_target_requires_independent_demo_baseline(self):
        self.check_runtime(live=True, blocked=False)
        for demo_url in ("", "https://LIVE.example.invalid:443/", LIVE + ".", "http://demo.example.invalid"):
            with self.subTest(demo_url=demo_url):
                self.assertIn("missing_or_same_demo_site", self.check_runtime(live=True, demo_url=demo_url))
        for demo_database in ("", "target", " target "):
            with self.subTest(demo_database=demo_database):
                self.assertIn("missing_or_same_demo_database", self.check_runtime(live=True, demo_database=demo_database))

    def test_wrong_database_and_migrations_fail_closed(self):
        for db in ("other", None):
            with self.subTest(db=db):
                self.assertEqual(self.check_runtime(actual_db=db), ["unexpected_postgres_database"])
        with patch.object(preflight.MigrationExecutor, "migration_plan", return_value=[object()]):
            self.assertEqual(self.check_runtime(), ["pending_migrations"])

    def test_database_identity_comes_from_active_postgres_connection(self):
        with patch.object(preflight, "connection") as db:
            db.vendor = "postgresql"
            cursor = db.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = ("current",)
            self.assertEqual(preflight._postgres_database(), "current")
            cursor.execute.assert_called_once_with("SELECT current_database()")
            db.vendor = "sqlite"
            self.assertIsNone(preflight._postgres_database())

    def test_rejects_non_origin_and_unexpected_endpoints(self):
        self.assertIn("unexpected_site", self.check_runtime(expected_url=LIVE))
        for url in (DEMO + "/api", DEMO + "?x=y", "https://u@demo.example.invalid", "http://demo.example.invalid"):
            with self.subTest(url=url), self.settings(LEGALSERVER_BASE_URL=url):
                self.assertIn("unexpected_site", self.check_runtime(expected_url=url))
        with self.settings(
            LEGALSERVER_NOTES_PATH=LIVE,
            LEGALSERVER_MATTER_DOCUMENTS_PATH="/api/documents",
            LEGALSERVER_MATTER_PROFILE_PATH=LIVE,
        ):
            blockers = self.check_runtime()
            self.assertIn("unexpected_notes_path", blockers)
            self.assertIn("unexpected_matter_documents_path", blockers)
            self.assertIn("unexpected_matter_profile_path", blockers)

    def test_enabled_override_is_blocked_even_if_shadowed(self):
        override = SourceConfiguration.objects.create(kind="legalserver", legalserver_api_token=secrets.token_urlsafe())
        self.assertCountEqual(self.check_runtime(), ["enabled_source_override", "missing_or_overridden_pat"])
        SourceConfiguration.objects.create(kind="legalserver")
        self.assertIn("enabled_source_override", self.check_runtime())
        override.enabled = False
        override.save()
        self.check_runtime(blocked=False)

    @override_settings(LEGALSERVER_BASE_URL=LIVE)
    def test_live_binding_ignores_overrides_but_preflight_still_blocks_them(self):
        SourceConfiguration.objects.create(kind="legalserver", legalserver_base_url=DEMO)
        blockers = self.check_runtime(live=True)
        self.assertNotIn("unexpected_site", blockers)
        self.assertIn("enabled_source_override", blockers)
        self.assertIn("live_legalserver_configuration_present", blockers)

    @override_settings(LEGALSERVER_BASE_URL=LIVE)
    def test_plain_pat_cannot_pass_live_preflight(self):
        self.assertIn("live_site_secret_required", self.check_runtime(live=True, bind=False))

    @override_settings(LEGALSERVER_BASE_URL=LIVE, LEGALSERVER_REQUIRE_SITE_SECRET=True)
    def test_missing_required_binding_never_reactivates_a_demo_token(self):
        SourceConfiguration.objects.create(kind="legalserver", legalserver_base_url=DEMO,
                                           legalserver_api_token=secrets.token_urlsafe())
        with patch("requests.Session.request") as request:
            client = LegalServerClient()
            self.assertFalse(client.configured)
            self.assertFalse(client.api_token)
            with self.assertRaises(LegalServerError):
                client._get("/api/v2/matters")
            request.assert_not_called()
        self.assertIn("missing_or_overridden_pat", self.check_runtime(live=True, bind=False))

    @override_settings(LEGALSERVER_BASE_URL=LIVE, LEGALSERVER_API_TOKEN="")
    def test_bound_runtime_cannot_be_repointed_or_fall_back(self):
        token = secrets.token_urlsafe()
        binding = {"origin": LIVE, "database": connection.settings_dict["NAME"], "token": token}
        SourceConfiguration.objects.create(kind="legalserver", legalserver_base_url=DEMO,
                                           legalserver_api_token=secrets.token_urlsafe())
        with self.settings(LEGALSERVER_SITE_SECRET=json.dumps(binding)):
            client = LegalServerClient()
            self.assertTrue(client.configured)
            self.assertEqual(client.base_url, LIVE + "/")
            self.assertTrue(client.api_token == token)
            with self.assertRaises(LegalServerError):
                client._url(DEMO + "/api/v2/matters")
            with patch("requests.Session.get") as request:
                request.return_value.status_code = 302
                with self.assertRaises(LegalServerError):
                    client._get("/api/v2/matters")
                self.assertFalse(request.call_args.kwargs["allow_redirects"])
            for change in [
                {"LEGALSERVER_BASE_URL": DEMO}, {"LEGALSERVER_API_TOKEN": secrets.token_urlsafe()},
                {"LEGALSERVER_SITE_SECRET": "{"}, {"LEGALSERVER_API_USERNAME": "old"},
                {"LEGALSERVER_SITE_SECRET": json.dumps(binding | {"database": "wrong"})},
                {"LEGALSERVER_WRITE_SCOPE": "legacy"},
            ]:
                with self.settings(**change), patch("requests.Session.request") as request:
                    client = LegalServerClient()
                    self.assertFalse(client.configured)
                    with self.assertRaises(LegalServerError):
                        client._get("/api/v2/matters")
                    request.assert_not_called()

    @override_settings(LEGALSERVER_API_TOKEN="", LEGALSERVER_API_PASSWORD=secrets.token_urlsafe())
    def test_basic_auth_is_not_a_pat_fallback(self):
        self.assertCountEqual(self.check_runtime(), ["missing_or_overridden_pat", "fallback_credentials"])

    def test_invalid_token_is_blocked(self):
        with self.settings(LEGALSERVER_API_TOKEN=secrets.token_urlsafe() + " "):
            self.assertEqual(self.check_runtime(), ["missing_or_overridden_pat"])

    def test_all_write_switches_are_blockers_even_on_clean_database(self):
        with self.settings(**{flag: True for flag in preflight.WRITE_FLAGS}, LEGALSERVER_WRITE_SCOPE="legacy"):
            expected = [*preflight.WRITE_FLAGS, "unsafe_write_scope"]
            self.assertCountEqual(self.check_runtime(), expected)
            with self.settings(LEGALSERVER_BASE_URL=LIVE):
                self.assertCountEqual(self.check_runtime(live=True), [*expected, "missing_or_overridden_pat"])

    @override_settings(LEGALSERVER_BASE_URL=LIVE, LEGALSERVER_CASE_NOTE_TYPE="", LEGALSERVER_DOCUMENT_TYPE=" ",
                       ENABLE_DEMO_MATTERS=True)
    def test_live_requires_approved_types_and_no_demo_seed(self):
        self.assertCountEqual(self.check_runtime(live=True), [
            "missing_document_type", "missing_case_note_type", "demo_matters_enabled",
        ])

    @override_settings(LEGALSERVER_BASE_URL=LIVE)
    def test_demo_case_and_identity_are_never_reused_or_disclosed(self):
        user = get_user_model().objects.create(username="synthetic")
        UserSourceIdentity.objects.create(user=user, provider="legalserver", identifier="synthetic")
        matter = Matter.objects.create(external_id="synthetic")
        MatterRouteAlias.objects.create(matter=matter, alias="synthetic", normalized_alias="synthetic")
        LegalServerDelivery.objects.create(matter=matter, kind="document", status="saved")
        DraftingSession.objects.create(matter=matter, mode="research")
        RetrievedDocument.objects.create(source_kind="legalserver", title="synthetic")
        self.assertCountEqual(self.check_runtime(live=True), [
            "nonempty:auth.User", "nonempty:sources.UserSourceIdentity", "nonempty:matters.Matter",
            "nonempty:matters.MatterRouteAlias", "nonempty:matters.LegalServerDelivery",
            "nonempty:drafting.DraftingSession", "nonempty:sources.RetrievedDocument",
        ])
        self.assertTrue(Matter.objects.filter(external_id="synthetic").exists())

    def test_configuration_read_failure_cannot_pass_or_disclose_details(self):
        with patch.object(SourceConfiguration.objects, "filter", side_effect=DatabaseError(settings.LEGALSERVER_API_TOKEN)):
            self.assertEqual(self.check_runtime(), ["inspection_failed"])
