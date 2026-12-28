# Generic Qdrant Indexer

This project supplies the reusable indexing half of the RAG template. It owns document validation, splitting, dense or hybrid embedding, Qdrant collection validation, batched upserts, and safe removal of stale points.

Template users only implement acquisition and source-specific conversion. The included ServiceNow loader is a working example.

## Source adapter contract

Implement `DocumentSource.load_documents()` and return a complete snapshot of LangChain `Document` objects:

```python
from collections.abc import Iterable
from langchain_core.documents import Document

class MySource:
    def load_documents(self) -> Iterable[Document]:
        yield Document(
            id='stable-source-id',
            page_content='Canonical plain text or Markdown',
            metadata={'source': 'https://example.invalid/item'},
        )
```

Each document needs a stable, unique `id`, non-empty `page_content`, and JSON-compatible metadata. The `_index` metadata key is reserved. Replace the `SnowLoader` composition in `src/main.py` with the new adapter; the pipeline itself does not change.

One run must normally return the complete authoritative snapshot for one collection. If a source skips documents, it must set `snapshot_complete` to `False` during loading. The pipeline then prunes stale chunks only for documents yielded by that incomplete snapshot and preserves points for skipped documents. If several sources share a collection, combine them behind one source adapter and run the pipeline once.

## Synchronization behavior

Chunks receive deterministic point IDs and the current run ID. Only after acquisition and every upload completes does the pipeline delete points from older runs. A failed run therefore never performs stale-point deletion.

The ServiceNow adapter scopes pruning to its `source_id` and configured KB IDs.
Other sources and KBs in the same collection are preserved. An incomplete
article-list response fails the snapshot before pruning can run. Articles without
readable content are logged with their URLs and skipped; the remaining articles
are indexed, and stale chunks are pruned only for those successfully loaded
articles. Existing points for skipped articles remain until a complete run.

An empty snapshot fails safely by default. Set `ALLOW_EMPTY_SNAPSHOT=true` only when an empty source should deliberately clear the collection.

Existing collections are validated against the configured dense/hybrid mode and vector names. Incompatible collections fail with an error and are never recreated automatically.

## Setup and execution

Copy `.env.example` to `.env`, provide the Qdrant, embedding, and source credentials, then run:

Non-secret settings can alternatively be stored in `indexer/config.yaml`. Copy
`config.example.yaml` to `config.yaml` to get started. It contains separate
`indexer` and `servicenow` sections. Set `SNOWMAN_CONFIG_FILE` to load a file
from another path.

Environment variables and `.env` values override YAML, so credentials should
remain in environment variables or mounted secrets rather than committed YAML.
The configuration is loaded once when the indexer starts.

```bash
uv sync --project indexer
uv run --directory indexer python -m src.main
```

The indexer accepts `VDB_COLLECTION_NAME`. For compatibility with the MCP configuration, a single value in `VDB_COLLECTIONS` is also accepted; comma-separated collections are rejected by the indexer.

## ServiceNow loader

Set `SERVICENOW_URL` to the Knowledge API articles endpoint. To index multiple
knowledge bases together as one authoritative snapshot, configure their ServiceNow
sys_ids in `servicenow_knowledge_base_ids`, replacing the placeholder values in
the example configuration with your own. The loader paginates each KB and combines their
articles in one run; each article's `knowledge_base_id` metadata contains its
stable KB sys_id for retrieval filtering.

```dotenv
SERVICENOW_URL=https://example.service-now.com/api/sn_km_api/knowledge/articles
SERVICENOW_CLIENT_ID=...
SERVICENOW_CLIENT_SECRET=...
```

For backward compatibility, omitting `servicenow_knowledge_base_ids` leaves the
URL unchanged, including any `kb` selector already present. The loader follows
pagination for each configured KB, fetches each article's full content, and
converts its HTML to Markdown. Each document includes a `scope` metadata value
of `user`, `admin`, or `general`, derived from `meta_description`. Articles
mentioning both users and administrators are `general`. ServiceNow attachments
are kept as links in the `attachments` metadata value and are not downloaded or
parsed.

Run verification from this directory:

```bash
uv run python -m unittest discover -s tests -v
uv run ruff check src tests
```
