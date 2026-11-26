"""AI-writing detection.

Primary signal: a fine-tuned DeBERTa-v3 classifier (desklib/ai-text-detector-v1.01) run over
overlapping windows of ~120 words; each sentence gets the mean probability of the windows
that contain it (classifiers need context, single sentences are too noisy).

Supporting signals (GPTZero-style, shown for explainability):
  * perplexity  – how predictable the text is to GPT-2 (AI text tends to be low)
  * burstiness  – how much perplexity varies sentence to sentence (humans vary more)
  * stock phrases – frequency of words over-used by chat models ("delve", "tapestry", ...)

AI_DETECTOR=perplexity swaps the classifier for a pure GPT-2 heuristic (lighter, much weaker).
"""
from __future__ import annotations

import bisect
import math
import re
import statistics
from typing import Callable

from .config import settings
from .textutil import Document, Sentence

Progress = Callable[[str, float], None]

# Conservative cut-offs: in an academic setting a false accusation costs more than a miss, so
# (like Turnitin) we trade some recall for fewer false positives. Short passages sit near 0.5.
HIGH, MEDIUM = 0.85, 0.65
WINDOW_WORDS = 120
MIN_BLOCK_WORDS = 40

STOCK_PHRASES = [
    "delve", "delves", "delving", "tapestry", "testament to", "multifaceted", "intricate", "intricacies",
    "in today's fast-paced", "ever-evolving", "ever-changing", "navigate the complexities", "navigating",
    "underscore", "underscores", "pivotal", "realm", "seamless", "seamlessly", "leverage", "leveraging",
    "foster", "fostering", "embark", "showcase", "showcasing", "plays a crucial role", "crucial role",
    "it is important to note", "it's important to note", "it is worth noting", "furthermore", "moreover",
    "additionally", "in conclusion", "harness", "harnessing", "nuanced", "landscape", "paradigm",
    "holistic", "robust", "comprehensive", "a myriad of", "myriad", "vibrant", "bustling", "meticulous",
    "meticulously", "commendable", "invaluable", "unwavering", "resonate", "resonates", "elevate",
    "game-changer", "cutting-edge", "transformative", "notably", "in essence", "overall,",
]
_PHRASE_RES = [(p, re.compile(r"(?<![\w-])" + re.escape(p) + r"(?![\w-])", re.IGNORECASE)) for p in STOCK_PHRASES]


