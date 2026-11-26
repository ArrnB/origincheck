"""Plagiarism pipeline: build queries -> search -> fetch -> compare -> attribute -> report.

Matching works in two passes, like commercial checkers:
  1. exact   – overlapping 5-word shingles; runs shorter than MIN_MATCH_WORDS are ignored
  2. paraphrase – sentence embeddings (MiniLM) + a content-word overlap guard
Each matched word is attributed to a single source (highest-ranked first), so the overall
similarity is never double counted even when several sources contain the same text.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlparse, urlunparse

from . import search
from .citations import build_citations, site_name
from .config import settings
from .fetch import fetch_pages
from .textutil import WORD_RE, Document, Token, content_words, split_sentences, tokenize

log = logging.getLogger(__name__)
Progress = Callable[[str, float], None]


@dataclass
class Source:
    url: str
    title: str = ""
    kind: str = "web"  # web | scholarly | repository
    site: str = ""
    authors: list[str] = field(default_factory=list)
    date: str | None = None
    venue: str = ""
    doi: str = ""
    text: str = ""
    hits: int = 0
    snippets: list[str] = field(default_factory=list)
    from_snippet: bool = False
    repo_id: str | None = None
    wiki_title: str | None = None


# ----------------------------------------------------------------- queries
def build_queries(doc: Document, max_queries: int) -> list[str]:
    cands = [s for s in doc.sentences if not s.excluded and s.words >= 9]
    if len(cands) > max_queries:
        step = len(cands) / max_queries
        cands = [cands[int(i * step)] for i in range(max_queries)]
    out = []
    for s in cands:
        words = WORD_RE.findall(s.text)
        out.append(" ".join(words[:24]))
    return out


def keyword_query(q: str, k: int = 8) -> str:
    seen, words = set(), []
    for w in q.split():
        lw = w.lower()
        if lw in content_words(w) and lw not in seen:
            seen.add(lw)
            words.append(w)
    return " ".join(words[:k])


def _norm_url(url: str) -> str:
    p = urlparse(url)
    host = p.netloc.lower().removeprefix("www.").replace("en.m.wikipedia", "en.wikipedia")
    return urlunparse(("https", host, p.path.rstrip("/"), "", p.query, ""))


# ----------------------------------------------------------------- candidates
def gather_sources(queries: list[str], use_web: bool, use_scholarly: bool, progress: Progress) -> tuple[list[Source], dict]:
    found: dict[str, Source] = {}
    stats = {"queries": len(queries), "provider": search.active_web_provider() if use_web else "off"}

    def add(hit: search.SearchHit):
        key = _norm_url(hit.url)
        if "wikipedia.org/wiki/" in key and "wikipedia_title" not in hit.meta:
            hit.meta = {**hit.meta, "wikipedia_title": urlparse(hit.url).path.split("/wiki/", 1)[1].replace("_", " "),
                        "site": "Wikipedia"}
        src = found.get(key)
        if src is None:
            src = found[key] = Source(url=hit.url, title=hit.title, kind=hit.kind,
                                      site=hit.meta.get("site", ""), authors=hit.meta.get("authors", []),
                                      date=hit.meta.get("date"), venue=hit.meta.get("venue", ""),
                                      doi=hit.meta.get("doi", ""), text=hit.meta.get("text", ""))
            src.wiki_title = hit.meta.get("wikipedia_title")
        src.hits += 1
        if hit.snippet:
            src.snippets.append(hit.snippet)

    if use_web and queries:
        parallel = 1 if stats["provider"] == "duckduckgo" else 4
        with ThreadPoolExecutor(parallel) as pool:
            for i, hits in enumerate(pool.map(search.web_search, queries)):
                for h in hits:
                    add(h)
                progress(f"Searching the web ({i + 1}/{len(queries)})", 10 + 35 * (i + 1) / len(queries))

    if use_scholarly and queries:
        progress("Searching Wikipedia & scholarly literature (OpenAlex)", 46)
        picks = queries[:: max(1, len(queries) // 6)][:6]
        kws = [keyword_query(q) for q in picks]
        with ThreadPoolExecutor(4) as pool:
            for hits in pool.map(lambda q: search.wikipedia_search(q, 2), kws):
                for h in hits:
                    add(h)
            for hits in pool.map(lambda q: search.openalex_search(q, 3), kws):
                for h in hits:
                    add(h)

    web = sorted((s for s in found.values() if s.kind == "web"), key=lambda s: -s.hits)
    scholarly = [s for s in found.values() if s.kind == "scholarly"]
    chosen = web[: settings.max_sources] + scholarly[:12]
    stats["candidates"] = len(found)

    # fetch full text
    progress(f"Fetching {len(chosen)} candidate sources", 50)
    wiki = [s for s in chosen if not s.text and s.wiki_title]
    with ThreadPoolExecutor(2) as pool:
        for s, text in zip(wiki, pool.map(lambda s: _safe(search.wikipedia_text, s.wiki_title), wiki)):
            if text:
                s.text = text
                s.title = s.wiki_title or s.title
                s.site = "Wikipedia"
                s.authors = ["Wikipedia contributors"]
    # everything else (and Wikipedia articles the API refused) is downloaded as a normal page
    to_fetch = [s for s in chosen if not s.text]
    pages = fetch_pages([s.url for s in to_fetch]) if to_fetch else {}
    for s in to_fetch:
        page = pages.get(s.url)
        if page:
            s.text = page["text"]
            s.title = page["title"] or s.title
            s.authors = page["authors"] or s.authors
            s.date = page["date"] or s.date
            s.site = page["site"] or s.site
            if s.wiki_title:
                s.title, s.site, s.authors = s.wiki_title, "Wikipedia", ["Wikipedia contributors"]
    for s in chosen:
        if not s.text and s.snippets:  # page blocked us: fall back to search snippets
            s.text = "\n".join(dict.fromkeys(s.snippets))
            s.from_snippet = True
    stats["fetched"] = sum(1 for s in chosen if s.text and not s.from_snippet)
    stats["snippet_only"] = sum(1 for s in chosen if s.from_snippet)
    return [s for s in chosen if s.text], stats


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception as exc:
        log.info("%s failed: %s", fn.__name__, exc)
        return None


# ----------------------------------------------------------------- matching
def exact_cover(doc_norms: list[str], doc_excluded: list[bool], src_tokens: list[Token], n: int):
    """Mark doc tokens covered by any shared n-gram. Returns (covered, align) where align maps
    a doc token index to the source token index it lines up with."""
    index: dict[tuple, int] = {}
    src_norms = [t.norm for t in src_tokens]
    for j in range(len(src_norms) - n + 1):
        index.setdefault(tuple(src_norms[j:j + n]), j)
    covered = [False] * len(doc_norms)
    align: dict[int, int] = {}
    for i in range(len(doc_norms) - n + 1):
        if any(doc_excluded[i:i + n]):
            continue
        j = index.get(tuple(doc_norms[i:i + n]))
        if j is not None:
            for k in range(n):
                covered[i + k] = True
                align.setdefault(i + k, j + k)
    return covered, align


def runs(flags: list[bool], min_len: int) -> list[tuple[int, int]]:
    """Inclusive (start, end) index ranges of consecutive True values of length >= min_len."""
    out, start = [], None
    for i, f in enumerate(flags + [False]):
        if f and start is None:
            start = i
        elif not f and start is not None:
            if i - start >= min_len:
                out.append((start, i - 1))
            start = None
    return out


def semantic_matches(doc: Document, sent_ids: list[int], sources: list[Source], threshold: float):
    """Return {sentence_idx: (source_idx, score, source_sentence)} for paraphrased sentences."""
    if not sent_ids or not sources:
        return {}
    import numpy as np

    from .models import embedder

    doc_sents = [doc.sentences[i].text for i in sent_ids]
    doc_vocab = set().union(*(content_words(t) for t in doc_sents))
    src_sents, owners = [], []
    for si, src in enumerate(sources):
        cands = [s.text for s in split_sentences(src.text) if 6 <= s.words <= 90]
        cands.sort(key=lambda t: -len(content_words(t) & doc_vocab))
        for t in cands[:300]:
            src_sents.append(t)
            owners.append(si)
    if not src_sents:
        return {}
    model = embedder()
    a = model.encode(doc_sents, batch_size=64, normalize_embeddings=True, show_progress_bar=False)
    b = model.encode(src_sents, batch_size=64, normalize_embeddings=True, show_progress_bar=False)
    sims = np.asarray(a) @ np.asarray(b).T
    out = {}
    for row, sid in enumerate(sent_ids):
        order = np.argsort(-sims[row])[:5]
        for col in order:
            score = float(sims[row, col])
            if score < threshold:
                break
            cw_a, cw_b = content_words(doc_sents[row]), content_words(src_sents[col])
            if cw_a and len(cw_a & cw_b) / max(1, min(len(cw_a), len(cw_b))) >= 0.3:
                out[sid] = (owners[col], score, src_sents[col])
                break
    return out


def compare(doc: Document, sources: list[Source], use_semantic: bool = True, progress: Progress | None = None) -> dict:
    progress = progress or (lambda *_: None)
    n, min_words = settings.shingle_size, settings.min_match_words
    norms = [t.norm for t in doc.tokens]
    N = len(norms)

    exact: list[set[int]] = []
    aligns: list[dict[int, int]] = []
    src_tokens: list[list[Token]] = []
    for src in sources:
        toks = tokenize(src.text)
        covered, align = exact_cover(norms, doc.token_excluded, toks, n)
        keep = set()
        for a, b in runs(covered, min_words):
            keep.update(range(a, b + 1))
        exact.append(keep)
        aligns.append(align)
        src_tokens.append(toks)

    # sentences still mostly unmatched -> paraphrase check
    para: dict[int, tuple[int, float, str]] = {}
    if use_semantic:
        progress("Checking for paraphrasing (semantic similarity)", 70)
        any_exact = set().union(*exact) if exact else set()
        sent_tokens: dict[int, list[int]] = {}
        for i, si in enumerate(doc.token_sentence):
            if not doc.token_excluded[i]:
                sent_tokens.setdefault(si, []).append(i)
        todo = [si for si, idxs in sent_tokens.items()
                if len(idxs) >= 8 and not doc.sentences[si].excluded
                and sum(1 for i in idxs if i in any_exact) < 0.5 * len(idxs)]
        para = semantic_matches(doc, todo, sources, settings.semantic_threshold)
    para_tokens: list[set[int]] = [set() for _ in sources]
    para_text: dict[tuple[int, int], tuple[str, float]] = {}
    if para:
        for i, si in enumerate(doc.token_sentence):
            if si in para and not doc.token_excluded[i]:
                para_tokens[para[si][0]].add(i)
        for si, (src_i, score, text) in para.items():
            para_text[(si, src_i)] = (text, score)

    # attribute every word to one source, best source first
    order = sorted(range(len(sources)), key=lambda k: -(len(exact[k]) + len(para_tokens[k])))
    owner = [-1] * N
    mtype: list[str | None] = [None] * N
    for k in order:
        for i in exact[k]:
            if owner[i] == -1:
                owner[i], mtype[i] = k, "exact"
    for k in order:
        for i in para_tokens[k]:
            if owner[i] == -1:
                owner[i], mtype[i] = k, "paraphrase"

    # turn owned tokens into highlight spans
    raw_matches = []
    i = 0
    while i < N:
        if owner[i] == -1:
            i += 1
            continue
        j = i
        while j + 1 < N and owner[j + 1] == owner[i] and mtype[j + 1] == mtype[i] \
                and (mtype[i] == "exact" or doc.token_sentence[j + 1] == doc.token_sentence[i]):
            j += 1
        if j - i + 1 >= 4:
            raw_matches.append((i, j, owner[i], mtype[i]))
        else:
            for k in range(i, j + 1):
                owner[k] = -1
        i = j + 1

    words_by_src: dict[int, dict[str, int]] = {}
    for i in range(N):
        if owner[i] != -1:
            d = words_by_src.setdefault(owner[i], {"exact": 0, "paraphrase": 0})
            d[mtype[i]] += 1

    counted = max(1, doc.counted_words)
    ranked = sorted(words_by_src, key=lambda k: -(words_by_src[k]["exact"] + words_by_src[k]["paraphrase"]))
    rank_of = {k: r + 1 for r, k in enumerate(ranked)}

    matches = []
    excerpts: dict[int, list] = {}
    for a, b, k, typ in raw_matches:
        start, end = doc.tokens[a].start, doc.tokens[b].end
        if typ == "exact":
            toks = src_tokens[k]
            ja = aligns[k].get(a, 0)
            jb = min(len(toks) - 1, aligns[k].get(b, ja + (b - a)))
            src_txt = sources[k].text[toks[ja].start: toks[max(ja, jb)].end] if toks else ""
            score = 1.0
        else:
            src_txt, score = para_text.get((doc.token_sentence[a], k), ("", 0.0))
        m = {"source": rank_of[k], "start": start, "end": end, "type": typ, "words": b - a + 1,
             "source_text": src_txt[:600], "score": round(score, 3)}
        matches.append(m)
        excerpts.setdefault(k, []).append(m)

    out_sources = []
    for k in ranked:
        s = sources[k]
        w = words_by_src[k]
        total = w["exact"] + w["paraphrase"]
        meta = {"title": s.title, "authors": s.authors, "date": s.date, "site": s.site or site_name(s.url),
                "url": s.url, "venue": s.venue, "doi": s.doi, "kind": s.kind}
        out_sources.append({
            "n": rank_of[k], "kind": s.kind, "url": s.url, "title": s.title or site_name(s.url) or "Untitled",
            "site": meta["site"], "authors": s.authors, "date": s.date, "venue": s.venue, "doi": s.doi,
            "percent": round(100 * total / counted, 1), "words": total,
            "exact_words": w["exact"], "paraphrase_words": w["paraphrase"],
            "snippet_only": s.from_snippet,
            "citations": build_citations(meta) if s.kind != "repository" else None,
            "excerpts": sorted(excerpts.get(k, []), key=lambda m: -m["words"])[:3],
        })

    matched_words = sum(1 for o in owner if o != -1)
    return {
        "score": round(100 * matched_words / counted, 1),
        "matched_words": matched_words,
        "exact_words": sum(1 for t in mtype if t == "exact"),
        "paraphrase_words": sum(1 for t in mtype if t == "paraphrase"),
        "counted_words": counted,
        "sources": out_sources,
        "matches": sorted(matches, key=lambda m: m["start"]),
    }


def check(doc: Document, options: dict, repository: list[dict], progress: Progress) -> dict:
    queries = build_queries(doc, settings.max_queries)
    sources, stats = gather_sources(queries, options.get("use_web", True), options.get("use_scholarly", True), progress)
    for r in repository:
        sources.append(Source(url="", title=r["title"], kind="repository", site="Your repository",
                              date=r["created_at"][:10], text=r["text"], repo_id=r["id"]))
    stats["repository_docs"] = len(repository)
    progress(f"Comparing against {len(sources)} sources", 62)
    result = compare(doc, sources, use_semantic=options.get("semantic", True), progress=progress)
    result["stats"] = stats
    return result
