"""Manage the institutional corpus and publish staged index rebuilds."""

from pathlib import Path
from shutil import copyfile
from threading import Lock, Thread
from datetime import datetime, timezone
from tempfile import NamedTemporaryFile

import pymupdf
from fastapi import HTTPException

from rag.performance import logger
from rag.pdf_chat import MAX_PDF_BYTES

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
ARCHIVE = ROOT / "data" / "processed" / "document_archive"
_lock = Lock()
_build = {"status": "idle"}


def _path(folder, name):
    if (not name or name != Path(name).name or name.startswith(".") or name.endswith((" ", "."))
        or any(char in '/\\:<>"|?*' or ord(char) < 32 for char in name)):
        raise HTTPException(422, "Invalid document name.")
    path = folder / name
    if path.is_symlink():
        raise HTTPException(404, "Document not found.")
    return path


def corpus_file(name, archived=False):
    path = _path(ARCHIVE if archived else RAW, name)
    if not path.is_file():
        raise HTTPException(404, "Document not found.")
    return path


def documents(indexed):
    rows = []
    with _lock:
        for folder in (RAW, ARCHIVE):
            for path in sorted(folder.iterdir(), key=lambda item: item.name.casefold()) if folder.exists() else ():
                if not path.is_file() or path.is_symlink() or path.name.startswith("."):
                    continue
                rows.append({
                    "name": path.name,
                    "archived": folder == ARCHIVE,
                    "indexed_chunks": indexed.get(path.name, 0),
                    "size": path.stat().st_size,
                    "editable": path.suffix.lower() == ".pdf",
                })
    return rows


def _check_idle():
    if _build["status"] == "running":
        raise HTTPException(409, "Wait for the current index rebuild to finish.")


def upload(file, name):
    destination = _path(RAW, name)
    if destination.suffix != ".pdf" or len(name) > 180:
        raise HTTPException(422, "Choose a PDF with a .pdf extension and a shorter filename.")
    with _lock:
        _check_idle()
        if destination.exists() or _path(ARCHIVE, name).exists():
            raise HTTPException(409, "A document with that name already exists.")
        temp_path = None
        try:
            with NamedTemporaryFile(dir=RAW, prefix=".admin-", suffix=".pdf", delete=False) as temp:
                temp_path = Path(temp.name)
                size = 0
                for block in iter(lambda: file.read(1024**2), b""):
                    size += len(block)
                    if size > MAX_PDF_BYTES:
                        raise HTTPException(413, "PDFs are limited to 40 MB.")
                    temp.write(block)
            try:
                with pymupdf.open(temp_path) as pdf:
                    if not pdf.is_pdf or pdf.needs_pass or not 1 <= len(pdf) <= 1000:
                        raise ValueError
            except (ValueError, RuntimeError):
                raise HTTPException(422, "Choose an unlocked PDF with 1 to 1,000 pages.") from None
            temp_path.replace(destination)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)


def set_archived(name, archived):
    with _lock:
        _check_idle()
        source = corpus_file(name, archived=not archived)
        if source.suffix.lower() != ".pdf":
            raise HTTPException(422, "Only library PDFs can be archived or restored.")
        destination = _path(ARCHIVE if archived else RAW, name)
        if destination.exists():
            raise HTTPException(409, "A document with that name already exists at the destination.")
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.replace(destination)


def build_status():
    with _lock:
        return dict(_build)


def _publish(stage, destinations):
    from rag.retriever import _knowledge_lock

    backup = stage / "previous"
    backup.mkdir()
    with _knowledge_lock:
        for path in destinations:
            if path.exists():
                copyfile(path, backup / path.name)
        replaced = []
        try:
            for path in destinations:
                (stage / path.name).replace(path)
                replaced.append(path)
        except OSError:
            for path in reversed(replaced):
                old = backup / path.name
                if old.exists():
                    old.replace(path)
                else:
                    path.unlink(missing_ok=True)
            raise


def _rebuild():
    status = "completed"
    error_kind = None
    try:
        from rag.build_knowledge_base import main
        main(publish=_publish)
    except (Exception, SystemExit) as error:
        status = "failed"
        error_kind = type(error).__name__
        logger.warning("admin_index_rebuild_failed kind=%s", error_kind)
    finally:
        with _lock:
            _build.update(status=status, finished=datetime.now(timezone.utc).isoformat(), error=error_kind)


def start_rebuild():
    with _lock:
        _check_idle()
        if not any(RAW.glob("*.pdf")):
            raise HTTPException(409, "Add a PDF to the library before rebuilding.")
        _build.clear()
        _build.update(status="running", started=datetime.now(timezone.utc).isoformat())
        Thread(target=_rebuild, name="admin-index-rebuild", daemon=True).start()
        return dict(_build)
