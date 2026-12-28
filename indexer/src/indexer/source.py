from collections.abc import Iterable
from typing import Protocol

from langchain_core.documents import Document


class DocumentSource(Protocol):
    """Source adapter. Incomplete snapshots only prune stale chunks for yielded documents."""

    def load_documents(self) -> Iterable[Document]:
        """Yield canonical documents, normally as a complete authoritative snapshot."""
        ...
