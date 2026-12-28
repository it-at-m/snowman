import unittest
from unittest.mock import patch

from src.config.settings import SnowSettings
from src.loaders.snow_loader import SnowLoader


class Response:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload

    def raise_for_status(self):
        return None


def field(value, display_value=None):
    return {"value": value, "display_value": display_value or value}


class SnowLoaderTests(unittest.TestCase):
    def settings(self, **overrides):
        values = {
            "servicenow_url": "https://example.invalid/api/sn_km_api/knowledge/articles?kb=kb-id",
            "servicenow_client_id": "client",
            "servicenow_client_secret": " secret ",
            "servicenow_page_size": 2,
            "servicenow_languages": "de,en",
            "servicenow_source_id": "custom-snow-kb",
            "http_proxy": "http://proxy.example.invalid:8080",
            "https_proxy": "http://proxy.example.invalid:8443",
        }
        values.update(overrides)
        return SnowSettings(_env_file=None, **values)

    @patch("src.loaders.snow_loader.requests.Session")
    def test_loads_all_pages_as_documents(self, session_class):
        session = session_class.return_value
        session.headers = {}
        session.post.return_value = Response({"access_token": "token"})

        first_fields = {
            "meta_description": field("Dieser Artikel richtet sich an eAkte-Nutzer*innen."),
            "kb_knowledge_base": field("kb-id", "eAkte"),
            "kb_category": field("category-id", "Erste Schritte"),
            "sys_created_on": field("2026-08-01 10:00:00"),
            "sys_updated_on": field("2026-08-02 11:00:00"),
            "valid_to": field("2027-08-01"),
        }
        second_fields = {
            "meta_description": field("Allgemeine Information"),
            "kb_knowledge_base": field("kb-id", "eAkte"),
        }
        session.get.side_effect = [
            Response(
                {
                    "result": {
                        "articles": [
                            {
                                "id": "kb_knowledge:first-id",
                                "number": "KB001",
                                "title": "First",
                                "link": "https://example.invalid/article/KB001",
                                "fields": first_fields,
                            },
                            {
                                "id": "kb_knowledge:second-id",
                                "number": "KB002",
                                "title": "Second",
                                "fields": second_fields,
                            },
                        ]
                    }
                }
            ),
            Response(
                {
                    "result": {
                        "sys_id": "first-id",
                        "number": "KB001",
                        "short_description": "First article",
                        "content": "<h1>Heading</h1><p>Body</p>",
                        "language": "de",
                        "display_attachments": [{"file_name": "guide.pdf", "download_link": "https://example.invalid/guide.pdf"}],
                    }
                }
            ),
            Response(
                {
                    "result": {
                        "sys_id": "second-id",
                        "number": "KB002",
                        "short_description": "Second article",
                        "content": "<p>More content</p>",
                        "language": "en",
                        "display_attachments": [],
                    }
                }
            ),
            Response({"result": {"articles": []}}),
        ]

        documents = SnowLoader(self.settings()).load_documents()

        self.assertEqual(2, len(documents))
        self.assertEqual("first-id", documents[0].id)
        self.assertIn("# Heading", documents[0].page_content)
        self.assertEqual("custom-snow-kb", documents[0].metadata["source_id"])
        self.assertEqual("user", documents[0].metadata["scope"])
        self.assertEqual("eAkte", documents[0].metadata["knowledge_base"])
        self.assertEqual("kb-id", documents[0].metadata["knowledge_base_id"])
        self.assertEqual("2026-08-02T11:00:00", documents[0].metadata["updated_at"])
        self.assertEqual("guide.pdf", documents[0].metadata["attachments"][0]["file_name"])
        self.assertEqual("general", documents[1].metadata["scope"])

        token_call = session.post.call_args
        self.assertEqual("https://example.invalid/oauth_token.do", token_call.args[0])
        self.assertEqual("secret", token_call.kwargs["data"]["client_secret"])
        session.proxies.update.assert_called_once_with(
            {
                "http": "http://proxy.example.invalid:8080",
                "https": "http://proxy.example.invalid:8443",
            }
        )
        list_calls = [call for call in session.get.call_args_list if "params" in call.kwargs]
        self.assertEqual([0, 2], [call.kwargs["params"]["offset"] for call in list_calls])
        self.assertIn("?kb=kb-id", list_calls[0].args[0])

    @patch("src.loaders.snow_loader.requests.Session")
    def test_loads_each_configured_knowledge_base_in_one_snapshot(self, session_class):
        session = session_class.return_value
        session.headers = {}
        session.post.return_value = Response({"access_token": "token"})
        session.get.side_effect = [
            Response(
                {
                    "result": {
                        "articles": [
                            {
                                "id": "kb_knowledge:first-id",
                                "title": "First",
                                "fields": {"kb_knowledge_base": field("kb-one", "KB One")},
                            },
                            {
                                "id": "kb_knowledge:first-id-2",
                                "title": "First Two",
                                "fields": {"kb_knowledge_base": field("kb-one", "KB One")},
                            },
                        ]
                    }
                }
            ),
            Response({"result": {"sys_id": "first-id", "content": "<p>First</p>"}}),
            Response({"result": {"sys_id": "first-id-2", "content": "<p>First two</p>"}}),
            Response({"result": {"articles": []}}),
            Response(
                {
                    "result": {
                        "articles": [
                            {
                                "id": "kb_knowledge:second-id",
                                "title": "Second",
                                "fields": {"kb_knowledge_base": field("kb-two", "KB Two")},
                            }
                        ]
                    }
                }
            ),
            Response({"result": {"sys_id": "second-id", "content": "<p>Second</p>"}}),
            Response({"result": {"articles": []}}),
        ]
        settings = self.settings(
            servicenow_url="https://example.invalid/api/articles?kb=legacy&view=published",
            servicenow_knowledge_base_ids=["kb-one", "kb-two"],
        )
        loader = SnowLoader(settings)

        documents = loader.load_documents()

        self.assertEqual(["first-id", "first-id-2", "second-id"], [document.id for document in documents])
        self.assertEqual(
            {"source_id": "custom-snow-kb", "knowledge_base_ids": ["kb-one", "kb-two"]},
            loader.prune_scope,
        )
        self.assertEqual(["kb-one", "kb-one", "kb-two"], [document.metadata["knowledge_base_id"] for document in documents])
        self.assertEqual(["KB One", "KB One", "KB Two"], [document.metadata["knowledge_base"] for document in documents])
        list_calls = [call for call in session.get.call_args_list if "params" in call.kwargs]
        self.assertEqual(["kb-one", "kb-one", "kb-two", "kb-two"], [call.kwargs["params"]["kb"] for call in list_calls])
        self.assertEqual([0, 2], [call.kwargs["params"]["offset"] for call in list_calls[:2]])
        self.assertEqual([0, 1], [call.kwargs["params"]["offset"] for call in list_calls[2:]])
        self.assertTrue(all("kb=legacy" not in call.args[0] for call in list_calls))
        self.assertTrue(all("view=published" in call.args[0] for call in list_calls))

    @patch("src.loaders.snow_loader.requests.Session")
    def test_propagates_failure_while_loading_a_configured_knowledge_base(self, session_class):
        session = session_class.return_value
        session.headers = {}
        session.post.return_value = Response({"access_token": "token"})
        session.get.side_effect = [
            Response({"result": {"articles": []}}),
            RuntimeError("second KB unavailable"),
        ]
        settings = self.settings(servicenow_knowledge_base_ids=["kb-one", "kb-two"])

        with self.assertRaisesRegex(RuntimeError, "second KB unavailable"):
            SnowLoader(settings).load_documents()

        list_calls = [call for call in session.get.call_args_list if "params" in call.kwargs]
        self.assertEqual(["kb-one", "kb-two"], [call.kwargs["params"]["kb"] for call in list_calls])

    @patch("src.loaders.snow_loader.requests.Session")
    def test_rejects_incomplete_page_response_for_later_knowledge_base(self, session_class):
        session = session_class.return_value
        session.headers = {}
        session.post.return_value = Response({"access_token": "token"})
        session.get.side_effect = [
            Response({"result": {"articles": []}}),
            Response({"result": {}}),
        ]
        settings = self.settings(servicenow_knowledge_base_ids=["kb-one", "kb-two"])

        with self.assertRaisesRegex(RuntimeError, "incomplete article list response"):
            SnowLoader(settings).load_documents()

    @patch("src.loaders.snow_loader.requests.Session")
    def test_skips_empty_article_logs_url_and_marks_snapshot_incomplete(self, session_class):
        session = session_class.return_value
        session.headers = {}
        session.post.return_value = Response({"access_token": "token"})
        session.get.side_effect = [
            Response(
                {
                    "result": {
                        "articles": [
                            {
                                "id": "kb_knowledge:empty-id",
                                "number": "KB003",
                                "title": "Empty",
                                "link": "/article/KB003",
                                "fields": {},
                            },
                            {
                                "id": "kb_knowledge:html-id",
                                "link": "https://example.invalid/article/KB005",
                                "fields": {},
                            },
                            {"id": "kb_knowledge:fallback-id", "number": "KB006", "title": "Fallback", "fields": {}},
                            {"id": "kb_knowledge:text-id", "number": "KB004", "title": "Text", "fields": {}},
                        ]
                    }
                }
            ),
            Response({"result": {"sys_id": "empty-id", "number": "KB003", "content": [], "text": " ", "article_body": None}}),
            Response({"result": {"sys_id": "html-id", "content": "<p> </p>"}}),
            Response({"result": {"sys_id": "fallback-id", "content": "<p> </p>", "text": "<p>Fallback body</p>"}}),
            Response({"result": {"sys_id": "text-id", "number": "KB004", "content": "", "text": "<p>Text body</p>"}}),
            Response({"result": {"articles": []}}),
        ]

        loader = SnowLoader(self.settings(service_portal_url="https://portal.example.invalid"))
        with self.assertLogs("src.loaders.snow_loader", level="WARNING") as logs:
            documents = loader.load_documents()

        self.assertEqual(["fallback-id", "text-id"], [document.id for document in documents])
        self.assertIn("Fallback body", documents[0].page_content)
        self.assertFalse(loader.snapshot_complete)
        self.assertIn("empty-id", logs.output[0])
        self.assertIn("https://portal.example.invalid/article/KB003", logs.output[0])
        self.assertIn("html-id", logs.output[1])
        self.assertIn("https://example.invalid/article/KB005", logs.output[1])

    @patch("src.loaders.snow_loader.requests.Session")
    def test_empty_article_without_portal_link_logs_detail_url_and_resets_status(self, session_class):
        session = session_class.return_value
        session.headers = {}
        session.post.return_value = Response({"access_token": "token"})
        session.get.side_effect = [
            Response({"result": {"articles": [{"id": "kb_knowledge:empty-id"}]}}),
            Response({"result": {"sys_id": "empty-id", "content": " "}}),
            Response({"result": {"articles": []}}),
            Response({"result": {"articles": []}}),
        ]
        loader = SnowLoader(self.settings())

        with self.assertLogs("src.loaders.snow_loader", level="WARNING") as logs:
            self.assertEqual([], loader.load_documents())
        self.assertIn("https://example.invalid/api/sn_km_api/knowledge/articles/empty-id", logs.output[0])
        self.assertFalse(loader.snapshot_complete)

        self.assertEqual([], loader.load_documents())
        self.assertTrue(loader.snapshot_complete)

    def test_assigns_user_admin_and_general_scopes(self):
        cases = {
            "Dieser Artikel richtet sich an eAkte-Nutzer*innen.": "user",
            "Dieser Artikel richtet sich an Fachadministrator*innen.": "admin",
            "Für Nutzer*innen und Fachadministrator*innen.": "general",
            "Allgemeine Information": "general",
            "": "general",
        }

        for description, expected in cases.items():
            with self.subTest(description=description):
                fields = {"meta_description": field(description)}
                self.assertEqual(expected, SnowLoader._article_scope(fields))

    def test_normalizes_structured_content(self):
        self.assertEqual("", SnowLoader._content_as_text(None))
        self.assertEqual("<p>Body</p>", SnowLoader._content_as_text("<p>Body</p>"))
        self.assertEqual("<p>One</p>\n<p>Two</p>", SnowLoader._content_as_text(["<p>One</p>", "<p>Two</p>"]))
        self.assertEqual("<p>Value</p>", SnowLoader._content_as_text({"value": "<p>Value</p>"}))
        self.assertEqual("<p>Display</p>", SnowLoader._content_as_text({"display_value": "<p>Display</p>"}))

    def test_uses_first_non_empty_article_content_field(self):
        self.assertEqual("<p>Content</p>", SnowLoader._article_content({"content": "<p>Content</p>", "text": "<p>Text</p>"}))
        self.assertEqual("<p>Text</p>", SnowLoader._article_content({"content": " ", "text": "<p>Text</p>"}))
        self.assertEqual("<p>Body</p>", SnowLoader._article_content({"content": [], "article_body": "<p>Body</p>"}))

    def test_tries_fallback_fields_after_markdown_conversion(self):
        page_content = SnowLoader._article_page_content({"content": "<p> </p>", "text": "<p>Fallback body</p>"})

        self.assertIn("Fallback body", page_content)

    @patch("src.loaders.snow_loader.requests.Session")
    def test_readable_fallback_field_keeps_snapshot_complete(self, session_class):
        session = session_class.return_value
        session.headers = {}
        session.post.return_value = Response({"access_token": "token"})
        session.get.side_effect = [
            Response({"result": {"articles": [{"id": "kb_knowledge:fallback-id", "fields": {}}]}}),
            Response({"result": {"sys_id": "fallback-id", "content": "<p> </p>", "text": "<p>Fallback body</p>"}}),
            Response({"result": {"articles": []}}),
        ]
        loader = SnowLoader(self.settings())

        documents = loader.load_documents()

        self.assertEqual(["fallback-id"], [document.id for document in documents])
        self.assertIn("Fallback body", documents[0].page_content)
        self.assertTrue(loader.snapshot_complete)

    @patch("src.loaders.snow_loader.requests.Session")
    def test_requires_access_token_in_oauth_response(self, session_class):
        session = session_class.return_value
        session.post.return_value = Response({})

        with self.assertRaisesRegex(RuntimeError, "access_token"):
            SnowLoader(self.settings()).load_documents()

    def test_requires_connection_settings(self):
        with self.assertRaisesRegex(ValueError, "SERVICENOW_URL"):
            SnowLoader(SnowSettings(_env_file=None))


if __name__ == "__main__":
    unittest.main()
