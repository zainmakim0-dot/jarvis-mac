"""Hybrid search over the knowledge base.

    search(query, k=10, kinds=None, since=None, until=None) -> [{"item", "score", "snippet", "chunk_id"}]

Two rankings fused with reciprocal-rank fusion (RRF):
  * keyword — SQLite FTS5 bm25 over items (title weighted up), the user's query sanitised into
    safe FTS syntax: each term quoted, ORed, prefix-matched;
  * semantic — cosine similarity between the query embedding and every chunk embedding
    (brute force in numpy; the matrix is cached in memory until the chunk table changes).
One hit per item, with a plain-text snippet around the matched terms, and recency as a small
tie-breaker.
"""
from __future__ import annotations

import math
import re
import threading

import numpy as np

from .. import config, db, models, store
from .index import query_text

RRF_K = 60
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "did", "do", "does", "for", "from", "has", "have",
    "how", "i", "in", "is", "it", "its", "me", "my", "of", "on", "or", "our", "so", "that", "the", "their",
    "them", "there", "this", "to", "was", "we", "were", "what", "when", "where", "which", "who", "whom", "why",
    "will", "with", "you", "your", "about", "any", "should", "would", "could", "much", "many", "get", "got",
    "tell", "show", "find", "please", "i'm", "im", "am", "if", "then", "than", "into", "up", "out",
}
_TOKEN_RE = re.compile(r"[^\W_]+(?:['’][^\W_]+)?", re.UNICODE)


# ---------------------------------------------------------------- query parsing

def terms(query: str) -> list[str]:
    """Lower-cased meaningful terms of a free-text query (stopwords dropped unless that's all there is)."""
    toks = [t.lower().replace("’", "'") for t in _TOKEN_RE.findall(query or "")]
    toks = [t.split("'")[0] if t.endswith(("'s", "'t")) else t for t in toks]
    kept = [t for t in toks if t not in STOPWORDS and (len(t) > 1 or not t.isascii())]
    out: list[str] = []
    for t in kept or toks:
        if t and t not in out:
            out.append(t)
    return out[:24]


def fts_query(query: str) -> str:
    """Turn arbitrary user text into a safe FTS5 MATCH expression: "term"* OR "term"* ...
    Quotes, colons, hyphens, parentheses, NEAR/AND/OR keywords and unicode are all neutralised."""
    parts = []
    for t in terms(query):
        t = t.replace('"', "")
        if not t:
            continue
        parts.append(f'"{t}"*' if len(t) >= 3 else f'"{t}"')
    return " OR ".join(parts)


# ---------------------------------------------------------------- vector matrix cache

class _Matrix:
    def __init__(self) -> None:
        self.key = None
        self.chunk_ids = np.zeros(0, np.int64)
        self.item_ids = np.zeros(0, np.int64)
        self.kinds = np.zeros(0, object)
        self.ts = np.zeros(0, np.float64)
        self.mat = np.zeros((0, 1), np.float32)


_cache = _Matrix()
_cache_lock = threading.Lock()


def _matrix(model: str) -> _Matrix:
    conn = db.get()
    n, mx = conn.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM chunks WHERE model=?", (model,)).fetchone()
    key = (str(config.db_path()), n, mx, model)
    with _cache_lock:
        if _cache.key == key:
            return _cache
        rows = conn.execute("SELECT c.id, c.item_id, c.embedding, i.kind, i.ts FROM chunks c JOIN items i"
                            " ON i.id = c.item_id WHERE c.model=? AND c.embedding IS NOT NULL ORDER BY c.id",
                            (model,)).fetchall()
        dim = None
        keep = []
        for r in rows:
            b = r["embedding"]
            d = len(b) // 4
            if dim is None:
                dim = d
            if d == dim and d > 0:
                keep.append(r)
        m = _Matrix()
        m.key = key
        if keep:
            m.mat = np.frombuffer(b"".join(r["embedding"] for r in keep), dtype=np.float32).reshape(len(keep), dim)
            m.chunk_ids = np.fromiter((r["id"] for r in keep), np.int64, len(keep))
            m.item_ids = np.fromiter((r["item_id"] for r in keep), np.int64, len(keep))
            m.kinds = np.array([r["kind"] for r in keep], dtype=object)
            m.ts = np.fromiter((r["ts"] for r in keep), np.float64, len(keep))
        _cache.__dict__.update(m.__dict__)
        return _cache


