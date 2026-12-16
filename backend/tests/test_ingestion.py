import json
import os
import shutil
from threading import Event, Thread
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import services, vision
from app.config import settings
from app.db import Base
from app.dependencies import authenticated_user, get_db
from app.extraction import _convert, extract_pages
from app.local_notes import local_answer, local_summary, make_local_quiz
from app.models import Document, NoteChunk
from app.routers import chat, documents


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))


@pytest.fixture
def factory():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def client(factory):
    api = FastAPI()
    api.include_router(documents.router)
    api.include_router(chat.router)
    api.state.ingest = Event()

    def sessions():
        with factory() as db:
            yield db

    api.dependency_overrides[get_db] = sessions
    api.dependency_overrides[authenticated_user] = lambda: SimpleNamespace(id=1)
    with TestClient(api) as test_client:
        yield test_client


def test_upload_limits_and_cleanup(client, monkeypatch, tmp_path):
    assert documents.MAX_UPLOAD_BYTES == 1024**3
    monkeypatch.setattr(documents, "MAX_UPLOAD_BYTES", 10)
    assert client.put("/documents?filename=file.exe", content=b"abc").status_code == 415
    assert client.put("/documents?filename=test.txt", content=b"").status_code == 400
    assert client.put("/documents?filename=test.txt", content=b"x"*11).status_code == 413
    assert client.put("/documents?filename=test.txt", content=iter([b"0"*6, b"1"*5])).status_code == 413
    assert client.post("/documents", files={"file": ("x.pdf", b"x"*11)}).status_code == 413
    assert not list(tmp_path.iterdir())
    assert client.get("/documents").json() == []
    assert client.put("/documents?filename=test.TXT", content=b"abcde"*2).status_code == 200
    assert client.post("/documents", files={"file": ("x.md", b"0123456789")}).status_code == 200
    assert len(list(tmp_path.iterdir())) == 2


def test_index_and_chat_sources(factory, client, tmp_path):
    content = b'Country,Capital,Population\nFrance,Paris,2100000\nCanada,Ottawa,1000000\n'
    result = client.post("/documents", files={"file": ("places.csv", content)}).json()
    assert result["status"] == "processing"
    path = tmp_path / "1-1.csv"
    assert path.read_bytes() == content
    services.process_document(1, path, "places.csv", factory)
    assert client.get("/documents").json()[0]["status"] == "ready"
    with factory() as db:
        assert not services.search_notes(db, 2, "France")
        hits = services.search_notes(db, 1, "France")
        assert "Capital = Paris" in local_answer("France", hits)
        pages, sampled = services.summary_notes(db, 1)
        assert not sampled and "France" in local_summary(pages)
        assert make_local_quiz(pages)["questions"]
    assert client.delete("/documents/1").status_code == 200
    assert not path.exists()


