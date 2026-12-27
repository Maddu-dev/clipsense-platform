import hashlib
import logging
import math
import re
import threading

from .config import get_settings

logger = logging.getLogger(__name__)


class HashingEmbedder:
    """Deterministic 384-dim lexical-semantic embedder for tests and offline fallback."""

    dimensions = 384
    model_name = "hashing-v1"

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dimensions
            tokens = re.findall(r"[a-z0-9]+", text.lower())
            for token in tokens:
                digest = hashlib.sha256(token.encode()).digest()
                idx = int.from_bytes(digest[:4], "big") % self.dimensions
                sign = 1.0 if digest[4] % 2 == 0 else -1.0
                vec[idx] += sign
                for i in range(len(token) - 2):
                    tri = token[i : i + 3]
                    t_idx = int.from_bytes(hashlib.sha256(tri.encode()).digest()[:4], "big") % self.dimensions
                    vec[t_idx] += 0.25
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            vectors.append([v / norm for v in vec])
        return vectors


class FastEmbedEmbedder:
    def __init__(self, model_name: str) -> None:
        from fastembed import TextEmbedding

        self.model_name = model_name
        self.dimensions = 384
        self._model = TextEmbedding(model_name=model_name)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [vec.tolist() for vec in self._model.embed(texts)]


_embedder = None
_lock = threading.Lock()


def get_embedder():
    global _embedder
    if _embedder is None:
        with _lock:
            if _embedder is None:
                settings = get_settings()
                if settings.embedding_provider == "fastembed":
                    try:
                        _embedder = FastEmbedEmbedder(settings.embedding_model)
                    except Exception as exc:  # noqa: BLE001 - any init failure (missing model, download error) falls back
                        logger.warning("FastEmbed unavailable (%s); falling back to hashing embedder", exc)
                        _embedder = HashingEmbedder()
                else:
                    _embedder = HashingEmbedder()
    return _embedder
