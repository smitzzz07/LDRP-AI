import os
import uuid
from collections import OrderedDict
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic

import faiss
import pymupdf as fitz

from rag.embedding_model import encode_texts
from rag.performance import measure, record

try:
    import pytesseract
    from PIL import Image, ImageEnhance, ImageOps
    from io import BytesIO
except ImportError:
    pytesseract = None
    Image = None
    ImageEnhance = None
    ImageOps = None
    BytesIO = None


MAX_PDF_BYTES = 40 * 1024**2
_PDF_TTL = 3600
_PDF_CACHE_BYTES = 96 * 1024**2
_documents = OrderedDict()
_documents_by_content = {}
_document_lock = Lock()
_pdf_read_lock = Lock()
_upload_locks = tuple(Lock() for _ in range(8))
_document_bytes = 0


class PDFUnavailable(ValueError):
    """The selected upload is unavailable for this user."""


class PDFTooLarge(ValueError):
    """The upload exceeds the PDF processing budget."""


def configure_tesseract():
    """Find Tesseract on Windows and configure pytesseract if needed."""
    if pytesseract is None:
        return False

    # If Tesseract is already on PATH, pytesseract can use it directly.
    from shutil import which

    discovered = which("tesseract")
    if discovered:
        pytesseract.pytesseract.tesseract_cmd = discovered
        return True

    # Common Windows install locations, including per-user installations.
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Tesseract-OCR" / "tesseract.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Tesseract-OCR" / "tesseract.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Tesseract-OCR" / "tesseract.exe",
    ]

    for candidate in candidates:
        if candidate.is_file():
            pytesseract.pytesseract.tesseract_cmd = str(candidate)
            return True

    return False


def _ocr_page(page):
    """OCR one PDF page image with image enhancement for scanned documents."""
    if pytesseract is None or Image is None or BytesIO is None:
        raise RuntimeError(
            "This PDF appears to be scanned, but Python OCR packages are missing. "
            "Run: python -m pip install pytesseract Pillow"
        )

    if not configure_tesseract():
        raise RuntimeError(
            "This PDF appears to be scanned, but the Tesseract executable was not found. "
            "Install Tesseract OCR or configure its path in rag/pdf_chat.py."
        )

    # Render at high resolution to improve recognition of small text and marks.
    pixmap = page.get_pixmap(matrix=fitz.Matrix(3.5, 3.5), alpha=False)
    image = Image.open(BytesIO(pixmap.tobytes("png"))).convert("RGB")

    try:
        # Crop away large dark margins sometimes found in scanned PDFs.
        gray = ImageOps.grayscale(image)
        mask = gray.point(lambda pixel: 255 if pixel > 45 else 0)
        bbox = mask.getbbox()

        if bbox:
            left, top, right, bottom = bbox
            pad = 20
            bbox = (
                max(0, left - pad),
                max(0, top - pad),
                min(image.width, right + pad),
                min(image.height, bottom + pad),
            )
            cropped = image.crop(bbox)
            image.close()
            image = cropped

        processed = ImageOps.grayscale(image)
        processed = ImageOps.autocontrast(processed)
        processed = ImageEnhance.Contrast(processed).enhance(1.5)

        try:
            return pytesseract.image_to_string(
                processed,
                lang="eng",
                config="--psm 6",
                timeout=12,
            ).strip()
        except pytesseract.TesseractNotFoundError as exc:
            raise RuntimeError(
                "Tesseract OCR could not be launched. Check the Tesseract installation path."
            ) from exc
        except pytesseract.TesseractError as exc:
            raise RuntimeError(
                "Tesseract OCR failed. Check that English language data (eng) is installed."
            ) from exc
        finally:
            processed.close()
    finally:
        image.close()


def extract_pdf_text(pdf_path):
    """Extract selectable PDF text first; OCR pages that have little/no text."""
    pages = []

    with fitz.open(pdf_path) as document:
        if len(document) > 1000:
            raise PDFTooLarge("PDFs may contain up to 1,000 pages.")
        total_characters = 0

        for page_number, page in enumerate(document, start=1):
            text = (page.get_text("text") or "").strip()

            # Scanned pages usually return no text. A low character count can
            # also indicate a page that is mostly an image.
            if len(text) < 30:
                try:
                    ocr_text = _ocr_page(page)
                    if len(ocr_text) > len(text):
                        text = ocr_text
                except RuntimeError:
                    # If selectable text exists, preserve it even if OCR is
                    # unavailable. If no text exists, surface the OCR error.
                    if not text:
                        raise

            total_characters += len(text)
            if total_characters > 8_000_000:
                raise PDFTooLarge("This PDF contains too much text to index.")
            if text:
                pages.append({"page": page_number, "text": text})

    return pages


