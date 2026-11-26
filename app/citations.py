"""Build APA 7 and MLA 9 citations from whatever metadata a source has."""
from __future__ import annotations

import html
import re
from datetime import date, datetime
from urllib.parse import urlparse

_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"]
_MLA_MONTHS = ["Jan.", "Feb.", "Mar.", "Apr.", "May", "June", "July", "Aug.", "Sept.", "Oct.",
               "Nov.", "Dec."]


def _parse_date(value: str | None) -> tuple[int | None, int | None, int | None]:
    if not value:
        return None, None, None
    value = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y"):
        try:
            d = datetime.strptime(value[: len(datetime.now().strftime(fmt))], fmt)
            return d.year, (d.month if "%m" in fmt else None), (d.day if "%d" in fmt else None)
        except ValueError:
            continue
    m = re.search(r"(19|20)\d{2}", value)
    return (int(m.group()), None, None) if m else (None, None, None)


def _split_name(name: str) -> tuple[str, list[str]]:
    """'Jane Q. Public' -> ('Public', ['Jane', 'Q.']); 'Public, Jane' handled too."""
    name = re.sub(r"\s+", " ", name).strip()
    if "," in name:
        last, first = [p.strip() for p in name.split(",", 1)]
        return last, first.split()
    parts = name.split(" ")
    if len(parts) == 1:
        return parts[0], []
    return parts[-1], parts[:-1]


def _is_person(name: str) -> bool:
    # Organisations ("World Health Organization") shouldn't be inverted.
    words = name.split()
    return 1 < len(words) <= 4 and not re.search(
        r"\b(university|institute|organi[sz]ation|association|department|ministry|inc|ltd|"
        r"foundation|team|staff|news|press|council|society|agency|wikipedia)\b",
        name, re.IGNORECASE,
    )


def _apa_name(name: str) -> str:
    if not _is_person(name):
        return name
    last, firsts = _split_name(name)
    initials = " ".join(f"{f[0]}." for f in firsts if f and f[0].isalpha())
    return f"{last}, {initials}".strip().rstrip(",")


def _apa_authors(authors: list[str]) -> str:
    names = [_apa_name(a) for a in authors if a.strip()]
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) <= 20:
        return ", ".join(names[:-1]) + ", & " + names[-1]
    return ", ".join(names[:19]) + ", . . . " + names[-1]


def _mla_authors(authors: list[str]) -> str:
    names = [a for a in authors if a.strip()]
    if not names:
        return ""

    def inverted(n: str) -> str:
        if not _is_person(n):
            return n
        last, firsts = _split_name(n)
        return f"{last}, {' '.join(firsts)}"

    if len(names) == 1:
        return inverted(names[0])
    if len(names) == 2:
        return f"{inverted(names[0])}, and {names[1]}"
    return f"{inverted(names[0])}, et al"


def _end(s: str) -> str:
    s = s.strip()
    return s if s.endswith((".", "?", "!")) else s + "."


def site_name(url: str | None) -> str:
    if not url:
        return ""
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def build_citations(source: dict, accessed: date | None = None) -> dict:
    """source keys: title, authors, date, site, url, venue, doi, kind."""
    accessed = accessed or date.today()
    title = (source.get("title") or "").strip() or site_name(source.get("url")) or "Untitled"
    authors = source.get("authors") or []
    year, month, day = _parse_date(source.get("date"))
    site = (source.get("site") or site_name(source.get("url"))).strip()
    venue = (source.get("venue") or "").strip()
    doi = (source.get("doi") or "").strip()
    url = f"https://doi.org/{doi}" if doi and not doi.startswith("http") else (doi or source.get("url") or "")
    scholarly = source.get("kind") == "scholarly"
    e = html.escape

    # ---------------- APA 7 ----------------
    a_auth = _apa_authors(authors)
    if year and month and day and not scholarly:
        a_date = f"({year}, {_MONTHS[month - 1]} {day})"
    elif year:
        a_date = f"({year})"
    else:
        a_date = "(n.d.)"
    if scholarly:
        container_t = f" {venue}." if venue else ""
        container_h = f" <i>{e(venue)}</i>." if venue else ""
        title_t, title_h = _end(title), e(_end(title))
    else:
        same_site = site and site.lower() in title.lower()
        container_t = f" {site}." if site and not same_site else ""
        container_h = f" {e(site)}." if site and not same_site else ""
        title_t, title_h = _end(title), f"<i>{e(_end(title)[:-1])}</i>."
    if a_auth:
        apa_t = f"{_end(a_auth)} {a_date}. {title_t}{container_t} {url}"
        apa_h = f"{e(_end(a_auth))} {a_date}. {title_h}{container_h} {e(url)}"
    else:  # no author: title moves to the author slot
        apa_t = f"{title_t} {a_date}.{container_t} {url}"
        apa_h = f"{title_h} {a_date}.{container_h} {e(url)}"

    # ---------------- MLA 9 ----------------
    m_auth = _mla_authors(authors)
    if year:
        m_date = " ".join(str(x) for x in [day, _MLA_MONTHS[month - 1] if month else None, year] if x)
    else:
        m_date = ""
    container = venue if scholarly else site
    parts_t, parts_h = [], []
    if m_auth:
        parts_t.append(_end(m_auth))
        parts_h.append(e(_end(m_auth)))
    parts_t.append(f"“{title.rstrip('.')}.”")
    parts_h.append(f"“{e(title.rstrip('.'))}.”")
    tail = [x for x in [container, m_date, url.replace("https://", "").replace("http://", "")] if x]
    tail_h = [f"<i>{e(container)}</i>" if container else None, e(m_date) if m_date else None,
              e(url.replace("https://", "").replace("http://", "")) if url else None]
    tail_h = [x for x in tail_h if x]
    acc = f"Accessed {accessed.day} {_MLA_MONTHS[accessed.month - 1]} {accessed.year}."
    mla_t = " ".join(parts_t) + (" " + ", ".join(tail) + "." if tail else "") + ("" if scholarly else " " + acc)
    mla_h = " ".join(parts_h) + (" " + ", ".join(tail_h) + "." if tail_h else "") + ("" if scholarly else " " + acc)

    return {"apa": {"text": apa_t.strip(), "html": apa_h.strip()},
            "mla": {"text": mla_t.strip(), "html": mla_h.strip()}}
