from collections.abc import Iterable
from typing import Protocol

from langchain_core.documents import Document


class DocumentSource(Protocol):
    """Source adapter. Set snapshot_complete to False when documents were skipped to prevent pruning."""

    def load_documents(self) -> Iterable[Document]:
        """Yield canonical documents, normally as a complete authoritative snapshot."""
        ...
