"""Turn an uploaded file (PDF, DOCX, TXT, MD) into clean plain text."""
from __future__ import annotations

import re
import statistics
import unicodedata
from io import BytesIO
from pathlib import Path

SUPPORTED = {".pdf", ".docx", ".txt", ".md"}


class ExtractionError(ValueError):
    pass


def extract_text(filename: str, data: bytes) -> str:
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED:
        raise ExtractionError(f"Unsupported file type '{ext}'. Use PDF, DOCX, TXT or MD.")
    try:
        if ext == ".pdf":
            text = _pdf_text(data)
        elif ext == ".docx":
            text = _docx_text(data)
        else:
            text = data.decode("utf-8", errors="replace")
    except ExtractionError:
        raise
    except Exception as exc:  # corrupt files, encrypted PDFs, ...
        raise ExtractionError(f"Could not read {filename}: {exc}") from exc
    text = clean_text(text)
    if not text.strip():
        raise ExtractionError("No text found. Scanned PDFs need OCR first.")
    return text


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:
            raise ExtractionError("PDF is password protected.") from exc
    pages = [page.extract_text() or "" for page in reader.pages]
    return "\n\n".join(_reflow_pdf_lines(p) for p in pages)


def _reflow_pdf_lines(page: str) -> str:
    """PDF text has a hard break at the end of every visual line. Join lines that
    run to (roughly) full width; keep short lines as paragraph ends."""
    lines = [ln.rstrip() for ln in page.splitlines()]
    lengths = [len(ln) for ln in lines if len(ln) > 20]
    if not lengths:
        return page
    full = statistics.median(lengths)
    out: list[str] = []
    buf = ""
    for i, ln in enumerate(lines):
        if not ln.strip():
            if buf:
                out.append(buf)
                buf = ""
            continue
        if buf.endswith("-") and ln[:1].islower():  # de-hyphenate "exam-\nple"
            buf = buf[:-1] + ln.lstrip()
        else:
            buf = f"{buf} {ln.strip()}" if buf else ln.strip()
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        short = len(ln) < 0.7 * full
        # a short line ends a paragraph if it ends a sentence, or looks like a heading
        if short and (re.search(r"[.!?:\"”)]\s*$", ln) or re.match(r"[A-Z0-9\[(•\-]", nxt)):
            out.append(buf)
            buf = ""
    if buf:
        out.append(buf)
    return "\n\n".join(out)


def _docx_text(data: bytes) -> str:
    import docx

    document = docx.Document(BytesIO(data))
    parts = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(dict.fromkeys(cells)))  # merged cells repeat
    return "\n\n".join(p for p in parts if p.strip())


def clean_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
