"""Search providers used to find candidate sources for plagiarism matching.

Web: Brave / Google Programmable Search / SerpAPI (keys) or DuckDuckGo (no key).
Always available, keyless: Wikipedia and OpenAlex (250M+ scholarly works).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import httpx

from .config import settings

log = logging.getLogger(__name__)

SKIP_DOMAINS = ("youtube.com", "youtu.be", "facebook.com", "instagram.com", "tiktok.com",
                "twitter.com", "x.com", "pinterest.", "linkedin.com/in/")


@dataclass
class SearchHit:
    url: str
    title: str = ""
    snippet: str = ""
    kind: str = "web"                       # web | scholarly
    meta: dict = field(default_factory=dict)  # prefetched text / authors / doi ...


def _client() -> httpx.Client:
    return httpx.Client(timeout=15, headers={"User-Agent": settings.user_agent}, follow_redirects=True)


# ------------------------------------------------------------------ web providers
def active_web_provider() -> str:
    p = settings.search_provider
    if p != "auto":
        return p
    if settings.brave_api_key:
        return "brave"
    if settings.google_api_key and settings.google_cse_id:
        return "google"
    if settings.serpapi_key:
        return "serpapi"
    return "duckduckgo"


def web_search(query: str, n: int = 8) -> list[SearchHit]:
    provider = active_web_provider()
    try:
        if provider == "brave":
            hits = _brave(query, n)
        elif provider == "google":
            hits = _google(query, n)
        elif provider == "serpapi":
            hits = _serpapi(query, n)
        elif provider == "duckduckgo":
            hits = _duckduckgo(query, n)
        else:
            return []
    except Exception as exc:
        log.warning("%s search failed for %r: %s", provider, query[:60], exc)
        return []
    return [h for h in hits if h.url.startswith("http") and not any(d in h.url for d in SKIP_DOMAINS)]


def _brave(q: str, n: int) -> list[SearchHit]:
    with _client() as c:
        r = c.get("https://api.search.brave.com/res/v1/web/search",
                  params={"q": q, "count": n},
                  headers={"X-Subscription-Token": settings.brave_api_key, "Accept": "application/json"})
        r.raise_for_status()
        return [SearchHit(x["url"], x.get("title", ""), x.get("description", ""))
                for x in r.json().get("web", {}).get("results", [])]


def _google(q: str, n: int) -> list[SearchHit]:
    with _client() as c:
        r = c.get("https://www.googleapis.com/customsearch/v1",
                  params={"key": settings.google_api_key, "cx": settings.google_cse_id, "q": q, "num": min(n, 10)})
        r.raise_for_status()
        return [SearchHit(x["link"], x.get("title", ""), x.get("snippet", "")) for x in r.json().get("items", [])]


def _serpapi(q: str, n: int) -> list[SearchHit]:
    with _client() as c:
        r = c.get("https://serpapi.com/search.json",
                  params={"engine": "google", "q": q, "num": n, "api_key": settings.serpapi_key})
        r.raise_for_status()
        return [SearchHit(x["link"], x.get("title", ""), x.get("snippet", ""))
                for x in r.json().get("organic_results", [])]


_last_ddg = 0.0
_FALLBACK_BACKENDS = ["yahoo", "brave", "mojeek", "bing"]
_fallback_i = 0


def _duckduckgo(q: str, n: int) -> list[SearchHit]:
    """Keyless metasearch via the `ddgs` package. Individual engines throttle heavy use, so when
    the default ('auto') comes back empty we retry once on the next engine in a rotation."""
    from ddgs import DDGS

    global _last_ddg, _fallback_i
    for backend in ("auto", _FALLBACK_BACKENDS[_fallback_i % len(_FALLBACK_BACKENDS)]):
        wait = 1.0 - (time.monotonic() - _last_ddg)  # be polite
        if wait > 0:
            time.sleep(wait)
        _last_ddg = time.monotonic()
        try:
            results = DDGS().text(q, max_results=n, backend=backend)
            if results:
                return [SearchHit(x.get("href", ""), x.get("title", ""), x.get("body", "")) for x in results]
        except Exception as exc:
            log.info("ddgs backend %s: %s", backend, exc)
        if backend != "auto":
            _fallback_i += 1  # that engine failed too: rotate for next time
    return []


# ------------------------------------------------------------------ keyless sources
def wikipedia_search(query: str, n: int = 2) -> list[SearchHit]:
    try:
        with _client() as c:
            r = c.get("https://en.wikipedia.org/w/api.php", params={
                "action": "query", "list": "search", "srsearch": query, "srlimit": n,
                "format": "json", "formatversion": 2})
            r.raise_for_status()
            titles = [x["title"] for x in r.json().get("query", {}).get("search", [])]
    except Exception as exc:
        log.warning("wikipedia search failed: %s", exc)
        return []
    return [SearchHit(f"https://en.wikipedia.org/wiki/{t.replace(' ', '_')}", f"{t} - Wikipedia",
                      meta={"wikipedia_title": t, "site": "Wikipedia"}) for t in titles]


def wikipedia_text(title: str) -> str:
    """Plain-text article via the API; retries politely on 429. Raises if it still fails."""
    with _client() as c:
        for attempt in range(3):
            r = c.get("https://en.wikipedia.org/w/api.php", params={
                "action": "query", "prop": "extracts", "explaintext": 1, "titles": title,
                "format": "json", "formatversion": 2, "redirects": 1, "maxlag": 5})
            if r.status_code == 429 and attempt < 2:
                time.sleep(min(10, float(r.headers.get("retry-after") or 3 * (attempt + 1))))
                continue
            r.raise_for_status()
            pages = r.json().get("query", {}).get("pages", [])
            return pages[0].get("extract", "") if pages else ""
    return ""


def openalex_search(query: str, n: int = 5) -> list[SearchHit]:
    try:
        with _client() as c:
            r = c.get("https://api.openalex.org/works", params={"search": query, "per-page": n})
            r.raise_for_status()
            works = r.json().get("results", [])
    except Exception as exc:
        log.warning("openalex search failed: %s", exc)
        return []
    hits = []
    for w in works:
        abstract = _openalex_abstract(w.get("abstract_inverted_index"))
        if not abstract:
            continue
        loc = w.get("primary_location") or {}
        doi = (w.get("doi") or "").replace("https://doi.org/", "")
        url = w.get("doi") or loc.get("landing_page_url") or w.get("id")
        hits.append(SearchHit(url, w.get("display_name") or "", abstract[:300], kind="scholarly", meta={
            "text": f"{w.get('display_name') or ''}. {abstract}",
            "authors": [a["author"]["display_name"] for a in w.get("authorships", [])
                        if a.get("author", {}).get("display_name")],
            "date": w.get("publication_date") or str(w.get("publication_year") or ""),
            "venue": ((loc.get("source") or {}).get("display_name") or ""),
            "doi": doi,
            "site": "OpenAlex",
        }))
    return hits


def _openalex_abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    positions = [(pos, word) for word, poss in inv.items() for pos in poss]
    return " ".join(word for _, word in sorted(positions))