def create_chunks(pages, chunk_size=1000, overlap=150):
    chunks = []

    if chunk_size <= 0:
        raise ValueError("chunk_size must be greater than zero.")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be between zero and chunk_size - 1.")

    step = chunk_size - overlap

    for page_data in pages:
        text = page_data["text"]
        page_number = page_data["page"]

        for start in range(0, len(text), step):
            chunk_text = text[start:start + chunk_size].strip()
            if chunk_text:
                chunks.append({"text": chunk_text, "page": page_number})
            if start + chunk_size >= len(text):
                break

    return chunks


def _remove_document(document_id):
    global _document_bytes
    previous = _documents.pop(document_id)
    _document_bytes -= previous["bytes"]
    _documents_by_content.pop(previous["content_key"], None)


def _remove_oldest():
    _remove_document(next(iter(_documents)))


def upload_sessions():
    with _document_lock:
        _expire_documents(monotonic())
        return [{**item["metadata"], "user_id": item["owner"]} for item in reversed(_documents.values())]


def forget_upload(document_id):
    with _document_lock:
        _expire_documents(monotonic())
        if document_id not in _documents:
            return False
        _remove_document(document_id)
        return True


def _expire_documents(now):
    while _documents and next(iter(_documents.values()))["expires"] <= now:
        _remove_oldest()


def _touch(document_id, document, now):
    document["expires"] = now + _PDF_TTL
    _documents.move_to_end(document_id)


def _index_pdf(pdf_path):
    # PyMuPDF shares native state across documents and is not thread-safe.
    with _pdf_read_lock:
        pages = extract_pdf_text(pdf_path)
    chunks = create_chunks(pages)
    if not chunks:
        raise ValueError("No readable text was found in this PDF.")
    embeddings = encode_texts([chunk["text"] for chunk in chunks])
    index = faiss.IndexFlatL2(embeddings.shape[1])
    index.add(embeddings)
    return pages, chunks, index


def process_pdf(pdf_path, user_id, filename=None):
    global _document_bytes
    digest = sha256()
    with open(pdf_path, "rb") as file:
        for block in iter(lambda: file.read(1024**2), b""):
            digest.update(block)
    content_key = (user_id, digest.digest())
    filename = filename or Path(pdf_path).name
    with _upload_locks[hash(content_key) % len(_upload_locks)]:
        with _document_lock:
            now = monotonic()
            _expire_documents(now)
            document_id = _documents_by_content.get(content_key)
            if document_id is not None:
                document = _documents[document_id]
                _touch(document_id, document, now)
                record("pdf_index_cache", "hit")
                return {**document["metadata"], "filename": filename}

        record("pdf_index_cache", "miss")
        with measure("pdf_index_ms"):
            pages, chunks, index = _index_pdf(pdf_path)
        document_id = str(uuid.uuid4())
        metadata = {"document_id": document_id, "filename": filename, "pages": len(pages), "chunks": len(chunks)}
        size = index.ntotal * index.d * 4 + sum(256 + len(chunk["text"]) * 4 for chunk in chunks)
        with _document_lock:
            now = monotonic()
            _expire_documents(now)
            while _documents and (_document_bytes + size > _PDF_CACHE_BYTES or len(_documents) >= 32):
                _remove_oldest()
            _documents[document_id] = {
                "chunks": chunks, "index": index, "metadata": metadata, "owner": user_id,
                "content_key": content_key, "bytes": size, "expires": now + _PDF_TTL,
            }
            _documents_by_content[content_key] = document_id
            _document_bytes += size
        return metadata


def process_upload(file, filename, user_id):
    """Spool uploads to a temp file without reading the full PDF into memory."""
    with TemporaryDirectory(prefix="ldrp-pdf-") as directory:
        path = Path(directory) / "upload.pdf"
        size = 0
        with path.open("wb") as output:
            for block in iter(lambda: file.read(1024**2), b""):
                size += len(block)
                if size > MAX_PDF_BYTES:
                    raise PDFTooLarge("PDF uploads are limited to 40 MB.")
                output.write(block)
        if not size:
            raise ValueError("Uploaded PDF is empty.")
        return process_pdf(path, user_id, filename)


def search_uploaded_pdf(document_id, question, user_id, top_k=5):
    with _document_lock:
        now = monotonic()
        _expire_documents(now)
        document = _documents.get(document_id)
        if not document or document["owner"] != user_id:
            raise PDFUnavailable("Uploaded PDF session not found. Please upload the PDF again.")
        _touch(document_id, document, now)

    query = encode_texts([question])
    index = document["index"]
    with measure("faiss_ms"):
        distances, rows = index.search(query, min(top_k, index.ntotal))
    return [
        {**document["chunks"][int(row)], "distance": float(distance)}
        for row, distance in zip(rows[0], distances[0]) if row >= 0
    ]
