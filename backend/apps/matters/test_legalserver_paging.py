import json
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from apps.matters.models import Matter
from apps.matters.services import sync_legalserver_matters_for_user, upsert_matter_from_legalserver
from apps.sources.connectors.legalserver import LegalServerClient, LegalServerError
from apps.sources.models import UserSourceIdentity


class ReadSession:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(kwargs)
        payload = self.payload
        class Response:
            status_code = 200
            headers = {"content-type": "application/json"}
            def json(self):
                return payload
        return Response()


@override_settings(LEGALSERVER_BASE_URL="https://example.legalserver.org", LEGALSERVER_API_TOKEN="test-token",
                   LEGALSERVER_MATTERS_PATH="/api/v2/matters", LEGALSERVER_MATTERS_RESULTS="full")
class CasePageClientTests(TestCase):
    def remote_client(self, payload):
        session = ReadSession(payload)
        return LegalServerClient(session=session), session

    def test_page_is_bounded_and_includes_assignments_without_heavy_details(self):
        client, session = self.remote_client({"data": [{"case_number": "26-0001"}], "page_number": 1, "total_number_of_pages": 3})
        rows, cursor = client.search_matters_page()
        self.assertEqual(len(rows), 1)
        self.assertEqual(cursor, {"page_number": 2, "field_index": 0})
        params = session.calls[0]["params"]
        self.assertEqual(params["page_size"], 20)
        self.assertEqual(params["page_number"], 1)
        fields = json.loads(params["custom_results"])
        self.assertIn("assignments", fields)
        self.assertIn("date_closed", fields)
        self.assertNotIn("documents", fields)
        self.assertNotIn("services", fields)

    def test_empty_authorized_page_still_advances_through_server_pages(self):
        client, session = self.remote_client({"data": [], "page_number": 2, "total_number_of_pages": 4})
        rows, cursor = client.search_matters_page(page_number=2)
        self.assertEqual(rows, [])
        self.assertEqual(cursor["page_number"], 3)

    def test_end_of_last_page_finishes(self):
        client, _ = self.remote_client({"data": [], "page_number": 4, "total_number_of_pages": 4})
        self.assertIsNone(client.search_matters_page(page_number=4)[1])

    def test_text_search_continues_to_next_search_field(self):
        client, session = self.remote_client({"data": [], "page_number": 1, "total_number_of_pages": 0})
        _, cursor = client.search_matters_page(query="Synthetic")
        self.assertEqual(cursor, {"page_number": 1, "field_index": 1})
        self.assertEqual(session.calls[0]["params"]["case_number"], "Synthetic")
        self.assertEqual(len(session.calls), 1)

    def test_exact_case_number_is_one_search_field(self):
        client, session = self.remote_client({"data": [], "page_number": 1, "total_number_of_pages": 0})
        self.assertIsNone(client.search_matters_page(query="26-0000001")[1])
        self.assertEqual(len(session.calls), 1)

    def test_api_that_ignores_page_number_is_reported(self):
        client, _ = self.remote_client({"data": [], "page_number": 1, "total_number_of_pages": 4})
        with self.assertRaisesMessage(LegalServerError, "did not advance"):
            client.search_matters_page(page_number=2)


