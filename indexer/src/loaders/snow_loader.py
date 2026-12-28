import logging
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests
from langchain_core.documents import Document
from markdownify import markdownify

from src.config.settings import SnowSettings

logger = logging.getLogger(__name__)

ARTICLE_FIELDS = ",".join(
    [
        "kb_category",
        "kb_knowledge_base",
        "workflow_state",
        "sys_created_on",
        "sys_updated_on",
        "valid_to",
        "meta_description",
    ]
)


class SnowLoader:
    """Load all published ServiceNow KB articles as LangChain documents."""

    def __init__(self, config: SnowSettings):
        if not config.servicenow_url:
            raise ValueError("SERVICENOW_URL is required")
        if not config.servicenow_client_id or not config.servicenow_client_secret:
            raise ValueError("SERVICENOW_CLIENT_ID and SERVICENOW_CLIENT_SECRET are required")

        self._knowledge_base_ids = config.knowledge_base_ids_list
        self._articles_url = config.servicenow_url
        if self._knowledge_base_ids:
            self._articles_url = self._without_knowledge_base_selector(self._articles_url)
        self._token_url = config.token_url
        self._client_id = config.servicenow_client_id
        self._client_secret = config.servicenow_client_secret.strip()
        self._oauth_scope = config.servicenow_oauth_scope
        self._verify_ssl = config.servicenow_verify_ssl
        self._page_size = config.servicenow_page_size
        self._languages = config.languages_list
        self._source_id = config.servicenow_source_id
        self._portal_url = config.service_portal_url
        self.snapshot_complete = False
        self._session = requests.Session()
        self._session.proxies.update(config.proxies)

    @staticmethod
    def _without_knowledge_base_selector(url: str) -> str:
        parts = urlsplit(url)
        query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key.lower() != "kb"]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))

    @property
    def prune_scope(self) -> dict[str, str | list[str] | None]:
        return {
            "source_id": self._source_id,
            "knowledge_base_ids": self._knowledge_base_ids or None,
        }

    @staticmethod
    def _field(fields: dict, name: str, display: bool = False):
        field = fields.get(name, {})
        if not isinstance(field, dict):
            return field
        key = "display_value" if display else "value"
        return field.get(key) or field.get("value")

    @staticmethod
    def _parse_timestamp(value: str | None) -> str | None:
        if not value:
            return None
        try:
            return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").isoformat()
        except ValueError:
            return value

    @classmethod
    def _content_as_text(cls, content) -> str:
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(cls._content_as_text(item) for item in content)
        if isinstance(content, dict):
            return str(content.get("value") or content.get("display_value") or "")
        return str(content)

    @classmethod
    def _article_content(cls, detail: dict) -> str:
        for field in ("content", "text", "article_body"):
            content = cls._content_as_text(detail.get(field))
            if content.strip():
                return content
        return ""

    @classmethod
    def _article_page_content(cls, detail: dict) -> str:
        for field in ("content", "text", "article_body"):
            content = cls._content_as_text(detail.get(field))
            if not content.strip():
                continue
            page_content = markdownify(content, heading_style="ATX")
            if page_content.strip():
                return page_content
        return ""

    @classmethod
    def _article_scope(cls, fields: dict) -> str:
        description = str(cls._field(fields, "meta_description") or "").lower()
        is_admin = "fachadministrator" in description
        is_user = "nutzer" in description
        if is_admin == is_user:
            return "general"
        return "admin" if is_admin else "user"

    def _get_access_token(self) -> str:
        logger.info("Authenticating with ServiceNow")
        response = self._session.post(
            self._token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "scope": self._oauth_scope,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            verify=self._verify_ssl,
        )
        response.raise_for_status()
        token = response.json().get("access_token")
        if not token:
            raise RuntimeError("ServiceNow OAuth response did not contain an access_token")
        logger.info("ServiceNow authentication succeeded")
        return token

    def _article_detail_url(self, article_id: str) -> str:
        sys_id = article_id.split(":", 1)[-1]
        return f"{self._articles_url.split('?', 1)[0].rstrip('/')}/{sys_id}"

    def _article_detail(self, article_id: str) -> dict:
        response = self._session.get(
            self._article_detail_url(article_id),
            verify=self._verify_ssl,
        )
        response.raise_for_status()
        return response.json().get("result", {})

    def load_documents(self) -> list[Document]:
        """Load published articles, marking the snapshot incomplete if any are skipped."""
        self.snapshot_complete = False
        skipped_articles = False
        logger.info("Starting ServiceNow knowledge article load")
        self._session.headers.update(
            {
                "Authorization": f"Bearer {self._get_access_token()}",
                "Accept": "application/json",
            }
        )

        documents: list[Document] = []
        knowledge_base_ids = self._knowledge_base_ids or [None]
        for knowledge_base_id in knowledge_base_ids:
            offset = 0
            while True:
                logger.info(
                    "Fetching ServiceNow article page at offset %s for knowledge base %s",
                    offset,
                    knowledge_base_id or "from endpoint URL",
                )
                params = {
                    "filter": "workflow_state=published",
                    "fields": ARTICLE_FIELDS,
                    "limit": self._page_size,
                    "offset": offset,
                }
                if self._languages:
                    params["language"] = ",".join(self._languages)
                if knowledge_base_id:
                    params["kb"] = knowledge_base_id

                response = self._session.get(self._articles_url, params=params, verify=self._verify_ssl)
                response.raise_for_status()
                result = response.json().get("result")
                if not isinstance(result, dict) or not isinstance(result.get("articles"), list):
                    raise RuntimeError("ServiceNow returned an incomplete article list response")
                articles = result["articles"]
                if not articles:
                    logger.info(
                        "No more ServiceNow articles found at offset %s for knowledge base %s",
                        offset,
                        knowledge_base_id or "from endpoint URL",
                    )
                    break

                logger.info("Fetched %s ServiceNow article summaries", len(articles))

                for article in articles:
                    fields = article.get("fields") or {}
                    detail = self._article_detail(article["id"])
                    sys_id = detail.get("sys_id") or article["id"].split(":", 1)[-1]
                    number = detail.get("number") or article.get("number")
                    title = detail.get("short_description") or article.get("title")
                    page_content = self._article_page_content(detail)
                    if not page_content.strip():
                        link = article.get("link") or ""
                        article_url = urljoin(self._portal_url or "", link) if link else ""
                        url_parts = urlsplit(article_url)
                        if url_parts.scheme not in ("http", "https") or not url_parts.netloc:
                            article_url = self._article_detail_url(article["id"])
                        logger.warning("Skipping ServiceNow article %s with no readable content: %s", sys_id, article_url)
                        skipped_articles = True
                        continue

                    source = f"{self._portal_url}{article.get('link')}"

                    documents.append(
                        Document(
                            id=sys_id,
                            page_content=page_content,
                            metadata={
                                "source_id": self._source_id,
                                "title": title,
                                "number": number,
                                "sys_id": sys_id,
                                "language": detail.get("language"),
                                "knowledge_base": self._field(fields, "kb_knowledge_base", display=True),
                                "knowledge_base_id": self._field(fields, "kb_knowledge_base"),
                                "category": self._field(fields, "kb_category", display=True),
                                "created_at": self._parse_timestamp(self._field(fields, "sys_created_on")),
                                "updated_at": self._parse_timestamp(self._field(fields, "sys_updated_on")),
                                "valid_to": self._field(fields, "valid_to"),
                                "scope": self._article_scope(fields),
                                "attachments": detail.get("display_attachments") or [],
                                "source": source,
                            },
                        )
                    )

                offset += len(articles)
                logger.info("Loaded %s ServiceNow articles so far", len(documents))

        logger.info("Loaded %s ServiceNow KB articles", len(documents))
        self.snapshot_complete = not skipped_articles
        return documents

    def lazy_load(self):
        """Yield documents using the LangChain loader convention."""
        yield from self.load_documents()
