"""Download candidate source pages and pull out their main text + metadata."""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
from datetime import date
from io import BytesIO
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)

MAX_BYTES = 6 * 1024 * 1024
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/130.0 Safari/537.36")


def _is_public_url(url: str) -> bool:
    """Refuse to fetch localhost / private-network URLs (SSRF guard)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


async def _fetch_one(client: httpx.AsyncClient, url: str, sem: asyncio.Semaphore) -> dict | None:
    async with sem:
        if not await asyncio.to_thread(_is_public_url, url):
            return None
        try:
            async with client.stream("GET", url) as r:
                if r.status_code >= 400:
                    return None
                ctype = r.headers.get("content-type", "").lower()
                chunks, size = [], 0
                async for chunk in r.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        break
                    chunks.append(chunk)
                body = b"".join(chunks)
                final_url = str(r.url)
        except Exception as exc:
            log.info("fetch failed %s: %s", url, exc)
            return None
    return await asyncio.to_thread(_parse, final_url, ctype, body)


def _parse(url: str, ctype: str, body: bytes) -> dict | None:
    if "pdf" in ctype or url.lower().endswith(".pdf"):
        try:
            from pypdf import PdfReader

            reader = PdfReader(BytesIO(body))
            text = "\n".join((p.extract_text() or "") for p in reader.pages[:60])
            meta = reader.metadata or {}
            return {"url": url, "text": text, "title": getattr(meta, "title", None) or "",
                    "authors": [meta.author] if getattr(meta, "author", None) else [], "date": None, "site": ""}
        except Exception:
            return None
    if "html" not in ctype and "xml" not in ctype and "text" not in ctype:
        return None
    import trafilatura

    html = body.decode("utf-8", errors="replace")
    doc = trafilatura.bare_extraction(html, url=url, with_metadata=True, include_comments=False,
                                      include_tables=True, favor_recall=True)
    if doc is None:
        return None
    d = doc if isinstance(doc, dict) else doc.as_dict()
    text = d.get("text") or ""
    if len(text) < 200:
        return None
    author = d.get("author") or ""
    authors = [a.strip() for a in re.split(r";| and |\|", author) if _plausible_name(a)] if author else []
    pub = d.get("date")
    if pub and pub.startswith(date.today().isoformat()):
        pub = None  # trafilatura falls back to "today" when a page has no date
    return {"url": url, "text": text, "title": d.get("title") or "", "authors": authors[:10],
            "date": pub, "site": d.get("sitename") or ""}


_NOT_NAMES = re.compile(r"\b(databases?|control|admin|staff|editor(ial)?|team|contributors?|webmaster|"
                        r"posted|by|unknown|guest|author)\b", re.IGNORECASE)


def _plausible_name(name: str) -> bool:
    name = name.strip()
    words = name.split()
    return (1 <= len(words) <= 5 and len(name) <= 60 and not re.search(r"[\d@/:]", name)
            and not _NOT_NAMES.search(name))


async def _fetch_all(urls: list[str]) -> dict[str, dict]:
    sem = asyncio.Semaphore(8)
    async with httpx.AsyncClient(timeout=httpx.Timeout(12, connect=6), follow_redirects=True,
                                 headers={"User-Agent": BROWSER_UA, "Accept-Language": "en"}) as client:
        results = await asyncio.gather(*(_fetch_one(client, u, sem) for u in urls))
    return {u: r for u, r in zip(urls, results) if r}


def fetch_pages(urls: list[str]) -> dict[str, dict]:
    return asyncio.run(_fetch_all(urls))
