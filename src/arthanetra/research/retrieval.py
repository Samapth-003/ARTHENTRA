"""Search over dated evidence. Filters run before ranking, never after."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from ..catalogue.service import descendants
from ..models import Entity, Event, Passage, Statement
from ..settings import get_settings
from ..timeutil import as_cutoff, iso_utc

_WORD = re.compile(r"[a-z0-9]+")
_STOP = set(
    "a an and are as at be by did do does for from has have how in is it its of on or that the this to was "
    "were what when which who will with much many".split()
)


@dataclass(frozen=True)
class Evidence:
    kind: str
    text: str
    title: str
    url: str
    locator: str
    published_on: str
    entity_id: str | None
    voice: str


def tokens(text: str) -> list[str]:
    words = [w for w in _WORD.findall(text.lower()) if w not in _STOP]
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words]


def candidates(session: Session, code: str | None, entity_ids: list[str] | None, as_of=None) -> list[Evidence]:
    """Everything that passes the sector, company and release-date filters."""
    cutoff = iso_utc(as_cutoff(as_of))
    nodes = descendants(session, code) if code else None
    names = dict(session.execute(select(Entity.id, Entity.name)).all())
    out: list[Evidence] = []
    query = select(Passage).options(joinedload(Passage.document)).where(Passage.release_at <= cutoff)
    events = select(Event).where(Event.release_at <= cutoff)
    quotes = select(Statement).where(Statement.release_at <= cutoff)
    if nodes is not None:
        query, events = query.where(Passage.node_code.in_(nodes)), events.where(Event.node_code.in_(nodes))
    if entity_ids is not None:
        query = query.where(Passage.entity_id.in_(entity_ids))
        events = events.where(Event.entity_id.in_(entity_ids))
        quotes = quotes.where(Statement.entity_id.in_(entity_ids))
    for p in session.scalars(query):
        out.append(
            Evidence(
                "table",
                p.text,
                p.document.title,
                p.document.url,
                f"page {p.page}" if p.page else "",
                str(p.document.published_on),
                p.entity_id,
                p.voice,
            )
        )
    for e in session.scalars(events):
        out.append(
            Evidence(
                "event",
                f"{names.get(e.entity_id, '')}: {e.title} ({e.stage})",
                e.source_name,
                e.url,
                "",
                str(e.published_on),
                e.entity_id,
                "publisher",
            )
        )
    if nodes is None or entity_ids is not None:
        for s in session.scalars(quotes):
            out.append(
                Evidence(
                    "statement",
                    f"{s.speaker}, {s.role}, {names[s.entity_id]}: “{s.quote}”",
                    f"{names[s.entity_id]} statement",
                    s.url,
                    s.locator,
                    str(s.said_on),
                    s.entity_id,
                    "management",
                )
            )
    return out


def keyword_scores(query: str, texts: list[str]) -> np.ndarray:
    """BM25."""
    docs = [Counter(tokens(t)) for t in texts]
    lengths = np.array([sum(d.values()) for d in docs], dtype=float)
    average = lengths.mean() or 1
    scores = np.zeros(len(docs))
    for word in set(tokens(query)):
        counts = np.array([d[word] for d in docs], dtype=float)
        hits = int((counts > 0).sum())
        if hits:
            idf = math.log(1 + (len(docs) - hits + 0.5) / (hits + 0.5))
            scores += idf * counts * 2.5 / (counts + 1.5 * (0.25 + 0.75 * lengths / average))
    return scores


def latent_scores(query: str, texts: list[str]) -> np.ndarray:
    """Local latent-semantic search. Needs no model download."""
    from sklearn.decomposition import TruncatedSVD
    from sklearn.feature_extraction.text import TfidfVectorizer

    vectors = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)
    matrix = vectors.fit_transform(texts)
    size = min(64, min(matrix.shape) - 1)
    if size < 2:
        return keyword_scores(query, texts)
    svd = TruncatedSVD(size, random_state=0).fit(matrix)
    docs, q = svd.transform(matrix), svd.transform(vectors.transform([query]))[0]
    return docs @ q / (np.linalg.norm(docs, axis=1) * np.linalg.norm(q) + 1e-12)


@lru_cache(maxsize=1)
def _minilm():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")


def embedding_scores(query: str, texts: list[str]) -> np.ndarray:
    """MiniLM with a FAISS inner-product index. Optional extra: ``pip install .[semantic]``."""
    import faiss

    vectors = np.asarray(_minilm().encode([*texts, query], normalize_embeddings=True), dtype="float32")
    index = faiss.IndexFlatIP(vectors.shape[1])
    index.add(vectors[:-1])
    similar, order = index.search(vectors[-1:], len(texts))
    out = np.zeros(len(texts))
    out[order[0]] = similar[0]
    return out


METHODS = {"keyword": keyword_scores, "latent": latent_scores, "minilm": embedding_scores}


def search(
    session: Session,
    query: str,
    code: str | None = None,
    entity_ids: list[str] | None = None,
    as_of=None,
    limit: int = 5,
    method: str | None = None,
) -> list[Evidence]:
    pool = candidates(session, code, entity_ids, as_of)
    if not pool:
        return []
    method = method or ("minilm" if get_settings().semantic_search else "keyword")
    scores = METHODS[method](query, [f"{e.title} {e.text}" for e in pool])
    # Newer evidence wins ties.
    order = sorted(range(len(pool)), key=lambda i: (round(float(scores[i]), 6), pool[i].published_on), reverse=True)
    return [pool[i] for i in order[:limit] if scores[i] > 0]


def search_each(
    session: Session, query: str, entity_ids: list[str], code: str | None = None, as_of=None, limit: int = 2
) -> dict[str, list[Evidence]]:
    """Retrieve per company, so a well-covered peer cannot crowd out the others."""
    return {i: search(session, query, code, [i], as_of, limit) for i in entity_ids}
