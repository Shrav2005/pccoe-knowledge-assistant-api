"""Corpus-learned vocabulary for spelling correction (no hand-written word lists).

The worker refreshes the `lexicon` table from the stored full-text vectors; queries are corrected against words that
actually occur in PCCOE's documents, using PostgreSQL trigram similarity.
"""
from __future__ import annotations

import re
import threading
import time

from sqlalchemy import text

from app.db.session import session_scope

_cache: dict = {"words": set(), "loaded": 0.0}
_lock = threading.Lock()
WORD = re.compile(r"^[a-z][a-z\-]{2,29}$")


def refresh_lexicon(max_words: int = 80000) -> int:
    """Rebuild the vocabulary from chunk tsvectors (unstemmed 'simple' lexemes are stored alongside English stems)."""
    with session_scope() as s:
        s.execute(text("SET LOCAL statement_timeout = '600s'"))
        rows = s.execute(text(
            "SELECT word, ndoc FROM ts_stat('SELECT tsv FROM chunks WHERE level = ''child''') "
            "WHERE length(word) BETWEEN 3 AND 30 AND word ~ '^[a-z][a-z-]+$' AND ndoc >= 2 ORDER BY ndoc DESC LIMIT :n"),
            {"n": max_words}).all()
        if not rows:
            return 0
        s.execute(text("TRUNCATE lexicon"))
        s.execute(text("INSERT INTO lexicon(word, ndoc) SELECT unnest(CAST(:w AS text[])), unnest(CAST(:n AS int[]))"),
                  {"w": [r[0] for r in rows], "n": [int(r[1]) for r in rows]})
    with _lock:
        _cache["loaded"] = 0.0
    return len(rows)


def _load() -> None:
    with _lock:
        if time.time() - _cache["loaded"] < 600 and _cache["words"]:
            return
    with session_scope() as s:
        rows = s.execute(text("SELECT word, ndoc FROM lexicon")).all()
        total = s.scalar(text("SELECT max(ndoc) FROM lexicon")) or 1
    with _lock:
        _cache.update(words={r[0] for r in rows}, df={r[0]: int(r[1]) for r in rows}, total=int(total), loaded=time.time())


def _words() -> set[str]:
    _load()
    return _cache["words"]


def doc_freq(word: str) -> tuple[int | None, int]:
    """(number of child chunks containing the word, reference corpus size). None = word not in the learned vocabulary."""
    try:
        _load()
    except Exception:
        return None, 1
    # the most frequent word occurs in roughly half the chunks: use it to approximate the corpus size
    return _cache.get("df", {}).get(word.lower()), max(1, _cache.get("total", 1) * 2)


def correct(text_: str) -> dict[str, str]:
    """Return {misspelt_word: corrected_word} for words that do not occur in the corpus but have a close corpus match."""
    vocab = _words()
    if not vocab:
        return {}
    fixes: dict[str, str] = {}
    from app.knowledge.taxonomy import STOPWORDS  # Hinglish / Romanised-Marathi words are not English typos (mala -> malay)

    candidates = [w for w in re.findall(r"[a-z][a-z\-]+", text_.lower())
                  if WORD.match(w) and w not in vocab and w not in STOPWORDS and len(w) >= 4]
    if not candidates:
        return fixes
    with session_scope() as s:
        for w in dict.fromkeys(candidates):
            row = s.execute(text("SELECT word, similarity(word, :w) AS sim FROM lexicon WHERE word % :w "
                                 "ORDER BY similarity(word, :w) DESC, ndoc DESC LIMIT 1"), {"w": w}).first()
            if row and row.sim >= 0.45:
                fixes[w] = row.word
    return fixes


def apply(text_: str, fixes: dict[str, str]) -> str:
    if not fixes:
        return text_
    return re.sub(r"[A-Za-z][A-Za-z\-]+", lambda m: fixes.get(m.group(0).lower(), m.group(0)), text_)
