from __future__ import annotations

import logging
import os
import re
import threading
from typing import List

from nltk import data as nltk_data
from nltk.corpus import stopwords
from nltk.stem import PorterStemmer

from reelix_core.config import NLTK_PATH


# Set the lookup path here so indexing and query encoding share the bundled
# corpus even when NLTK was already imported. Honor explicit NLTK_DATA paths.
_bundled_nltk_path = str(NLTK_PATH)
if _bundled_nltk_path not in nltk_data.path:
    if os.environ.get("NLTK_DATA"):
        nltk_data.path.append(_bundled_nltk_path)
    else:
        nltk_data.path.insert(0, _bundled_nltk_path)

_stop_words_lock = threading.Lock()

try:
    _STOP_WORDS = set(stopwords.words("english"))
except Exception as _e:
    logging.getLogger(__name__).warning("Failed to preload NLTK stopwords: %s", _e)
    _STOP_WORDS = set()

_STEMMER = PorterStemmer()


def tokenize_for_bm25(text: str) -> List[str]:
    """
    Unified BM25 tokenizer shared between index-time and query-time.

    Uses regex tokenization (faster, deterministic, no NLTK Punkt dependency). Splits on non-alphanumeric boundaries, removes stopwords, applies Porter stemming.

    Used by both the data pipeline (index-time) and the query encoder (query-time) to ensure vocabulary consistency.
    """
    if not text or not isinstance(text, str):
        return []
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    with _stop_words_lock:
        sw = _STOP_WORDS
    filtered_tokens = [w for w in tokens if w not in sw]
    processed_tokens = [_STEMMER.stem(w) for w in filtered_tokens]
    return processed_tokens
