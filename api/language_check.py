"""Whether a document is mostly not English, for a warning at ingest when the dense
embedding model is English-only (the default ``BAAI/bge-small-en-v1.5``): such a
document's passages are still indexed and searched (BM25 and the multilingual reranker
read any language), but the dense leg matches them poorly. Nothing is refused."""

from __future__ import annotations

import re
from collections.abc import Sequence

from api.parsers.common import DocumentSection

# Words English text is full of and other languages' text (the multilingual profile's
# es, de, fr, pt, it, and any non-Latin script) almost never holds.
_ENGLISH_WORDS = frozenset(
    "the and of to is are for with that this be it from by was were you your or an "
    "not have has will would should can which their they there what when".split()
)
_WORD_RE = re.compile(r"[^\W\d_]+")
# Below this many words a document says too little to tell.
MIN_WORDS = 40
# English prose measured 0.17-0.29 (the eval corpora); the es, de and fr fixtures 0.
MAX_ENGLISH_SHARE = 0.05
_SAMPLE_CHARS = 20_000
# A model name with an "en" part of its own: bge-small-en-v1.5, e5-small-en.
_ENGLISH_ONLY_MODEL_RE = re.compile(r"(?:^|[-_/.])en(?:[-_.]|$)")


def english_only_model(model: str) -> bool:
    """Whether ``model`` names itself English-only (``bge-small-en-v1.5``)."""

    return bool(_ENGLISH_ONLY_MODEL_RE.search(model.lower()))


def mostly_not_english(sections: Sequence[DocumentSection]) -> bool:
    """Whether the start of a document's text is long enough to judge and holds almost
    none of English's most common words."""

    sample = " ".join(section.text for section in sections)[:_SAMPLE_CHARS]
    words = [word.lower() for word in _WORD_RE.findall(sample)]
    if len(words) < MIN_WORDS:
        return False
    english = sum(1 for word in words if word in _ENGLISH_WORDS)
    return english / len(words) < MAX_ENGLISH_SHARE


def language_warning(sections: Sequence[DocumentSection], dense_model: str) -> str | None:
    """The ingest warning for a mostly non-English document under an English-only dense
    model, or None."""

    if not english_only_model(dense_model) or not mostly_not_english(sections):
        return None
    return (
        f"Most of this document isn't English and the dense embedding model "
        f"({dense_model}) is English-only, so its passages may be found less often. "
        "A multilingual model is listed in .env.example (DENSE_EMBEDDING_MODEL)."
    )
