"""Yield numbered, bounded passages without reading an upload into memory."""
import csv
import os
import re
import shutil
import subprocess
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pypdfium2 as pdf
from openpyxl import load_workbook
from PIL import Image, ImageSequence

from .vision import MAX_EDGE, VisualReader

IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
OFFICE_TYPES = {".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx"}
ALLOWED_EXTENSIONS = IMAGE_TYPES | OFFICE_TYPES | {".txt", ".csv", ".pdf", ".md", ".markdown"}
BLOCK_SIZE = 16_384


def _text_pages(stream, markdown):
    number, block = 1, ""
    while line := stream.readline(BLOCK_SIZE):
        if markdown and re.match(r"^#{1,6}\s+", line) and block.strip():
            yield number, block
            number, block = number + 1, ""
        block += line
        if len(block) >= BLOCK_SIZE:
            yield number, block
            number, block = number + 1, ""
    if block.strip():
        yield number, block


def _table_pages(rows, sheet):
    headers = []
    block = []
    length = 0
    for row_no, values in enumerate(rows, 1):
        cells = [str(value).strip() if value is not None else "" for value in values]
        if not any(cells):
            continue
        if not headers:
            headers = cells
            row = f"{sheet} first row contains " + " | ".join(cells)
        else:
            pairs = []
            for i, value in enumerate(cells):
                if value:
                    label = headers[i] if i < len(headers) and headers[i] else f"column {i+1}"
                    pairs.append(f"{label} = {value}")
            row = f"{sheet} row {row_no} contains " + " | ".join(pairs)
        block.append(row + ".")
        length += len(row)
        if length >= BLOCK_SIZE or len(block) >= 100:
            yield "\n".join(block)
            block, length = [], 0
    if block:
        yield "\n".join(block)


def _csv_rows(stream):
    # Bound malformed quoted records and oversized physical lines.
    def lines():
        while line := stream.readline(2**20 + 1):
            if len(line) > 2**20:
                raise ValueError("A CSV line exceeds 1 MB.")
            yield line

    sample = stream.read(8192)
    stream.seek(0)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    yield from csv.reader(lines(), dialect)


def _needs_vision(page, native):
    if not native or len(re.findall(r"\S[ \t]{2,}\S", native)) >= 3:
        return True
    # Ignore isolated rules and small decorations on text pages.
    kinds = [pdf.raw.FPDF_PAGEOBJ_IMAGE, pdf.raw.FPDF_PAGEOBJ_PATH, pdf.raw.FPDF_PAGEOBJ_SHADING]
    paths = 0
    for obj in page.get_objects(filter=kinds):
        if obj.type == pdf.raw.FPDF_PAGEOBJ_PATH:
            paths += 1
            if paths >= 4:
                return True
        else:
            left, bottom, right, top = obj.get_bounds()
            if abs(right - left) * abs(top - bottom) >= 32 * 32:
                return True
    return False


def _pdf_pages(path, reader, *, figures_only=False):
    with pdf.PdfDocument(path) as document:
        # Keep only page numbers between passes, never a list of rendered images.
        visuals = []
        for index in range(len(document)):
            if not figures_only:
                reader.progress("text", index + 1, len(document))
            with closing(document[index]) as page:
                with closing(page.get_textpage()) as textpage:
                    native = textpage.get_text_bounded().strip()
                if _needs_vision(page, native):
                    visuals.append(index)
            if native and not figures_only:
                yield index + 1, re.sub(r"(?<=\w)-\s*\n\s*(?=[a-z])", "", native)

        for number, index in enumerate(visuals, 1):
            reader.progress("visual", number, len(visuals))
            with closing(document[index]) as page:
                with closing(page.get_textpage()) as textpage:
                    native = textpage.get_text_bounded().strip()
                scale = min(3, MAX_EDGE / max(1, *page.get_size()))
                with closing(page.render(scale=scale)) as bitmap:
                    image = bitmap.to_pil().copy()
            visual = reader.read(image, native)
            if visual or not figures_only:
                yield index + 1, visual


