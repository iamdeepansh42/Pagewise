import logging
import re
import unicodedata
from pathlib import Path
from threading import Event

from sqlalchemy import case, delete, func, insert, select, update
from sqlalchemy.orm import Session

from .config import settings
from .extraction import extract_pages
from .gemini import gemini_client, record_usage
from .local_notes import clean_note_text
from .models import Document, NoteChunk
from .vision import VisualReader

logger = logging.getLogger(__name__)


_SEARCH_STOP_WORDS = set("""
about after again also because before could does each from have into more most other
same some than that the their them then there these they this those through what when
where which while with would your and are was were will you not but its has had can may
who how why question questions answer answers correct option options choice choices
""".split())


def _clean_indexed_text(text: str, filename: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return clean_note_text(text) if filename.lower().endswith(".pdf") else text


def split_chunks(text: str, size: int = 1400, overlap: int = 180):
    """Limit characters even for long URLs, unbroken text and wide rows."""
    text = " ".join(text.replace("\x00", " ").split())
    start = 0
    while start < len(text):
        end = start + size
        if end >= len(text):
            yield text[start:]
            break
        boundary = text.rfind(" ", start + size // 2, end)
        if boundary > start:
            end = boundary
        yield text[start:end]
        start = max(start + 1, end - overlap)
        boundary = text.find(" ", start, end)
        if boundary >= 0:
            start = boundary + 1


def embed_many(texts: list[str], task_type: str = "RETRIEVAL_DOCUMENT") -> list[list[float]] | None:
    if not settings.gemini_enabled:
        return None
    response = gemini_client().models.embed_content(
        model=settings.gemini_embedding_model,
        contents=[text[:8000] for text in texts],
        config={
            "task_type": task_type,
            "output_dimensionality": settings.gemini_embedding_dimensions,
        },
    )
    vectors = [item.values for item in (response.embeddings or [])]
    if len(vectors) != len(texts) or any(
        len(vector) != settings.gemini_embedding_dimensions for vector in vectors
    ):
        raise RuntimeError("Gemini returned an embedding with an unexpected dimension")
    return vectors


def embed(
    text: str,
    db: Session | None = None,
    user_id: int | None = None,
    task_type: str = "RETRIEVAL_DOCUMENT",
) -> list[float] | None:
    vectors = embed_many([text], task_type=task_type)
    return vectors[0] if vectors else None


# The bundled API runs a single ingestion worker. Only display progress is transient.
_progress: dict[int, str] = {}
SEARCHABLE = ("ready", "enhancing")


def document_progress(doc):
    if doc.status in ("processing", "enhancing"):
        return _progress.get(doc.id, "Queued")
    return None


class _DocumentRemoved(Exception):
    pass


def _embed_document(db, document_id, count):
    """Semantic search is optional. Native text and OCR are already searchable."""
    if not settings.gemini_enabled:
        return
    last_id = 0
    for start in range(0, count, 16):
        _progress[document_id] = f"Improving search {start + 1}/{count}"
        rows = db.execute(
            select(NoteChunk.id, NoteChunk.content)
            .where(NoteChunk.document_id == document_id, NoteChunk.id > last_id)
            .order_by(NoteChunk.id).limit(16)
        ).all()
        db.commit()
        if not rows:
            return
        try:
            vectors = embed_many([row.content for row in rows])
        except Exception as exc:
            logger.warning("Using lexical search for document %s (%s)", document_id, type(exc).__name__)
            return
        if not vectors:
            return
        db.execute(update(NoteChunk), [
            dict(id=row.id, embedding=vector, embedding_model=settings.embedding_signature)
            for row, vector in zip(rows, vectors)
        ])
        db.commit()
        last_id = rows[-1].id
        yield


def process_document(document_id: int, path: Path, filename: str, factory):
    for _ in _index_steps(document_id, path, filename, factory):
        pass


def _index_steps(document_id, path, filename, factory):
    batch = []
    count = 0
    published = False
    visual_pass = False
    with factory() as db:
        chunks = delete(NoteChunk).where(NoteChunk.document_id == document_id)

        def flush():
            if batch:
                db.execute(insert(NoteChunk), batch)
                batch.clear()
            for usage in reader.usage:
                record_usage(db, doc.user_id, settings.gemini_model, usage)
            reader.usage.clear()
            db.commit()

        def publish():
            nonlocal published
            if count and not published:
                doc.status = "enhancing"
                published = True
            flush()

        def progress(stage, current, total):
            nonlocal visual_pass
            label = "Reading pages" if stage == "text" else "Analyzing visuals"
            _progress[document_id] = f"{label} {current}/{total}" if total else label
            if stage == "visual":
                visual_pass = True
                if not db.scalar(select(Document.id).where(Document.id == document_id)):
                    raise _DocumentRemoved
                publish()

        reader = VisualReader(progress)
        try:
            doc = db.get(Document, document_id)
            if not doc or doc.status not in ("processing", "enhancing"):
                return
            _progress[document_id] = "Opening file"
            doc.status = "processing"
            db.execute(chunks)
            db.commit()
            for page, text in extract_pages(path, filename, reader):
                for content in split_chunks(text):
                    batch.append(dict(document_id=document_id, page=page, content=content))
                    count += 1
                    if len(batch) >= 256:
                        flush()
                if visual_pass:
                    publish()
                    yield
                elif page % 100 == 0:
                    if not db.scalar(select(Document.id).where(Document.id == document_id)):
                        return
                    db.commit()
                    yield
            publish()
            if count:
                yield from _embed_document(db, document_id, count)
            doc.status = "ready" if count else "failed"
            doc.error = " ".join(sorted(reader.warnings)) or None
            if not count:
                doc.error = "No readable content found. " + (doc.error or "Check the file or scan quality.")
            db.commit()
        except _DocumentRemoved:
            return
        except Exception as exc:
            db.rollback()
            logger.warning("Document %s processing error (%s)", document_id, type(exc).__name__)
            doc = db.get(Document, document_id, populate_existing=True)
            if doc:
                if doc.status == "enhancing":
                    doc.status = "ready"
                    doc.error = "Text is ready. Some visuals or search features could not be processed."
                else:
                    db.execute(chunks)
                    doc.status = "failed"
                    doc.error = str(exc)[:240] if type(exc) is ValueError else (
                        "Could not read the file. Check its format, encoding or password protection."
                    )
                db.commit()
        finally:
            _progress.pop(document_id, None)


def ingestion_worker(wake: Event, stop: Event, factory):
    """Interleave uploads between expensive pages without using PDFium concurrently."""
    active = {}
    while not stop.is_set():
        wake.clear()
        try:
            if len(active) < 3:
                with factory() as db:
                    pending = db.scalars(
                        select(Document)
                        .where(Document.status.in_(("processing", "enhancing")),
                               Document.id.not_in(list(active)))
                        .order_by(Document.id).limit(3 - len(active))
                    ).all()
                for doc in pending:
                    path = Path(settings.upload_dir) / f"{doc.user_id}-{doc.id}{Path(doc.name).suffix.lower()}"
                    active[doc.id] = _index_steps(doc.id, path, doc.name, factory)
            if active:
                for doc_id in list(active):
                    try:
                        next(active[doc_id])
                    except StopIteration:
                        del active[doc_id]
                continue
        except Exception:
            logger.exception("Could not fetch or finalize pending document")
        wake.wait(15)
    for steps in active.values():
        steps.close()


def search_notes(db: Session, user_id: int, query: str, limit: int = 5):
    base_query = select(NoteChunk, Document.name).join(Document).where(
        Document.user_id == user_id, Document.status.in_(SEARCHABLE)
    )
    has_notes = db.scalar(
        select(NoteChunk.id).join(Document).where(
            Document.user_id == user_id, Document.status.in_(SEARCHABLE)
        ).limit(1)
    )
    if has_notes is None:
        return []

    # During enrichment an older vector match can hide a newly uploaded source.
    # Search all available text directly until the new vectors are complete.
    enhancing = db.scalar(select(Document.id).where(
        Document.user_id == user_id, Document.status == "enhancing"
    ).limit(1))
    try:
        q_embedding = None if enhancing else embed(query, db, user_id, task_type="RETRIEVAL_QUERY")
    except Exception as exc:
        logger.warning(
            "Gemini query embedding failed (type=%s, status=%s); using lexical search",
            type(exc).__name__, getattr(exc, "code", None),
        )
        q_embedding = None
    if q_embedding:
        distance = NoteChunk.embedding.cosine_distance(q_embedding)
        rows = db.execute(
            base_query
            .where(
                NoteChunk.embedding.is_not(None),
                NoteChunk.embedding_model == settings.embedding_signature,
                distance <= 0.55,
            )
            .order_by(distance)
            .limit(limit)
        ).all()
        if rows:
            return _as_contexts(rows)

    # Lexical fallback is also used when embedding search finds no close matches.
    terms = {
        term for term in re.findall(r"\w+", query.lower())
        if (len(term) > 2 or term.isdigit()) and term not in _SEARCH_STOP_WORDS
    }
    if not terms:
        return []
    score = sum(
        case((func.lower(NoteChunk.content).contains(term), 1), else_=0)
        for term in terms
    )
    rows = db.execute(
        base_query.where(score > 0).order_by(score.desc()).limit(limit)
    ).all()
    return _as_contexts(rows)


def _as_contexts(rows):
    return [
        {"document": name, "page": chunk.page, "content": _clean_indexed_text(chunk.content, name)}
        for chunk, name in rows
    ]


def _merge_overlapping_chunks(previous: str, current: str, max_overlap_words: int = 60) -> str:
    """Rejoin adjacent overlapping chunks without repeating their shared words."""
    previous_words = previous.split()
    current_words = current.split()
    max_overlap = min(max_overlap_words, len(previous_words), len(current_words))
    for overlap in range(max_overlap, 0, -1):
        left = [word.casefold() for word in previous_words[-overlap:]]
        right = [word.casefold() for word in current_words[:overlap]]
        if left == right:
            return " ".join(previous_words + current_words[overlap:])
    return f"{previous} {current}".strip()


def summary_notes(db: Session, user_id: int, max_chunks: int = 240):
    """Bound quiz and summary inputs, sampling across very large libraries."""
    ready = (Document.user_id == user_id, Document.status.in_(SEARCHABLE))
    total = db.scalar(select(func.count(NoteChunk.id)).join(Document).where(*ready))
    step = max(1, (total + max_chunks - 1) // max_chunks)
    query = select(NoteChunk.content, NoteChunk.page, Document.id, Document.name).join(Document).where(*ready)
    if step > 1:
        numbered = select(
            NoteChunk.id, func.row_number().over(order_by=(Document.id, NoteChunk.id)).label("position")
        ).join(Document).where(*ready).subquery()
        query = query.where(NoteChunk.id.in_(
            select(numbered.c.id).where(
                ((numbered.c.position - 1) % step == 0) | (numbered.c.position == total)
            )
        ))
    rows = db.execute(
        query.order_by(Document.id, NoteChunk.page, NoteChunk.id)
    ).yield_per(100)
    pages: list[dict] = []
    current_key = None
    current_content = ""
    for raw, page, document_id, name in rows:
        key = (document_id, page)
        if current_key is not None and key != current_key:
            pages.append({"document": current_name, "page": current_key[1], "content": current_content})
            current_content = ""
        if key != current_key:
            current_key = key
            current_name = name
        content = _clean_indexed_text(raw, name)
        current_content = _merge_overlapping_chunks(current_content, content) if current_content else content
    if current_key is not None:
        pages.append({"document": current_name, "page": current_key[1], "content": current_content})
    return pages, step > 1
