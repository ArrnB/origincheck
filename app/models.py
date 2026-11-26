"""Lazy, shared ML models (loaded on first use, kept in memory)."""
from __future__ import annotations

import logging
import threading

from .config import settings

log = logging.getLogger(__name__)
_lock = threading.Lock()
_cache: dict[str, object] = {}


def _get(name: str, loader):
    if name not in _cache:
        with _lock:
            if name not in _cache:
                log.info("loading model %s", name)
                _cache[name] = loader()
    return _cache[name]


def loaded() -> list[str]:
    return list(_cache)


def embedder():
    def load():
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(settings.embed_model, device="cpu")

    return _get("embedder", load)


def gpt2():
    def load():
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        tok = AutoTokenizer.from_pretrained(settings.ppl_model)
        model = AutoModelForCausalLM.from_pretrained(settings.ppl_model, dtype=torch.float32).eval()
        return tok, model

    return _get("gpt2", load)


def desklib():
    """desklib/ai-text-detector-v1.01: DeBERTa-v3-large encoder + mean pooling + linear head.
    Its repo ships a custom class, so we rebuild it from the raw weights instead."""

    def load():
        import torch
        from huggingface_hub import hf_hub_download
        from safetensors.torch import load_file
        from transformers import AutoConfig, AutoModel, AutoTokenizer

        name = settings.ai_model
        tok = AutoTokenizer.from_pretrained(name)
        cfg = AutoConfig.from_pretrained(name)
        base = AutoModel.from_config(cfg)
        head = torch.nn.Linear(cfg.hidden_size, 1)
        state = load_file(hf_hub_download(name, "model.safetensors"))
        base_state = {k.removeprefix("model."): v for k, v in state.items() if k.startswith("model.")}
        missing, _ = base.load_state_dict(base_state, strict=False)
        if len(missing) > 5:
            raise RuntimeError(f"detector weights did not load ({len(missing)} missing tensors)")
        head.load_state_dict({"weight": state["classifier.weight"], "bias": state["classifier.bias"]})
        return tok, base.eval(), head.eval()

    return _get("desklib", load)
