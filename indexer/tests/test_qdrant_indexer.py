import hashlib
import unittest

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_qdrant.sparse_embeddings import SparseEmbeddings, SparseVector
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from src.config.settings import IndexerSettings
from src.indexer.qdrant_indexer import QdrantIndexer


class FakeEmbeddings(Embeddings):
    def __init__(self):
        self.document_calls = []

    def embed_documents(self, texts):
        self.document_calls.append(list(texts))
        return [[float(len(text) or 1), 1.0] for text in texts]

    def embed_query(self, text):
        return self.embed_documents([text])[0]


class FakeSparseEmbeddings(SparseEmbeddings):
    def embed_documents(self, texts):
        return [SparseVector(indices=[0], values=[1.0]) for _ in texts]

    def embed_query(self, text):
        return self.embed_documents([text])[0]


class QdrantIndexerTests(unittest.TestCase):
    def content_hash(self, content):
        return hashlib.sha256(content.encode()).hexdigest()

    def test_unchanged_content_refreshes_payload_without_embedding(self):
        client = QdrantClient(":memory:")
        client.create_collection("docs", vectors_config={"dense": VectorParams(size=2, distance=Distance.COSINE)})
        point_id = "b8c8059b-ce28-5cff-95f1-fb58a679304f"
        client.upsert(
            "docs",
            [
                PointStruct(
                    id=point_id,
                    vector={"dense": [0.25, 0.75]},
                    payload={
                        "page_content": "unchanged",
                        "metadata": {
                            "title": "old",
                            "_index": {
                                "run_id": "old",
                                "content_hash": self.content_hash("unchanged"),
                                "embedding_fingerprint": "same",
                            },
                        },
                    },
                )
            ],
        )
        embeddings = FakeEmbeddings()
        settings = IndexerSettings(_env_file=None, collection_name="docs", indexing_mode="dense")
        indexer = QdrantIndexer(settings, client=client, dense_embedding_model=embeddings)
        original_vector = client.retrieve("docs", [point_id], with_vectors=True)[0].vector
        document = Document(
            id=point_id,
            page_content="unchanged",
            metadata={
                "title": "new",
                "_index": {
                    "run_id": "current",
                    "content_hash": self.content_hash("unchanged"),
                    "embedding_fingerprint": "same",
                },
            },
        )

        upserted = indexer.upsert_documents([document])
        stored = client.retrieve("docs", [point_id], with_vectors=True)[0]

        self.assertEqual([], upserted)
        self.assertEqual([], embeddings.document_calls)
        self.assertEqual("new", stored.payload["metadata"]["title"])
        self.assertEqual("current", stored.payload["metadata"]["_index"]["run_id"])
        self.assertEqual(original_vector, stored.vector)

    def test_changed_content_is_embedded_and_upserted(self):
        client = QdrantClient(":memory:")
        client.create_collection("docs", vectors_config={"dense": VectorParams(size=2, distance=Distance.COSINE)})
        point_id = "b8c8059b-ce28-5cff-95f1-fb58a679304f"
        client.upsert(
            "docs",
            [
                PointStruct(
                    id=point_id,
                    vector={"dense": [0.25, 0.75]},
                    payload={
                        "page_content": "old",
                        "metadata": {
                            "_index": {
                                "run_id": "old",
                                "content_hash": self.content_hash("old"),
                                "embedding_fingerprint": "same",
                            }
                        },
                    },
                )
            ],
        )
        embeddings = FakeEmbeddings()
        settings = IndexerSettings(_env_file=None, collection_name="docs", indexing_mode="dense")
        indexer = QdrantIndexer(settings, client=client, dense_embedding_model=embeddings)
        document = Document(
            id=point_id,
            page_content="changed",
            metadata={
                "_index": {
                    "run_id": "current",
                    "content_hash": self.content_hash("changed"),
                    "embedding_fingerprint": "same",
                }
            },
        )

        upserted = indexer.upsert_documents([document])

        self.assertEqual([point_id], upserted)
        self.assertIn(["changed"], embeddings.document_calls)

    def test_content_hash_not_page_content_decides_unchanged(self):
        client = QdrantClient(":memory:")
        client.create_collection("docs", vectors_config={"dense": VectorParams(size=2, distance=Distance.COSINE)})
        point_id = "b8c8059b-ce28-5cff-95f1-fb58a679304f"
        content_hash = self.content_hash("canonical content")
        client.upsert(
            "docs",
            [
                PointStruct(
                    id=point_id,
                    vector={"dense": [0.25, 0.75]},
                    payload={
                        "page_content": "old stored content",
                        "metadata": {
                            "_index": {
                                "run_id": "old",
                                "content_hash": content_hash,
                                "embedding_fingerprint": "same",
                            }
                        },
                    },
                )
            ],
        )
        embeddings = FakeEmbeddings()
        settings = IndexerSettings(_env_file=None, collection_name="docs", indexing_mode="dense")
        indexer = QdrantIndexer(settings, client=client, dense_embedding_model=embeddings)
        document = Document(
            id=point_id,
            page_content="new stored content",
            metadata={
                "_index": {
                    "run_id": "current",
                    "content_hash": content_hash,
                    "embedding_fingerprint": "same",
                }
            },
        )

        upserted = indexer.upsert_documents([document])
        stored = client.retrieve("docs", [point_id], with_payload=True, with_vectors=False)[0]

        self.assertEqual([], upserted)
        self.assertEqual([], embeddings.document_calls)
        self.assertEqual("new stored content", stored.payload["page_content"])

    def test_changed_embedding_fingerprint_forces_upsert(self):
        client = QdrantClient(":memory:")
        client.create_collection("docs", vectors_config={"dense": VectorParams(size=2, distance=Distance.COSINE)})
        point_id = "b8c8059b-ce28-5cff-95f1-fb58a679304f"
        client.upsert(
            "docs",
            [
                PointStruct(
                    id=point_id,
                    vector={"dense": [0.25, 0.75]},
                    payload={
                        "page_content": "same content",
                        "metadata": {
                            "_index": {
                                "run_id": "old",
                                "content_hash": self.content_hash("same content"),
                                "embedding_fingerprint": "old-model",
                            }
                        },
                    },
                )
            ],
        )
        embeddings = FakeEmbeddings()
        settings = IndexerSettings(_env_file=None, collection_name="docs", indexing_mode="dense")
        indexer = QdrantIndexer(settings, client=client, dense_embedding_model=embeddings)
        document = Document(
            id=point_id,
            page_content="same content",
            metadata={
                "_index": {
                    "run_id": "current",
                    "content_hash": self.content_hash("same content"),
                    "embedding_fingerprint": "new-model",
                }
            },
        )

        upserted = indexer.upsert_documents([document])

        self.assertEqual([point_id], upserted)
        self.assertIn(["same content"], embeddings.document_calls)

    def test_dense_upsert_and_prune_remove_stale_and_legacy_points(self):
        client = QdrantClient(":memory:")
        client.create_collection("docs", vectors_config={"dense": VectorParams(size=2, distance=Distance.COSINE)})
        client.upsert(
            "docs",
            [PointStruct(id=1, vector={"dense": [1.0, 1.0]}, payload={"metadata": {}})],
        )
        settings = IndexerSettings(_env_file=None, collection_name="docs", indexing_mode="dense")
        indexer = QdrantIndexer(settings, client=client, dense_embedding_model=FakeEmbeddings())
        document = Document(
            id="b8c8059b-ce28-5cff-95f1-fb58a679304f",
            page_content="current",
            metadata={"_index": {"run_id": "current"}},
        )

        indexer.upsert_documents([document])
        deleted = indexer.prune_stale("current")
        points, _ = client.scroll("docs", limit=10)

        self.assertEqual(1, deleted)
        self.assertEqual([document.id], [str(point.id) for point in points])

    def test_scoped_prune_only_removes_stale_points_from_configured_source_and_kbs(self):
        client = QdrantClient(":memory:")
        client.create_collection("docs", vectors_config={"dense": VectorParams(size=2, distance=Distance.COSINE)})
        seeded = [
            (1, {"source_id": "snow-kb", "knowledge_base_id": "kb-one", "_index": {"run_id": "old"}}),
            (2, {"source_id": "snow-kb", "knowledge_base_id": "kb-one", "_index": {"run_id": "current"}}),
            (3, {"source_id": "snow-kb", "knowledge_base_id": "other-kb", "_index": {"run_id": "old"}}),
            (4, {"source_id": "other-source", "knowledge_base_id": "kb-one", "_index": {"run_id": "old"}}),
        ]
        client.upsert(
            "docs",
            [
                PointStruct(
                    id=point_id,
                    vector={"dense": [1.0, 1.0]},
                    payload={"page_content": f"point {point_id}", "metadata": metadata},
                )
                for point_id, metadata in seeded
            ],
        )
        settings = IndexerSettings(_env_file=None, collection_name="docs", indexing_mode="dense")
        indexer = QdrantIndexer(settings, client=client, dense_embedding_model=FakeEmbeddings())

        deleted = indexer.prune_stale("current", source_id="snow-kb", knowledge_base_ids=["kb-one", "kb-two"])
        points, _ = client.scroll("docs", limit=10)

        self.assertEqual(1, deleted)
        self.assertEqual(["2", "3", "4"], sorted(str(point.id) for point in points))

    def test_incomplete_snapshot_prunes_stale_chunks_only_for_loaded_documents(self):
        client = QdrantClient(":memory:")
        client.create_collection("docs", vectors_config={"dense": VectorParams(size=2, distance=Distance.COSINE)})
        seeded = [
            (1, "loaded", 0, "current"),
            (2, "loaded", 1, "old"),
            (3, "skipped", 0, "old"),
            (4, "other", 0, "old"),
        ]
        client.upsert(
            "docs",
            [
                PointStruct(
                    id=point_id,
                    vector={"dense": [1.0, 1.0]},
                    payload={
                        "page_content": f"point {point_id}",
                        "metadata": {
                            "source_id": "snow-kb",
                            "knowledge_base_id": "kb-one",
                            "_index": {
                                "run_id": run_id,
                                "source_document_id": document_id,
                                "chunk_index": chunk_index,
                            },
                        },
                    },
                )
                for point_id, document_id, chunk_index, run_id in seeded
            ],
        )
        settings = IndexerSettings(_env_file=None, collection_name="docs", indexing_mode="dense")
        indexer = QdrantIndexer(settings, client=client, dense_embedding_model=FakeEmbeddings())

        deleted = indexer.prune_stale(
            "current",
            source_id="snow-kb",
            knowledge_base_ids=["kb-one"],
            document_ids={"loaded"},
        )
        points, _ = client.scroll("docs", limit=10)

        self.assertEqual(1, deleted)
        self.assertEqual(["1", "3", "4"], sorted(str(point.id) for point in points))

    def test_document_id_pruning_without_source_scope_preserves_other_and_unattributed_points(self):
        client = QdrantClient(":memory:")
        client.create_collection("docs", vectors_config={"dense": VectorParams(size=2, distance=Distance.COSINE)})
        seeded = [
            (1, {"_index": {"run_id": "current", "source_document_id": "loaded"}}),
            (2, {"_index": {"run_id": "old", "source_document_id": "loaded"}}),
            (3, {"_index": {"run_id": "old", "source_document_id": "skipped"}}),
            (4, {"_index": {"run_id": "old"}}),
        ]
        client.upsert(
            "docs",
            [
                PointStruct(
                    id=point_id,
                    vector={"dense": [1.0, 1.0]},
                    payload={"page_content": f"point {point_id}", "metadata": metadata},
                )
                for point_id, metadata in seeded
            ],
        )
        settings = IndexerSettings(_env_file=None, collection_name="docs", indexing_mode="dense")
        indexer = QdrantIndexer(settings, client=client, dense_embedding_model=FakeEmbeddings())

        deleted = indexer.prune_stale("current", document_ids={"loaded"})
        points, _ = client.scroll("docs", limit=10)

        self.assertEqual(1, deleted)
        self.assertEqual(["1", "3", "4"], sorted(str(point.id) for point in points))

    def test_prune_with_no_document_ids_is_a_noop(self):
        client = QdrantClient(":memory:")
        client.create_collection("docs", vectors_config={"dense": VectorParams(size=2, distance=Distance.COSINE)})
        client.upsert(
            "docs",
            [
                PointStruct(
                    id=1,
                    vector={"dense": [1.0, 1.0]},
                    payload={"page_content": "preserve me", "metadata": {"_index": {"run_id": "old"}}},
                )
            ],
        )
        settings = IndexerSettings(_env_file=None, collection_name="docs", indexing_mode="dense")
        indexer = QdrantIndexer(settings, client=client, dense_embedding_model=FakeEmbeddings())

        self.assertEqual(0, indexer.prune_stale("current", document_ids=[]))
        points, _ = client.scroll("docs", limit=10)
        self.assertEqual(["1"], [str(point.id) for point in points])

    def test_prune_missing_collection_is_a_noop(self):
        settings = IndexerSettings(_env_file=None, collection_name="missing", indexing_mode="dense")
        indexer = QdrantIndexer(settings, client=QdrantClient(":memory:"), dense_embedding_model=FakeEmbeddings())
        self.assertEqual(0, indexer.prune_stale("run"))

    def test_hybrid_mode_creates_named_dense_and_sparse_vectors(self):
        client = QdrantClient(":memory:")
        settings = IndexerSettings(_env_file=None, collection_name="hybrid-docs", indexing_mode="hybrid")
        indexer = QdrantIndexer(
            settings,
            client=client,
            dense_embedding_model=FakeEmbeddings(),
            sparse_embedding_model=FakeSparseEmbeddings(),
        )
        document = Document(
            id="b8c8059b-ce28-5cff-95f1-fb58a679304f",
            page_content="hybrid content",
            metadata={"_index": {"run_id": "current"}},
        )

        indexer.upsert_documents([document])
        params = client.get_collection("hybrid-docs").config.params

        self.assertIn("dense", params.vectors)
        self.assertIn("sparse", params.sparse_vectors)


if __name__ == "__main__":
    unittest.main()
