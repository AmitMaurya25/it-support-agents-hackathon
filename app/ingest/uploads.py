"""User document upload pipeline (thread-scoped): validate -> extract -> redact -> chunk -> embed -> store.
Uploaded text is UNTRUSTED data: wrap it in <untrusted_source> tags when building prompts (Part 2)."""
import io
import uuid
from pathlib import Path
from ..config import settings
from ..db import insert, conn, now
from ..redact import redact_secrets
from ..retriever import KBIndex, chunk_text, THREAD

ALLOWED = {"pdf", "docx", "txt", "md", "csv", "png", "jpg", "jpeg"}
MAX_FILES_PER_MESSAGE = 5


class UploadRejected(ValueError):
    pass


def _extract(ext: str, data: bytes) -> list[tuple[str, str]]:
    """Return [(section_label, text)]. PDF -> per page ('p.N'); others -> single block."""
    if ext in {"txt", "md", "csv"}:
        return [("§1", data.decode("utf-8", errors="ignore"))]
    if ext == "pdf":
        from pypdf import PdfReader
        rd = PdfReader(io.BytesIO(data))
        return [(f"p.{i + 1}", (p.extract_text() or "")) for i, p in enumerate(rd.pages)]
    if ext == "docx":
        import docx
        d = docx.Document(io.BytesIO(data))
        return [("§1", "\n".join(p.text for p in d.paragraphs))]
    # images: OCR if available
    try:
        import pytesseract
        from PIL import Image
        return [("§1", pytesseract.image_to_string(Image.open(io.BytesIO(data))))]
    except Exception:
        return []


def ingest_upload(thread_id: str, filename: str, data: bytes, index: KBIndex | None = None) -> dict:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ALLOWED:
        raise UploadRejected(f"File type .{ext} is not supported.")
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise UploadRejected(f"File is larger than {settings.max_upload_mb} MB.")
    index = index or KBIndex()
    doc_id = "doc_" + uuid.uuid4().hex[:8]
    safe = Path(filename).name
    d = settings.upload_dir / thread_id
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{doc_id}_{safe}").write_bytes(data)

    chunks, redactions, pages = [], 0, 0
    for section, text in _extract(ext, data):
        pages += 1
        clean, n = redact_secrets(text)
        redactions += n
        for j, piece in enumerate(chunk_text(clean)):
            chunks.append({"id": f"{doc_id}:{section}:{j}", "text": piece,
                           "meta": {"source_id": f"UPLOAD:{doc_id}", "section": section, "filename": safe,
                                    "thread_id": thread_id, "title": safe}})
    index.add(THREAD, chunks)
    status = "indexed" if chunks else ("ocr_unavailable" if ext in {"png", "jpg", "jpeg"} else "empty")
    insert("thread_docs", {"doc_id": doc_id, "thread_id": thread_id, "filename": safe, "mime": ext, "pages": pages,
                           "chunks": len(chunks), "redactions": redactions, "status": status, "uploaded_at": now()})
    return {"doc_id": doc_id, "filename": safe, "chunks": len(chunks), "redactions": redactions, "status": status}


def delete_thread_docs(thread_id: str, index: KBIndex | None = None):
    """Called when a thread is deleted: remove vectors, files and rows."""
    (index or KBIndex()).delete_thread(thread_id)
    for f in (settings.upload_dir / thread_id).glob("*") if (settings.upload_dir / thread_id).exists() else []:
        f.unlink(missing_ok=True)
    with conn() as c:
        c.execute("DELETE FROM thread_docs WHERE thread_id=?", (thread_id,))
