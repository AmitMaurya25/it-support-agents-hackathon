"""Embedding providers. `local` needs no API key (hashed bag-of-words + bigrams) so Part 1 runs offline.
Use `openai`/`azure` for real semantic quality in the demo."""
import hashlib
import re
import numpy as np
from .config import settings

_STOP = set("a an the and or of to in on for with is are was be it my i me we you your do does how what why can not no this that at as by from if so".split())


class LocalHashEmbedder:
    dim = 768

    def _tokens(self, text: str):
        w = [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in _STOP]
        return w + [f"{a}_{b}" for a, b in zip(w, w[1:])]

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        for t in self._tokens(text):
            h = int(hashlib.md5(t.encode()).hexdigest(), 16)
            v[h % self.dim] += 1.0 if "_" not in t else 1.5
        n = np.linalg.norm(v)
        return v / n if n else v

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t).tolist() for t in texts]


class LangChainEmbedder:
    def __init__(self, provider: str):
        if provider == "azure":
            from langchain_openai import AzureOpenAIEmbeddings
            self.m = AzureOpenAIEmbeddings(model=settings.embeddings_model)
        else:
            from langchain_openai import OpenAIEmbeddings
            self.m = OpenAIEmbeddings(model=settings.embeddings_model)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self.m.embed_documents(texts)


_cache = None


def get_embedder():
    global _cache
    if _cache is None:
        p = settings.embeddings_provider
        _cache = LocalHashEmbedder() if p == "local" else LangChainEmbedder(p)
    return _cache
