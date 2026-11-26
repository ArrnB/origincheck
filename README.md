# OriginCheck

A self-hosted plagiarism **and** AI-writing checker. Upload a PDF, DOCX or TXT (or paste text) and get a Turnitin-style report:

- **Similarity score** with colour-coded, numbered highlights per source (identical text vs. paraphrase)
- **Source list** with each source's share of the document, the matched passages side by side, and **APA 7 / MLA 9 citations** you can copy
- **AI-writing score** with sentence-level highlights (likely / possibly AI), plus perplexity, burstiness and chatbot-phrase signals
- Exclude quotes and bibliography, a local **repository** of past submissions (like Turnitin's student-paper database), scan history, PDF/JSON export, and dark mode

![Similarity report](docs/similarity-report.png)

| AI writing report | Upload |
|---|---|
| ![AI report](docs/ai-report.png) | ![Upload](docs/upload.png) |

## Quick start

```bash
cd origincheck
python3.12 -m venv .venv
.venv/bin/pip install --index-url https://download.pytorch.org/whl/cpu torch
.venv/bin/pip install -r requirements.txt
cp .env.example .env            # optional: add a search API key
.venv/bin/uvicorn app.main:app --port 8000
```

Open <http://localhost:8000>. The first scan downloads the models (~2 GB) into `~/.cache/huggingface`.
It runs on CPU. A 1,500-word essay takes about 1–2 minutes, mostly web search and the DeBERTa detector.

Run the tests with `.venv/bin/python -m pytest`. Try it with `samples/photosynthesis_essay.docx` (or `.pdf`). It mixes a paragraph copied from Wikipedia, a close paraphrase, two human-written paragraphs and one ChatGPT-style paragraph. Expected result: about 31% similarity (Wikipedia) and about 30% AI (only the ChatGPT-style paragraph).

Open a report straight on its AI tab with `#/scan/<id>/ai`.

## How it works

```
upload ─► extract text (pypdf / python-docx) ─► sentences + tokens with char offsets
            │
            ├─► PLAGIARISM ─ pick up to 30 sentences as queries
            │     ├─ web search (Brave / Google / SerpAPI / DuckDuckGo)
            │     ├─ Wikipedia API + OpenAlex (250M scholarly works, abstracts)
            │     └─ your local repository of earlier uploads
            │   fetch pages (trafilatura, PDFs too) ─► compare:
            │     1. exact: shared 5-word shingles, runs < 8 words ignored
            │     2. paraphrase: MiniLM sentence embeddings ≥ 0.80 cosine + content-word overlap check
            │   attribute every word to one source (best first) ─► score, sources, citations
            │
            └─► AI DETECTION (in parallel)
                  ├─ desklib/ai-text-detector-v1.01 (DeBERTa-v3-large) over ~120-word overlapping windows
                  │    inside each paragraph → per-sentence probability = mean of the windows covering it
                  ├─ GPT-2 perplexity & burstiness (GPTZero-style signals)
                  └─ chatbot stock-phrase frequency ("delve", "tapestry", "it is important to note", …)
```

**Scores**

| Score | Meaning |
|---|---|
| Similarity % | matched words ÷ words in the document (bibliography excluded). Each word counts for one source only, so the source percentages add up to the total |
| AI % | words in sentences with probability ≥ 0.65 ÷ words of prose analysed (headings and bibliography skipped). Cut-offs are deliberately conservative (likely ≥ 0.85, possibly ≥ 0.65) because a false accusation costs more than a miss. Under 20% is shown as `*N%` because false positives are more common there (Turnitin does the same) |

The colour bands follow Turnitin's: blue 0%, green 1–24%, yellow 25–49%, orange 50–74%, red 75–100%.

## Configuration (`.env`)

| Variable | Default | |
|---|---|---|
| `SEARCH_PROVIDER` | `auto` | `brave`, `google`, `serpapi`, `duckduckgo`, `none`. `auto` uses the first key it finds, else DuckDuckGo |
| `BRAVE_API_KEY` | | [Brave Search API](https://brave.com/search/api/). Best option: fast, has a free tier |
| `GOOGLE_API_KEY`, `GOOGLE_CSE_ID` | | Google Programmable Search (closed to new customers) |
| `SERPAPI_KEY` | | [SerpAPI](https://serpapi.com) Google results |
| `MAX_QUERIES` / `MAX_SOURCES` | 30 / 20 | search depth vs. speed |
| `MIN_MATCH_WORDS` | 8 | shortest exact match that counts |
| `SEMANTIC_THRESHOLD` | 0.80 | lower it to catch looser paraphrase (more false positives) |
| `AI_DETECTOR` | `desklib` | `perplexity` = GPT-2-only heuristic (light, much weaker) |
| `ENABLE_PERPLEXITY` | true | GPT-2 metrics in the AI report |
| `ORIGINCHECK_CONTACT` | | email or URL added to the User-Agent. Wikipedia rate-limits anonymous bots, so set this if you see 429 errors |

DuckDuckGo needs no key but is unofficial and rate-limited, so heavy use will get throttled. For real use, add a Brave key.

## API

| Method | Path | |
|---|---|---|
| `POST` | `/api/scans` | multipart: `file` **or** `text` (+ `title`); option fields `use_web`, `use_scholarly`, `use_repository`, `save_to_repository`, `exclude_quotes`, `exclude_bibliography`, `semantic`, `run_ai` (`true`/`false`) → `{id}` |
| `GET` | `/api/scans/{id}` | status, progress, stage and the full `result` when done |
| `GET` | `/api/scans` | history |
| `DELETE` | `/api/scans/{id}` | delete a scan and its repository copy |
| `GET` | `/api/health` | active search provider, detector, repository size |

## Limitations (read before trusting a score)

- **Coverage.** Turnitin compares against billions of crawled pages, paywalled journals and every past student paper. This checks what a search engine returns for 30 sampled sentences, the open web pages it can download, Wikipedia, OpenAlex abstracts and your own repository. A low score means "nothing found", not "original".
- **AI detection is probabilistic.** The classifier tops the RAID benchmark, but RAID uses older models, and accuracy drops on text from newer models, on heavily edited text, on non-native English and on short passages (< 300 words). Use it to start a conversation, never as proof.
- Scanned (image-only) PDFs need OCR first.
- Scans run one at a time to keep memory predictable. The DeBERTa model needs ~2 GB RAM.

## Project layout

```
app/
  main.py        FastAPI routes + background scan queue
  extract.py     PDF / DOCX / TXT → clean text
  textutil.py    sentence splitter, tokens with offsets, quote/bibliography exclusion
  search.py      web, Wikipedia and OpenAlex search
  fetch.py       concurrent page download + main-text extraction (SSRF-guarded)
  plagiarism.py  shingle + embedding matching, attribution, report
  citations.py   APA 7 / MLA 9 generation
  ai_detect.py   DeBERTa windows, GPT-2 perplexity/burstiness, phrase signals
  models.py      lazy-loaded shared models
  store.py       SQLite: scan history + repository
static/          single-page UI (vanilla JS, no build step)
tests/           offline unit tests
samples/         a mixed test essay (copied, paraphrased, human and AI paragraphs)
```