def make_windows(sents: list[Sentence], target: int = WINDOW_WORDS) -> list[tuple[int, int]]:
    """Half-overlapping windows of consecutive sentences, ~target words each. [start, end)."""
    windows, i, n = [], 0, len(sents)
    while i < n:
        j, words = i, 0
        while j < n and words < target:
            words += sents[j].words
            j += 1
        windows.append((i, j))
        if j >= n:
            break
        i += max(1, (j - i) // 2)
    return windows


def is_heading(s: Sentence, para_sizes: dict[int, int]) -> bool:
    return para_sizes.get(s.paragraph) == 1 and s.words < 12 and not re.search(r"[.!?:;\"”']$", s.text)


def paragraph_blocks(sents: list[Sentence], min_words: int = MIN_BLOCK_WORDS) -> list[tuple[int, int]]:
    """Group sentence indices by paragraph so windows never mix two paragraphs (a human paragraph
    next to an AI one shouldn't inherit its score). Tiny paragraphs are too noisy to score alone,
    so they merge into the next paragraph (the last one merges backwards)."""
    blocks: list[list[int]] = []
    for i, s in enumerate(sents):
        if blocks and sents[blocks[-1][-1]].paragraph == s.paragraph:
            blocks[-1].append(i)
        else:
            blocks.append([i])
    merged: list[list[int]] = []
    carry: list[int] = []
    for b in blocks:
        b = carry + b
        if sum(sents[i].words for i in b) < min_words:
            carry = b
            continue
        merged.append(b)
        carry = []
    if carry:
        if merged:
            merged[-1].extend(carry)
        else:
            merged.append(carry)
    return [(b[0], b[-1] + 1) for b in merged]


def block_windows(sents: list[Sentence]) -> list[tuple[int, int]]:
    out = []
    for a, b in paragraph_blocks(sents):
        out.extend((a + i, a + j) for i, j in make_windows(sents[a:b]))
    return out


def _classifier_scores(texts: list[str], progress: Progress) -> list[float]:
    import torch

    from .models import desklib

    tok, base, head = desklib()
    probs: list[float] = []
    batch = 4
    with torch.inference_mode():
        for b in range(0, len(texts), batch):
            enc = tok(texts[b:b + batch], padding=True, truncation=True, max_length=512, return_tensors="pt")
            hidden = base(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"]).last_hidden_state
            mask = enc["attention_mask"].unsqueeze(-1).float()
            pooled = (hidden * mask).sum(1) / mask.sum(1).clamp(min=1e-9)
            probs.extend(torch.sigmoid(head(pooled)).squeeze(-1).tolist())
            progress(f"AI detection ({min(b + batch, len(texts))}/{len(texts)} passages)",
                     40 + 50 * min(1.0, (b + batch) / len(texts)))
    return probs


def token_losses(text: str, starts: list[int]) -> list[list[float]]:
    """GPT-2 per-token loss, bucketed by sentence (sentence i covers chars >= starts[i])."""
    import torch

    from .models import gpt2

    tok, model = gpt2()
    enc = tok(text, return_offsets_mapping=True, add_special_tokens=False)
    ids, offsets = enc["input_ids"], enc["offset_mapping"]
    buckets: list[list[float]] = [[] for _ in starts]
    ctx = 512
    with torch.inference_mode():
        for c in range(0, len(ids), ctx):
            chunk = ids[max(0, c - 32): c + ctx]  # 32 tokens of overlap for context
            skip = c - max(0, c - 32)
            if len(chunk) < 2:
                continue
            t = torch.tensor([chunk])
            logits = model(t).logits[0, :-1]
            losses = torch.nn.functional.cross_entropy(logits, t[0, 1:], reduction="none").tolist()
            for k, loss in enumerate(losses):
                pos = k + 1
                if pos < skip:
                    continue
                char = offsets[max(0, c - 32) + pos][0]
                si = bisect.bisect_right(starts, char) - 1
                if si >= 0:
                    buckets[si].append(loss)
    return buckets


def analyze(doc: Document, progress: Progress | None = None) -> dict:
    progress = progress or (lambda *_: None)
    para_sizes: dict[int, int] = {}
    for s in doc.sentences:
        para_sizes[s.paragraph] = para_sizes.get(s.paragraph, 0) + 1
    sents = [s for s in doc.sentences if not s.excluded and s.words >= 3 and not is_heading(s, para_sizes)]
    total_words = sum(s.words for s in sents)
    if total_words < 50:
        return {"available": False, "reason": "At least 50 words of prose are needed for AI detection."}

    warnings = []
    if total_words < 300:
        warnings.append("Fewer than 300 words: AI detection is much less reliable on short texts.")

    # perplexity first (cheap, also feeds the fallback detector)
    ppl_metrics, losses = None, None
    if settings.enable_perplexity or settings.ai_detector == "perplexity":
        progress("Measuring perplexity & burstiness (GPT-2)", 35)
        try:
            end = sents[-1].end
            losses = token_losses(doc.text[:end], [s.start for s in sents])
            sent_ppl = [math.exp(sum(l) / len(l)) for l in losses if len(l) >= 4]
            flat = [x for l in losses for x in l]
            if flat and len(sent_ppl) >= 2:
                mean_ppl = statistics.fmean(sent_ppl)
                ppl_metrics = {
                    "perplexity": round(math.exp(sum(flat) / len(flat)), 1),
                    "burstiness": round(statistics.pstdev(sent_ppl) / mean_ppl, 2),
                    "sentence_ppl_min": round(min(sent_ppl), 1),
                    "sentence_ppl_max": round(max(sent_ppl), 1),
                }
        except Exception as exc:
            warnings.append(f"Perplexity metrics unavailable: {exc}")

    windows = block_windows(sents)
    engine = settings.ai_detector
    if engine == "perplexity":
        if losses is None:
            return {"available": False, "reason": "GPT-2 could not be loaded."}
        window_probs = []
        for a, b in windows:
            flat = [x for k in range(a, b) for x in losses[k]]
            ppl = math.exp(sum(flat) / len(flat)) if flat else 60.0
            window_probs.append(1 / (1 + math.exp(2.5 * (math.log(ppl) - math.log(35)))))
        model_name = f"{settings.ppl_model} perplexity heuristic"
    else:
        texts = [" ".join(s.text for s in sents[a:b]) for a, b in windows]
        # tiny paragraphs were merged into a neighbour; also score them alone (see below)
        para_words: dict[int, list[int]] = {}
        for k, s in enumerate(sents):
            para_words.setdefault(s.paragraph, []).append(k)
        tiny = [ks for ks in para_words.values()
                if sum(sents[k].words for k in ks) < MIN_BLOCK_WORDS and len(ks) < len(sents)]
        try:
            probs = _classifier_scores(texts + [" ".join(sents[k].text for k in ks) for ks in tiny], progress)
        except Exception as exc:
            return {"available": False, "reason": f"AI detector model failed to load: {exc}"}
        window_probs, tiny_probs = probs[:len(texts)], probs[len(texts):]
        model_name = settings.ai_model

    sums = [0.0] * len(sents)
    counts = [0] * len(sents)
    for (a, b), p in zip(windows, window_probs):
        for k in range(a, b):
            sums[k] += p
            counts[k] += 1
    sent_probs = [sums[k] / counts[k] if counts[k] else 0.0 for k in range(len(sents))]
    if engine != "perplexity":
        # a one-line paragraph shouldn't inherit a neighbour's verdict: keep the lower of its
        # merged score and its stand-alone score (conservative, fewer false positives)
        for ks, p in zip(tiny, tiny_probs):
            for k in ks:
                sent_probs[k] = min(sent_probs[k], p)

    out_sents = []
    ai_words = 0
    for s, p in zip(sents, sent_probs):
        label = "high" if p >= HIGH else "medium" if p >= MEDIUM else "human"
        if p >= MEDIUM:
            ai_words += s.words
        out_sents.append({"idx": s.idx, "start": s.start, "end": s.end, "prob": round(p, 3), "label": label})

    score = round(100 * ai_words / total_words, 1)
    mean_prob = sum(p * s.words for p, s in zip(sent_probs, sents)) / total_words

    text_lower = doc.text[: sents[-1].end]
    hits = [(p, len(rx.findall(text_lower))) for p, rx in _PHRASE_RES]
    hits = sorted([(p, c) for p, c in hits if c], key=lambda x: -x[1])

    return {
        "available": True,
        "engine": engine,
        "model": model_name,
        "score": score,
        "mean_probability": round(100 * mean_prob, 1),
        "low_confidence": 0 < score < 20,
        "words_analyzed": total_words,
        "passages": len(windows),
        "counts": {k: sum(1 for s in out_sents if s["label"] == k) for k in ("high", "medium", "human")},
        "sentences": out_sents,
        "metrics": ppl_metrics,
        "stock_phrases": {
            "per_1000_words": round(1000 * sum(c for _, c in hits) / total_words, 1),
            "top": [{"phrase": p, "count": c} for p, c in hits[:12]],
        },
        "warnings": warnings,
    }
