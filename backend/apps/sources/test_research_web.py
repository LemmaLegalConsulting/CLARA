import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from apps.ai.web_search import WebSearchClient, WebSearchResult, WebSearchUnavailable


@override_settings(AI_WEB_SEARCH_ENABLED=True, AI_RESEARCH_WEB_SEARCH_ENABLED=True)
class ResearchWebTests(TestCase):
    url = "/api/research/web/"

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="web-test")
        self.client.force_login(self.user)

    def post(self, data):
        return self.client.post(self.url, json.dumps(data), content_type="application/json")

    @patch("apps.sources.research_views.WebSearchClient")
    def test_get_and_disabled_deployment_never_call_provider(self, search):
        self.assertTrue(self.client.get(self.url, {"query": "Ohio notice law"}).json()["available"])
        with override_settings(AI_RESEARCH_WEB_SEARCH_ENABLED=False):
            self.assertFalse(self.client.get(self.url).json()["available"])
            self.assertEqual(self.post({"query": "Ohio notice law"}).status_code, 503)
        with override_settings(AI_WEB_SEARCH_ENABLED=False):
            self.assertEqual(self.post({"query": "Ohio notice law"}).status_code, 503)
        search.assert_not_called()

    @patch("apps.sources.research_views.WebSearchClient")
    def test_rejects_case_context_and_apparent_case_details(self, search):
        for data in (
            {"query": "Ohio notice law", "matterId": 42},
            {"query": "Ohio notice law", "history": []},
            {"query": "What applies to case no. 26-12345?"},
            {"query": "Can a tenant be evicted after paying through a basement window using unmarked envelopes?"},
            {"query": "R.C. 5321.04 tenant paid using unmarked envelopes"},
            {"query": "2020-Ohio-1234"},
            {"query": "When is my client's hearing?"},
            {"query": "Can someone be evicted from 1 Main Street?"},
            {"query": "Can you look up jane@example.org?"},
            {"query": "What about 2026-12-07?"},
            {"query": "x" * 601},
        ):
            with self.subTest(data=data):
                self.assertEqual(self.post(data).status_code, 400)
        search.assert_not_called()

    @patch("apps.sources.research_views.WebSearchClient")
    def test_only_explicit_question_and_reviewed_links(self, search):
        official = "https://codes.ohio.gov/ohio-revised-code/section-5321.16"
        citations = [
            {"url": link, "title": "Source", "trustTier": tier, "trustLabel": "Official"}
            for link, tier in [
                (official, "official_government"),
                ("https://ohio.gov.evil.test/notice", "official_government"),
                ("https://unknown.gov/notice", "official_government"),
                ("http://ohio.gov/notice", "official_government"),
                ("https://person@ohio.gov/notice", "official_government"),
                ("https://reddit.com/notice", "unlisted"),
            ]
        ]
        question = "What does Ohio law require for security deposits?"
        search.return_value.search.return_value = WebSearchResult(
            question, "Provider prose should not be published", citations, [{"type": "search"}]
        )
        response = self.post({"query": "security-deposits"})
        self.assertEqual(response.json(), {"sources": [{"url": official, "title": "Source", "trustLabel": "Official"}]})
        args, kwargs = search.return_value.search.call_args
        self.assertEqual(args, (question,))
        self.assertTrue(kwargs["restrict"])

    @patch("apps.sources.research_views.WebSearchClient")
    def test_public_citation_builds_the_question_server_side(self, search):
        search.return_value.search.return_value = WebSearchResult("", "", [], [])
        self.assertEqual(self.post({"query": "ORC § 5321.04"}).status_code, 200)
        args, kwargs = search.return_value.search.call_args
        self.assertEqual(args, ("What does R.C. 5321.04 require, what is its general scope, and is it currently in effect or amended?",))
        self.assertTrue(kwargs["restrict"])

    @patch("apps.sources.research_views.WebSearchClient")
    def test_provider_error_does_not_echo_private_content(self, search):
        for error in (WebSearchUnavailable("internal provider error"), ImportError("internal provider error")):
            with self.subTest(error=type(error)):
                search.return_value.search.side_effect = error
                response = self.post({"query": "eviction-notice"})
                self.assertEqual(response.status_code, 503)
                self.assertNotIn("internal provider error", response.content.decode())

    def test_allowlist_is_kept_on_provider_retry(self):
        history = []

        def respond(**request):
            filt = request["tools"][0]["filters"]
            history.append(dict(filt))
            if "blocked_domains" in filt:
                raise RuntimeError("provider does not support block list")
            return {"output": []}

        transport = SimpleNamespace(responses=SimpleNamespace(create=respond))
        WebSearchClient(client=transport, model="test").search(
            "Ohio notice law", instructions="Only public authorities.", restrict=True
        )
        self.assertIn("ohio.gov", history[0]["allowed_domains"])
        self.assertEqual(history[0]["allowed_domains"], history[1]["allowed_domains"])

    def test_authentication_is_required(self):
        self.client.logout()
        self.assertEqual(self.post({"query": "Ohio notice law"}).status_code, 401)