@contextmanager
def _convert(path, target):
    """Use a fresh office profile and keep conversion separate from the upload volume."""
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        source = folder / ("source" + path.suffix.lower())
        shutil.copyfile(path, source)
        profile = (folder / "profile").as_uri()
        options = {}
        if os.name == "posix":
            if os.getuid() == 0:
                os.chown(folder, 65534, 65534)
                options.update(user=65534, group=65534, extra_groups=[])
            options["env"] = {"HOME": temp, "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
        try:
            subprocess.run(
                ["soffice", "-env:UserInstallation=" + profile, "--headless", "--norestore",
                 "--convert-to", target, "--outdir", temp, str(source)],
                check=True, timeout=600, capture_output=True, **options,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("Office conversion failed. Check LibreOffice and the input file.") from exc
        converted = source.with_suffix("." + target)
        if not converted.is_file() or converted.is_symlink():
            raise ValueError("Cannot open this Office file. Check for corruption or password protection.")
        yield converted


def _workbook_pages(path, reader):
    page = 0
    with closing(load_workbook(path, read_only=True, data_only=True, keep_links=False)) as workbook:
        for sheet in workbook.worksheets:
            sheet.reset_dimensions()
            for text in _table_pages(sheet.values, f"Sheet {sheet.title}"):
                page += 1
                yield page, text
    with ZipFile(path) as archive:
        graphics = any(name.startswith(("xl/drawings/", "xl/charts/", "xl/media/")) for name in archive.namelist())
    if graphics:
        reader.progress("visual", 0, None)
        try:
            with _convert(path, "pdf") as rendered:
                for source, text in _pdf_pages(rendered, reader, figures_only=True):
                    page += 1
                    yield page, f"Workbook visual on printed page {source}. {text}"
        except (ValueError, pdf.PdfiumError):
            reader.warnings.add("Spreadsheet values are available but some visuals could not be rendered.")


def extract_pages(path: Path, filename: str, reader=None):
    reader = reader or VisualReader()
    suffix = Path(filename).suffix.lower()
    if suffix in {".txt", ".md", ".markdown", ".csv"}:
        with path.open("rb") as raw:
            sample = raw.read(4096)
        encoding = "utf-16" if sample.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        if encoding != "utf-16" and b"\x00" in sample:
            raise ValueError("Expected a text file encoded as UTF-8 or UTF-16.")
        with path.open(encoding=encoding, newline="") as stream:
            if suffix == ".csv":
                yield from enumerate(_table_pages(_csv_rows(stream), "Table"), 1)
            else:
                yield from _text_pages(stream, suffix != ".txt")
    elif suffix in IMAGE_TYPES:
        with Image.open(path) as image:
            for index, frame in enumerate(ImageSequence.Iterator(image), 1):
                if frame.width * frame.height > 80_000_000:
                    raise ValueError("Image exceeds 80 megapixels. Resize the image and try again.")
                reader.progress("visual", index, image.n_frames if suffix in {".tif", ".tiff"} else 1)
                yield index, reader.read(frame.copy())
                if suffix not in {".tif", ".tiff"}:
                    break
    elif suffix == ".pdf":
        yield from _pdf_pages(path, reader)
    elif suffix in OFFICE_TYPES:
        if suffix.endswith("x"):
            with ZipFile(path) as archive:
                if sum(entry.file_size for entry in archive.infolist()) > 4 * 1024**3:
                    raise ValueError("Office file expands beyond 4 GB. Split it into smaller files.")
        if suffix == ".xlsx":
            yield from _workbook_pages(path, reader)
        elif suffix == ".xls":
            with _convert(path, "xlsx") as workbook:
                yield from _workbook_pages(workbook, reader)
        else:
            with _convert(path, "pdf") as rendered:
                yield from _pdf_pages(rendered, reader)
    else:
        raise ValueError("Unsupported file format.")