def test_worker_to_chat_stream(client, factory, monkeypatch):
    monkeypatch.setattr(chat, "SessionLocal", factory)
    wake, stop = client.app.state.ingest, Event()
    payload = b"Photovoltaic panels convert sunlight into electric energy using semiconductor materials."
    assert client.put("/documents?filename=solar.txt", content=payload).status_code == 200
    # Stop after the first job and wait for its transaction before reading in-memory SQLite.
    process = services._index_steps
    def one_job(*args):
        try:
            yield from process(*args)
        finally:
            stop.set()
    monkeypatch.setattr(services, "_index_steps", one_job)
    worker = Thread(target=services.ingestion_worker, args=(wake, stop, factory), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive()
    assert client.get("/documents").json()[0]["status"] == "ready"
    for message in ("What do photovoltaic panels do?", "Summarize my notes", "Quiz me"):
        response = client.post("/chat/stream", json={"message": message})
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        assert events[-1]["ok"]
        assert events[0]["citations"] == [{"document": "solar.txt", "page": 1}]
        if message == "Quiz me":
            assert any(event.get("questions") for event in events)
        else:
            assert "sunlight" in "".join(event.get("text", "") for event in events)


def test_spreadsheet_and_text(tmp_path):
    book = Workbook()
    book.active.append(["Month", "Revenue"])
    book.active.append(["June", 123])
    book.create_sheet("Cities").append(["Tokyo"])
    path = tmp_path / "work.xlsx"
    book.save(path)
    pages = list(extract_pages(path, path.name))
    assert "Revenue = 123" in pages[0][1]
    assert "Cities" in pages[1][1] and "Tokyo" in pages[1][1]
    path = tmp_path / "a.md"
    path.write_text("# First\nabc\n# Second\nxyz", encoding="utf-8")
    assert len(list(extract_pages(path, path.name))) == 2
    path.write_text("A"*50000, encoding="utf-8")
    assert max(len(chunk) for _, text in extract_pages(path, "a.txt")
               for chunk in services.split_chunks(text)) <= 1400


def test_text_searchable_before_vision_and_embedding(factory, client, tmp_path, monkeypatch):
    client.put("/documents?filename=chapter.pdf", content=b"test")
    monkeypatch.setattr(settings, "gemini_api_key", "mock")
    def pages(path, filename, reader):
        yield 1, "Natural resources include soil and water."
        reader.progress("visual", 1, 2)
        doc = client.get("/documents").json()[0]
        assert doc["status"] == "ready" and doc["progress"] == "Analyzing visuals 1/2"
        with factory() as db:
            assert services.search_notes(db, 1, "soil")
        yield 1, "The diagram shows groundwater."
        reader.progress("visual", 2, 2)
        yield 2, "Surface water flows into rivers."
    monkeypatch.setattr(services, "extract_pages", pages)
    monkeypatch.setattr(services, "embed_many", lambda texts: [[0.1] * 1536 for _ in texts])
    services.process_document(1, tmp_path / "1-1.pdf", "chapter.pdf", factory)
    doc = client.get("/documents").json()[0]
    assert doc["status"] == "ready" and not doc["progress"] and not doc["error"]
    with factory() as db:
        assert len(db.scalars(select(NoteChunk).where(NoteChunk.embedding.is_not(None))).all()) == 3


def test_visual_outage_does_not_retry_every_page(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "mock")
    calls = []
    def offline_model(**kwargs):
        calls.append(kwargs)
        raise TimeoutError
    monkeypatch.setattr(vision, "gemini_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=offline_model)))
    monkeypatch.setattr(vision, "_ocr", lambda data: "Readable scan")
    reader = vision.VisualReader()
    for _ in range(3):
        assert reader.read(Image.new("RGB", (40, 40))) == "Readable scan"
    assert len(calls) == 1 and reader.warnings


def test_visual_evidence_in_search_summary_and_quiz(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "mock")
    caption = "The chart shows revenue rising from ten dollars in January to twenty dollars in March."
    def describe(**kwargs):
        assert kwargs["contents"][1].inline_data.data.startswith(b"\xff\xd8")
        return SimpleNamespace(text=caption)
    monkeypatch.setattr(vision, "gemini_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=describe)))
    monkeypatch.setattr(services, "embed_many", lambda *args, **kwargs: None)
    for ext in ("png", "pdf"):
        path = tmp_path / f"chart.{ext}"
        Image.new("RGB", (320, 180), "white").save(path)
        with factory() as db:
            doc = Document(user_id=1, name=path.name, status="processing")
            db.add(doc)
            db.commit()
        services.process_document(doc.id, path, path.name, factory)
    with factory() as db:
        pages, _ = services.summary_notes(db, 1)
        assert len(pages) == 2
        assert all(caption in page["content"] and page["page"] == 1 for page in pages)
        assert "revenue" in services.search_notes(db, 1, "revenue")[0]["content"]
        assert caption in local_summary(pages)
        assert make_local_quiz(pages)["questions"]


def test_interrupted_processing_cleanup_and_sampling(client, factory, tmp_path):
    payload = ("energy conservation " * 30000).encode()
    client.put("/documents?filename=big.txt", content=payload)
    path = tmp_path / "1-1.txt"
    with factory() as db:
        db.add(NoteChunk(document_id=1, content="old partial batch", page=1))
        db.commit()
    services.process_document(1, path, path.name, factory)
    with factory() as db:
        assert not db.scalar(select(NoteChunk).where(NoteChunk.content == "old partial batch"))
        pages, sampled = services.summary_notes(db, 1, 5)
        assert sampled and len(pages) <= 6 and pages[0]["page"] == 1
    client.put("/documents?filename=bad.txt", content=payload + b"\xff")
    services.process_document(2, tmp_path / "1-2.txt", "bad.txt", factory)
    with factory() as db:
        assert db.get(Document, 2).status == "failed"
        assert not db.scalar(select(NoteChunk).where(NoteChunk.document_id == 2))


@pytest.mark.skipif(not shutil.which("tesseract"), reason="Docker OCR tools required")
def test_scan_and_image_ocr(tmp_path):
    image = Image.new("RGB", (1000, 350), "white")
    draw = ImageDraw.Draw(image)
    draw.text((50, 110), "Solar energy powers plants", fill="black", font=ImageFont.load_default(size=52))
    for ext in ("jpg", "pdf", "tiff"):
        path = tmp_path / ("scan." + ext)
        image.save(path)
        assert "energy" in next(extract_pages(path, path.name))[1].lower()


@pytest.mark.skipif(not shutil.which("soffice"), reason="Docker LibreOffice required")
def test_office_conversion(tmp_path, monkeypatch):
    monkeypatch.setattr(vision, "_ocr", lambda _: "")
    rtf = tmp_path / "word.rtf"
    rtf.write_text(r"{\rtf1\ansi Planetary rotation}", encoding="ascii")
    for ext in ("doc", "docx"):
        with _convert(rtf, ext) as file:
            assert "Planetary" in next(extract_pages(file, file.name))[1]
    sheet = tmp_path / "table.xlsx"
    book = Workbook()
    book.active.append(["Mars", 51])
    book.save(sheet)
    with _convert(sheet, "xls") as file:
        assert "Mars" in next(extract_pages(file, file.name))[1]
    slide = tmp_path / "slides.odp"
    with ZipFile(slide, "w") as archive:
        archive.writestr("mimetype", "application/vnd.oasis.opendocument.presentation")
        archive.writestr("META-INF/manifest.xml", """<manifest:manifest
          xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">
          <manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.presentation"/>
          <manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>
          </manifest:manifest>""")
        archive.writestr("content.xml", """<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
      xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
      xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
      xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0"
      office:mimetype="application/vnd.oasis.opendocument.presentation" office:version="1.2">
      <office:body><office:presentation><draw:page draw:name="Slide 1">
      <draw:frame svg:width="12cm" svg:height="4cm" svg:x="2cm" svg:y="3cm">
      <draw:text-box><text:p>Planetary motion</text:p></draw:text-box></draw:frame>
      </draw:page></office:presentation></office:body></office:document-content>""")
    for ext in ("ppt", "pptx"):
        with _convert(slide, ext) as file:
            assert "Planetary" in next(extract_pages(file, file.name))[1]


@pytest.mark.skipif(not os.getenv("TEST_GIB"), reason="Requires 1 GiB temporary space")
def test_full_upload_boundary(factory, tmp_path):
    import asyncio
    from httpx import ASGITransport, AsyncClient

    block = b" " * (1024 * 1024)
    async def body():
        for index in range(1024):
            yield (b"marker" + block[6:]) if index in (0, 1023) else block

    api = FastAPI()
    api.include_router(documents.router)
    api.state.ingest = Event()
    with factory() as db:
        api.dependency_overrides[get_db] = lambda: db
        api.dependency_overrides[authenticated_user] = lambda: SimpleNamespace(id=1)

        async def send():
            async with AsyncClient(transport=ASGITransport(app=api), base_url="http://local") as http:
                result = await http.put("/documents?filename=full.txt", content=body())
                assert result.status_code == 200
        asyncio.run(send())
    file = tmp_path / "1-1.txt"
    assert file.stat().st_size == 1024**3
    services.process_document(1, file, file.name, factory)
    with factory() as db:
        assert db.get(Document, 1).status == "ready"
        assert len(db.scalars(select(NoteChunk)).all()) == 2