class PagedClient:
    configured = True
    user_filter_param = ""
    def __init__(self):
        self.calls = []
    def find_user(self, identifier):
        return {"email": identifier, "user_name": "advocate", "active": True}

    def search_matters_page(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs["page_number"] == 1:
            return [], {"page_number": 2, "field_index": 0}
        return [
            {"case_number": "26-0001", "client_full_name": "Synthetic Allowed", "assignments": [{"user": {"user_name": "advocate"}}]},
            {"case_number": "26-0002", "client_full_name": "Synthetic Denied", "assignments": [{"user": {"user_name": "other"}}]},
        ], None
    def matter_profile_url(self, payload):
        return ""


@override_settings(ENABLE_DEMO_MATTERS=False, LEGALSERVER_ALLOW_WRITES=False)
class PagedCaseApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="advocate@example.org", email="advocate@example.org")
        UserSourceIdentity.objects.create(user=self.user, provider="legalserver", identifier=self.user.email, is_verified=True)
        self.client.force_login(self.user)
        self.remote = PagedClient()
        self.patcher = patch("apps.matters.services.LegalServerClient", return_value=self.remote)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_empty_batch_reports_incomplete_and_next_batch_preserves_access_check(self):
        first = self.client.get("/api/cases/").json()
        self.assertEqual(first["cases"], [])
        self.assertFalse(first["sourceComplete"])
        self.assertTrue(first["hasMore"])
        second = self.client.get("/api/cases/", {"sourceCursor": first["sourceCursor"], "offset": 200}).json()
        self.assertTrue(second["sourceComplete"])
        self.assertEqual([m["id"] for m in second["cases"]], ["26-0001"])
        self.assertFalse(Matter.objects.filter(external_id="26-0002").exists())

    def test_cursor_cannot_be_used_for_another_query_or_user_or_tampered(self):
        cursor = self.client.get("/api/cases/").json()["sourceCursor"]
        self.assertEqual(self.client.get("/api/cases/", {"q": "other", "sourceCursor": cursor}).status_code, 400)
        self.assertEqual(self.client.get("/api/cases/", {"sourceCursor": cursor + "tampered"}).status_code, 400)
        other = User.objects.create_user(username="other@example.org", email="other@example.org")
        self.client.force_login(other)
        self.assertEqual(self.client.get("/api/cases/", {"sourceCursor": cursor}).status_code, 400)

    def test_failed_page_retains_retry_cursor_and_truthful_failure(self):
        self.remote.search_matters_page = lambda **kwargs: (_ for _ in ()).throw(LegalServerError("timed out"))
        payload = self.client.get("/api/cases/").json()
        self.assertFalse(payload["sourceComplete"])
        self.assertTrue(payload["sourceCursor"])
        self.assertEqual(payload["legalserver"]["syncError"], "timed out")

    def test_projection_keeps_full_details_but_replaces_assignments(self):
        matter = upsert_matter_from_legalserver({"case_number": "26-0001", "client_full_name": "Synthetic", "summary": "Reviewed facts", "services": [{"test": True}], "assignments": [{"user": {"user_name": "old"}}]})
        upsert_matter_from_legalserver({"case_number": "26-0001", "assignments": []}, partial=True)
        matter.refresh_from_db()
        self.assertEqual(matter.summary, "Reviewed facts")
        self.assertEqual(matter.raw_payload["services"], [{"test": True}])
        self.assertEqual(matter.raw_payload["assignments"], [])

    def test_opening_a_new_projection_fetches_full_details_and_clears_marker(self):
        matter = upsert_matter_from_legalserver({"case_number": "26-0001", "assignments": [{"user": {"user_name": "advocate"}}]}, partial=True)
        self.remote.get_matter = lambda key: {"case_number": key, "summary": "Synthetic complete case detail", "assignments": [{"user": {"user_name": "advocate"}}]}
        response = self.client.get("/api/cases/26-0001/")
        self.assertEqual(response.status_code, 200)
        matter.refresh_from_db()
        self.assertEqual(matter.summary, "Synthetic complete case detail")
        self.assertNotIn("_clara_list_projection", matter.raw_payload)

    def test_unavailable_full_detail_is_not_presented_as_complete(self):
        upsert_matter_from_legalserver({"case_number": "26-0001", "assignments": [{"user": {"user_name": "advocate"}}]}, partial=True)
        self.remote.get_matter = lambda key: (_ for _ in ()).throw(LegalServerError("timed out"))
        # An unavailable assignment check cannot disclose the cached case.
        self.assertEqual(self.client.get("/api/cases/26-0001/").status_code, 404)
        self.remote.get_matter = Mock(side_effect=[
            {"assignments": [{"user": {"user_name": "advocate"}}]},
            LegalServerError("timed out"),
        ])
        self.assertEqual(self.client.get("/api/cases/26-0001/").status_code, 502)
