from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..dependencies import authenticated_user, get_db
from ..extraction import ALLOWED_EXTENSIONS
from ..models import Document, User
from ..schemas import SearchRequest
from ..services import document_progress, search_notes

router = APIRouter()
MAX_UPLOAD_BYTES = 1024 ** 3
TOO_LARGE = "Files must be 1 GB or smaller."


@router.get("/documents")
def list_documents(db: Session = Depends(get_db), user: User = Depends(authenticated_user)):
    documents = db.scalars(
        select(Document)
        .where(Document.user_id == user.id)
        .order_by(Document.created_at.desc())
    ).all()
    return [
        {"id": doc.id, "name": doc.name, "status": "ready" if doc.status == "enhancing" else doc.status,
         "progress": document_progress(doc), "error": doc.error,
         "created_at": doc.created_at.isoformat()}
        for doc in documents
    ]


def _save_document(db, user_id, name, temp):
    document = Document(user_id=user_id, name=name, status="processing")
    db.add(document)
    db.flush()
    path = temp.with_name(f"{user_id}-{document.id}{Path(name).suffix.lower()}")
    temp.replace(path)
    try:
        db.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {"id": document.id, "name": name, "status": "processing"}


async def _store(request, db, user_id, filename, chunks):
    name = Path(filename.replace("\\", "/")).name
    if len(name) > 255 or any(ord(c) < 32 for c in name):
        raise HTTPException(400, "Invalid filename.")
    if Path(name).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise HTTPException(415, "Choose a PDF, Word, Excel, PowerPoint, text, CSV or image file.")

    temp = None
    try:
        with NamedTemporaryFile(dir=settings.upload_dir, suffix=".part", delete=False) as output:
            temp = Path(output.name)
            size = 0
            async for chunk in chunks:
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, TOO_LARGE)
                await run_in_threadpool(output.write, chunk)
            if not size:
                raise HTTPException(400, "The file is empty.")
        result = await run_in_threadpool(_save_document, db, user_id, name, temp)
        request.app.state.ingest.set()
        return result
    except OSError as exc:
        raise HTTPException(507, "Could not save the upload. Check available disk space.") from exc
    finally:
        if temp:
            temp.unlink(missing_ok=True)


@router.put("/documents")
async def stream_document(
    request: Request, filename: str, db: Session = Depends(get_db), user: User = Depends(authenticated_user),
):
    if int(request.headers.get("content-length", 0)) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, TOO_LARGE)
    user_id = user.id
    db.rollback()  # Release the authentication connection during the upload.
    return await _store(request, db, user_id, filename, request.stream())


@router.post("/documents")
async def upload_document(
    request: Request, db: Session = Depends(get_db), user: User = Depends(authenticated_user),
):
    """Keep multipart clients compatible and bound their temporary disk usage."""
    user_id = user.id
    db.rollback()
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise HTTPException(415, "Expected multipart form data.")
    limit = MAX_UPLOAD_BYTES + 64 * 1024
    if int(request.headers.get("content-length", 0)) > limit:
        raise HTTPException(413, TOO_LARGE)

    async def bounded_body():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise MultiPartException(TOO_LARGE)
            yield chunk

    try:
        form = await MultiPartParser(request.headers, bounded_body(), max_files=1, max_fields=0).parse()
    except MultiPartException as exc:
        raise HTTPException(413 if exc.message == TOO_LARGE else 400, exc.message) from exc
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile) or not file.filename:
            raise HTTPException(422, "Missing file.")
        if file.size and file.size > MAX_UPLOAD_BYTES:
            raise HTTPException(413, TOO_LARGE)

        async def chunks():
            while chunk := await file.read(1024 * 1024):
                yield chunk

        return await _store(request, db, user_id, file.filename, chunks())
    finally:
        await form.close()


@router.delete("/documents/{document_id}")
def delete_document(
    document_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(authenticated_user),
):
    document = db.scalar(
        select(Document).where(Document.id == document_id, Document.user_id == user.id)
    )
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")

    path = Path(settings.upload_dir) / f"{user.id}-{document.id}{Path(document.name).suffix.lower()}"
    db.delete(document)
    db.commit()
    path.unlink(missing_ok=True)
    return {"deleted": True, "id": document_id}


@router.post("/tools/search")
def search_tool(
    data: SearchRequest,
    db: Session = Depends(get_db),
    user: User = Depends(authenticated_user),
):
    results = search_notes(db, user.id, data.query)
    db.commit()  # Complete any database work associated with this search request.
    return {"results": results}
