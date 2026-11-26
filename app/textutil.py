"""Sentence splitting, tokenisation and exclusion zones (quotes, bibliography).

Every unit keeps character offsets into the original document text, so the
frontend can highlight exactly the characters that matched.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

WORD_RE = re.compile(r"[A-Za-z0-9À-ɏ]+(?:['’][A-Za-z]+)?")

_ABBREV = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "e.g", "i.e", "eg", "ie",
    "fig", "figs", "al", "no", "nos", "vol", "vols", "pp", "p", "ed", "eds", "approx", "dept",
    "inc", "ltd", "co", "corp", "u.s", "u.k", "jan", "feb", "mar", "apr", "jun", "jul", "aug",
    "sep", "sept", "oct", "nov", "dec", "ch", "sec", "eq", "ref", "refs", "cf", "viz", "ca",
}
_BOUNDARY_RE = re.compile(r"[.!?]+[\"”’')\]]*(?=\s|$)")
_BIB_RE = re.compile(
    r"^\s*(?:\d+\.?\s*)?(references|bibliography|works cited|reference list|literature cited|"
    r"sources cited|citations)\s*:?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_QUOTE_RE = re.compile(r"\"[^\"\n]{3,}?\"|“[^”\n]{3,}?”")

STOPWORDS = set(
    """a an the and or but if then else of to in on at by for with from as is are was were be been
    being it its this that these those there here which who whom whose what when where why how
    not no nor so than too very can could should would may might must will shall do does did
    has have had having i we you he she they them his her their our your my me us also into
    about over under between through during before after above below up down out off again
    further once all any both each few more most other some such only own same just""".split()
)


@dataclass
class Token:
    norm: str
    start: int
    end: int


@dataclass
class Sentence:
    idx: int
    start: int
    end: int
    text: str
    paragraph: int
    words: int = 0
    excluded: str | None = None  # "bibliography" when the whole sentence is out of scope


@dataclass
class Document:
    text: str
    sentences: list[Sentence]
    tokens: list[Token]
    token_sentence: list[int]          # token index -> sentence index
    token_excluded: list[bool]         # token sits in a quote / bibliography (when excluded)
    bibliography_start: int | None = None
    quote_spans: list[tuple[int, int]] = field(default_factory=list)

    @property
    def word_count(self) -> int:
        return len(self.tokens)

    @property
    def counted_words(self) -> int:
        """Words that count towards the similarity denominator (bibliography removed)."""
        if self.bibliography_start is None:
            return len(self.tokens)
        return sum(1 for t in self.tokens if t.start < self.bibliography_start)


def normalize_word(word: str) -> str:
    return word.lower().replace("’", "'")


def tokenize(text: str, offset: int = 0) -> list[Token]:
    return [Token(normalize_word(m.group()), m.start() + offset, m.end() + offset) for m in WORD_RE.finditer(text)]


def split_sentences(text: str) -> list[Sentence]:
    sentences: list[Sentence] = []
    para_idx = 0
    for para in re.finditer(r"[^\n]+", text):
        p_text, p_off = para.group(), para.start()
        seg_start = 0
        for m in _BOUNDARY_RE.finditer(p_text):
            end = m.end()
            if not _is_real_boundary(p_text, seg_start, m.start(), end):
                continue
            _add_sentence(sentences, text, p_off + seg_start, p_off + end, para_idx)
            seg_start = end
        if seg_start < len(p_text):
            _add_sentence(sentences, text, p_off + seg_start, p_off + len(p_text), para_idx)
        para_idx += 1
    return sentences


def _is_real_boundary(p_text: str, seg_start: int, punct_pos: int, end: int) -> bool:
    rest = p_text[end:].lstrip()
    if not rest:
        return True
    if p_text[punct_pos] == ".":
        before = re.search(r"([A-Za-z.]+)$", p_text[seg_start:punct_pos])
        if before:
            word = before.group(1).lower().rstrip(".")
            if word in _ABBREV or (len(word) == 1 and word.isalpha()):
                return False
        if re.search(r"\d$", p_text[:punct_pos]) and rest[:1].isdigit():  # 3.14
            return False
    return bool(re.match(r"[A-Z0-9\"“'‘(\[]", rest))


def _add_sentence(out: list[Sentence], text: str, start: int, end: int, para: int) -> None:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    if end <= start:
        return
    chunk = text[start:end]
    out.append(Sentence(len(out), start, end, chunk, para, words=len(WORD_RE.findall(chunk))))


def find_bibliography_start(text: str) -> int | None:
    """Char offset of a trailing References/Bibliography heading, if any."""
    matches = [m.start(1) for m in _BIB_RE.finditer(text) if m.start(1) > 0.3 * len(text)]
    return matches[-1] if matches else None


def find_quote_spans(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in _QUOTE_RE.finditer(text)]


def analyze(text: str, exclude_quotes: bool = True, exclude_bibliography: bool = True) -> Document:
    sentences = split_sentences(text)
    tokens = tokenize(text)
    bib = find_bibliography_start(text) if exclude_bibliography else None
    quotes = find_quote_spans(text) if exclude_quotes else []

    if bib is not None:
        for s in sentences:
            if s.start >= bib:
                s.excluded = "bibliography"

    token_sentence: list[int] = []
    token_excluded: list[bool] = []
    si = 0
    qi = 0
    for t in tokens:
        while si < len(sentences) - 1 and t.start >= sentences[si].end:
            si += 1
        token_sentence.append(si)
        while qi < len(quotes) and quotes[qi][1] <= t.start:
            qi += 1
        in_quote = qi < len(quotes) and quotes[qi][0] <= t.start < quotes[qi][1]
        token_excluded.append(in_quote or (bib is not None and t.start >= bib))
    return Document(text, sentences, tokens, token_sentence, token_excluded, bib, quotes)


def content_words(text: str) -> set[str]:
    return {w for w in (normalize_word(m) for m in WORD_RE.findall(text)) if w not in STOPWORDS and len(w) > 2}
