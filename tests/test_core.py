"""Offline unit tests (no network, no ML models)."""
from io import BytesIO
from datetime import date

import pytest

from app.ai_detect import block_windows, make_windows, paragraph_blocks
from app.citations import build_citations
from app.extract import ExtractionError, extract_text
from app.plagiarism import Source, build_queries, compare, exact_cover, runs
from app.textutil import analyze, find_bibliography_start, split_sentences, tokenize

SOURCE = ("The mitochondrion is a double-membrane-bound organelle found in most eukaryotic organisms. "
          "Mitochondria generate most of the cell's supply of adenosine triphosphate, which is used as "
          "a source of chemical energy. They were first discovered by Albert von Kolliker in 1857.")


def test_sentence_split_handles_abbreviations_and_decimals():
    text = "Dr. Smith measured 3.14 units, e.g. in the lab. Then he left! Did it work? Yes."
    sents = [s.text for s in split_sentences(text)]
    assert sents == ["Dr. Smith measured 3.14 units, e.g. in the lab.", "Then he left!", "Did it work?", "Yes."]


def test_sentence_offsets_point_into_text():
    text = "First paragraph here.\n\nSecond one. And a third sentence."
    for s in split_sentences(text):
        assert text[s.start:s.end] == s.text
    assert [s.paragraph for s in split_sentences(text)] == [0, 1, 1]


def test_bibliography_and_quotes_are_excluded():
    body = "Some original essay text that goes on for a while. " * 10
    text = body + 'He said "this part is quoted from a book" today.\n\nReferences\n\nSmith, J. (2020). A book.'
    doc = analyze(text)
    assert doc.bibliography_start == text.index("References")
    assert doc.sentences[-1].excluded == "bibliography"
    quoted = [t.norm for t, ex in zip(doc.tokens, doc.token_excluded) if ex and t.start < doc.bibliography_start]
    assert quoted == ["this", "part", "is", "quoted", "from", "a", "book"]
    assert find_bibliography_start("References\nat the very top is not a bibliography " * 1) is None


def test_exact_cover_and_runs():
    doc = tokenize("we know that mitochondria generate most of the cell's supply of adenosine triphosphate today")
    src = tokenize(SOURCE)
    covered, align = exact_cover([t.norm for t in doc], [False] * len(doc), src, 5)
    matched = [t.norm for t, c in zip(doc, covered) if c]
    assert matched == ["mitochondria", "generate", "most", "of", "the", "cell's", "supply", "of", "adenosine", "triphosphate"]
    assert runs(covered, 8) == [(3, 12)]
    assert runs(covered, 11) == []


def test_compare_scores_and_attributes_once():
    text = ("Mitochondria generate most of the cell's supply of adenosine triphosphate, which is used as a "
            "source of chemical energy. My own sentence about something completely different follows here.")
    doc = analyze(text)
    sources = [Source(url="https://a.example/x", title="A", text=SOURCE),
               Source(url="https://b.example/y", title="B", text=SOURCE)]  # duplicate source
    res = compare(doc, sources, use_semantic=False)
    assert len(res["sources"]) == 1  # identical sources: words attributed to one only
    assert res["sources"][0]["exact_words"] == 19
    assert res["score"] == pytest.approx(100 * 19 / doc.word_count, abs=0.1)
    m = res["matches"][0]
    assert text[m["start"]:m["end"]].startswith("Mitochondria generate")
    assert "adenosine triphosphate" in m["source_text"]


def test_queries_skip_short_and_bibliography():
    text = "Short one. " + "This is a sufficiently long sentence with more than nine words in it. " * 3 + "\n\nReferences\n\nA very long reference entry that has plenty of words to qualify."
    qs = build_queries(analyze(text), 10)
    assert len(qs) == 3 and all("reference" not in q.lower() for q in qs)


def test_apa_mla_citations():
    c = build_citations({"title": "How Cells Make Energy", "authors": ["Jane Q. Doe", "John Smith"],
                         "date": "2021-03-05", "site": "Science Daily", "url": "https://www.example.com/cells",
                         "kind": "web"}, accessed=date(2026, 11, 26))
    assert c["apa"]["text"] == "Doe, J. Q., & Smith, J. (2021, March 5). How Cells Make Energy. Science Daily. https://www.example.com/cells"
    assert "<i>How Cells Make Energy</i>" in c["apa"]["html"]
    assert c["mla"]["text"] == ("Doe, Jane Q., and John Smith. “How Cells Make Energy.” Science Daily, 5 Mar. 2021, "
                                "www.example.com/cells. Accessed 26 Nov. 2026.")
    nodate = build_citations({"title": "Mitochondrion", "url": "https://en.wikipedia.org/wiki/Mitochondrion",
                              "site": "Wikipedia", "authors": ["Wikipedia contributors"]})
    assert "(n.d.)" in nodate["apa"]["text"] and nodate["apa"]["text"].startswith("Wikipedia contributors.")
    paper = build_citations({"title": "A study", "authors": ["Ann Lee"], "date": "2019-01-01", "venue": "Nature",
                             "doi": "10.1000/xyz", "kind": "scholarly"})
    assert paper["apa"]["text"] == "Lee, A. (2019). A study. Nature. https://doi.org/10.1000/xyz"


def test_extract_docx_and_txt():
    import docx

    d = docx.Document()
    d.add_paragraph("Hello world, this is a test document.")
    d.add_paragraph("Second paragraph.")
    buf = BytesIO()
    d.save(buf)
    assert extract_text("essay.docx", buf.getvalue()) == "Hello world, this is a test document.\n\nSecond paragraph."
    assert extract_text("a.txt", "line one\r\n\r\n\r\nline two".encode()) == "line one\n\nline two"
    with pytest.raises(ExtractionError):
        extract_text("a.exe", b"xx")


def test_ai_windows_cover_every_sentence():
    sents = split_sentences(" ".join(f"Sentence number {i} has exactly seven words." for i in range(60)))
    wins = make_windows(sents, target=120)
    covered = {k for a, b in wins for k in range(a, b)}
    assert covered == set(range(len(sents)))
    assert all(b > a for a, b in wins)


def test_ai_blocks_respect_paragraphs_and_merge_tiny_ones():
    long_para = " ".join(f"Sentence {i} in this paragraph has a fair number of words." for i in range(6))
    text = f"Short heading line\n\n{long_para}\n\n{long_para}\n\nA tiny closing remark here."
    sents = split_sentences(text)
    blocks = paragraph_blocks(sents)
    assert [(a, b) for a, b in blocks] == [(0, 7), (7, 14)]  # heading -> next para, closer -> previous
    for a, b in block_windows(sents):
        assert len({sents[k].paragraph for k in range(a, b)} - {0, 3}) <= 1
