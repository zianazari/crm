"""Search index: one row per searchable record, kept in step by the worker's indexer.

The index is a read model only. It never decides access on its own terms: ``owner_ids``
holds the owners whose full-access scope may see the record (the same rule the record's
own API applies), and an empty list means every member of sales staff may see it
(organizations are shared reference data).
"""

import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, Index, String, Text, Uuid
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.modules.ai.client import EMBED_DIMS


class SearchDocument(Base):
    __tablename__ = "search_documents"
    __table_args__ = (
        Index(
            "ix_search_documents_name_key_trgm",
            "name_key",
            postgresql_using="gin",
            postgresql_ops={"name_key": "gin_trgm_ops"},
        ),
        Index("ix_search_documents_owner_ids", "owner_ids", postgresql_using="gin"),
        Index(
            "ix_search_documents_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    # customer, lead, organization, deal, ticket, note
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    ref_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    subtitle: Mapped[str | None] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    # Normalized name for trigram matching (see app.core.normalize.name_key).
    name_key: Mapped[str] = mapped_column(String(300))
    owner_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(Uuid))
    link: Mapped[str] = mapped_column(String(300))
    source_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    content_hash: Mapped[str] = mapped_column(String(64))
    # Filled in by the worker when an embedding model is configured.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBED_DIMS))
    embedded_model: Mapped[str | None] = mapped_column(String(100))