def clear_cache() -> None:
    with _cache_lock:
        _cache.key = None


# ---------------------------------------------------------------- the two rankings

def _filters_sql(kinds, since, until, alias="i") -> tuple[str, list]:
    sql, args = "", []
    if kinds:
        sql += f" AND {alias}.kind IN ({','.join('?' * len(kinds))})"
        args += list(kinds)
    if since is not None:
        sql += f" AND {alias}.ts >= ?"
        args.append(float(since))
    if until is not None:
        sql += f" AND {alias}.ts < ?"
        args.append(float(until))
    return sql, args


def keyword_ranking(query: str, n: int = 100, kinds=None, since=None, until=None) -> list[int]:
    expr = fts_query(query)
    if not expr:
        return []
    fsql, fargs = _filters_sql(kinds, since, until)
    try:
        rows = db.get().execute(
            "SELECT i.id, bm25(items_fts, 4.0, 1.0, 2.0) r FROM items_fts JOIN items i ON i.id = items_fts.rowid"
            f" WHERE items_fts MATCH ?{fsql} ORDER BY r LIMIT ?", [expr, *fargs, n]).fetchall()
    except Exception:  # noqa: BLE001 — a malformed expression must never break search
        return []
    return [r["id"] for r in rows]


def semantic_ranking(query: str, n: int = 100, kinds=None, since=None, until=None) -> list[tuple[int, int, float]]:
    """[(item_id, best_chunk_id, cosine)] best first."""
    model = models.embed_model_name()
    m = _matrix(model)
    if not len(m.chunk_ids):
        return []
    try:
        q = models.embed([query_text(query)])[0]
    except Exception:  # noqa: BLE001 — embedding backend down: keyword search still works
        return []
    if q.shape[0] != m.mat.shape[1]:
        return []
    sims = m.mat @ q
    mask = np.ones(len(sims), bool)
    if kinds:
        mask &= np.isin(m.kinds, list(kinds))
    if since is not None:
        mask &= m.ts >= float(since)
    if until is not None:
        mask &= m.ts < float(until)
    idx = np.nonzero(mask)[0]
    if not len(idx):
        return []
    sims_f = sims[idx]
    top = min(len(idx), n * 4)
    part = np.argpartition(-sims_f, top - 1)[:top]
    order = part[np.argsort(-sims_f[part])]
    out: list[tuple[int, int, float]] = []
    seen: set[int] = set()
    for j in order:
        gi = idx[j]
        iid = int(m.item_ids[gi])
        if iid in seen:
            continue
        seen.add(iid)
        out.append((iid, int(m.chunk_ids[gi]), float(sims_f[j])))
        if len(out) >= n:
            break
    return out


# ---------------------------------------------------------------- snippets

def _term_rx(ts: list[str]) -> re.Pattern | None:
    ts = [t for t in ts if len(t) >= 2]
    if not ts:
        return None
    alts = sorted({re.escape(t[:-1] if len(t) > 4 and t.endswith("s") else t) for t in ts}, key=len, reverse=True)
    return re.compile(r"(?<!\w)(?:" + "|".join(alts) + r")\w*", re.I)


