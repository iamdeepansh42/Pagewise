"""Regenerate stored note vectors with the configured Gemini embedder.

Run after changing embedding providers with:
    docker compose exec api python -m app.reindex_embeddings
"""

import logging

from sqlalchemy import or_, select

from .config import settings
from .db import SessionLocal
from .gemini import failure_reason
from .models import NoteChunk
from .services import embed_many

logger = logging.getLogger(__name__)
BATCH_SIZE = 16


def reindex_embeddings() -> int:
    if not settings.gemini_enabled:
        raise RuntimeError("Set GEMINI_API_KEY before reindexing note vectors")

    db = SessionLocal()
    updated = 0
    try:
        while True:
            chunks = db.scalars(
                select(NoteChunk)
                .where(or_(
                    NoteChunk.embedding.is_(None),
                    NoteChunk.embedding_model.is_(None),
                    NoteChunk.embedding_model != settings.embedding_signature,
                ))
                .order_by(NoteChunk.id)
                .limit(BATCH_SIZE)
            ).all()
            if not chunks:
                break

            vectors = embed_many([chunk.content for chunk in chunks]) or []
            if len(vectors) != len(chunks):
                raise RuntimeError("Gemini returned a different number of vectors than input chunks")
            for chunk, vector in zip(chunks, vectors):
                if len(vector) != settings.gemini_embedding_dimensions:
                    raise RuntimeError("Gemini returned an embedding with an unexpected dimension")
                chunk.embedding = vector
                chunk.embedding_model = settings.embedding_signature
            db.commit()
            updated += len(chunks)
            logger.info("Reindexed %s note chunks with Gemini", updated)
        return updated
    except Exception as exc:
        db.rollback()
        logger.warning("Gemini note reindex stopped: %s; rerun the command to continue", failure_reason(exc))
        raise
    finally:
        db.close()


if __name__ == "__main__":
    count = reindex_embeddings()
    print(f"Gemini embeddings generated for {count} note chunks.")