def make_snippet(text: str, query_terms: list[str], width: int = 240) -> str:
    """A plain (highlight-free) excerpt of `text` around the densest cluster of matched terms."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= width:
        return text
    rx = _term_rx(query_terms)
    pos = [m.start() for m in rx.finditer(text)] if rx else []
    if not pos:
        cut = text.rfind(" ", 0, width)
        return text[:cut if cut > width // 2 else width].rstrip(" ,;:") + "…"
    best, best_n = pos[0], 0
    j = 0
    for i, p in enumerate(pos):
        while pos[j] < p - width * 0.6:
            j += 1
        if i - j + 1 > best_n:
            best_n, best = i - j + 1, pos[j]
    start = max(0, best - width // 4)
    if start > 0:
        sp = text.find(" ", start)
        start = sp + 1 if 0 <= sp < best else start
    end = min(len(text), start + width)
    if end < len(text):
        sp = text.rfind(" ", start + width // 2, end)
        end = sp if sp > 0 else end
    return ("…" if start > 0 else "") + text[start:end].strip(" ,;:") + ("…" if end < len(text) else "")


def _strip_header(chunk: str) -> str:
    """Chunk text without its "[kind] title — ..." header line (header-only chunks become "")."""
    if chunk.startswith("["):
        return chunk.split("\n", 1)[1] if "\n" in chunk else ""
    return chunk


def _best_chunk(item_id: int, query_terms: list[str]) -> tuple[int | None, str]:
    rows = db.get().execute("SELECT id, text FROM chunks WHERE item_id=? ORDER BY idx", (item_id,)).fetchall()
    if not rows:
        return None, ""
    rx = _term_rx(query_terms)
    if rx is None:
        return rows[0]["id"], _strip_header(rows[0]["text"])
    best = max(rows, key=lambda r: len(rx.findall(_strip_header(r["text"]))))
    return best["id"], _strip_header(best["text"])


# ---------------------------------------------------------------- fusion

def _recency(ts: float, now: float) -> float:
    """1.0 for now, decaying with distance (past or future) over ~3 months."""
    return math.exp(-abs(now - ts) / (86400 * 90))


def search(query: str, k: int = 10, kinds: list[str] | None = None, since: float | None = None,
           until: float | None = None) -> list[dict]:
    query = (query or "").strip()
    if not query or k <= 0:
        return []
    n = max(50, k * 5)
    kw = keyword_ranking(query, n, kinds, since, until)
    sem = semantic_ranking(query, n, kinds, since, until)
    scores: dict[int, float] = {}
    for r, iid in enumerate(kw):
        scores[iid] = scores.get(iid, 0.0) + 1.0 / (RRF_K + r + 1)
    sem_chunk: dict[int, int] = {}
    for r, (iid, cid, _cos) in enumerate(sem):
        scores[iid] = scores.get(iid, 0.0) + 1.0 / (RRF_K + r + 1)
        sem_chunk[iid] = cid
    if not scores:
        return []
    ids = sorted(scores, key=scores.get, reverse=True)[: k * 3]
    q = ",".join("?" * len(ids))
    items = {r["id"]: r for r in store.rows(f"SELECT * FROM items WHERE id IN ({q})", ids)}
    now = config.now()
    for iid in ids:
        if iid in items:
            scores[iid] += 1e-4 * _recency(items[iid]["ts"], now)
    ids = sorted((i for i in ids if i in items), key=scores.get, reverse=True)[:k]
    qt = terms(query)
    out = []
    for iid in ids:
        it = items[iid]
        cid = sem_chunk.get(iid)
        rx = _term_rx(qt)
        body = it.get("body") or ""
        if rx and rx.search(body):
            text = body
            if cid is None or not rx.search(_chunk_text(cid)):
                cid, _ = _best_chunk(iid, qt)
        elif cid is not None:
            text = _strip_header(_chunk_text(cid))
        else:
            cid, text = _best_chunk(iid, qt)
            text = text or body or it.get("title") or ""
        if not text.strip():
            text = it.get("title") or ""
        out.append({"item": it, "score": round(scores[iid], 6), "snippet": make_snippet(text, qt),
                    "chunk_id": cid})
    return out


def _chunk_text(cid: int) -> str:
    r = db.get().execute("SELECT text FROM chunks WHERE id=?", (cid,)).fetchone()
    return r["text"] if r else ""
