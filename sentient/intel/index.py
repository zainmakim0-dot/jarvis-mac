"""Chunking + embeddings for the knowledge base.

    chunk_text(text, size=1200, overlap=150) -> list[str]
    chunk_header(item) -> str                  # "[email] Subject — From — 2026-10-21"
    index_pending(progress=None, limit=None, should_stop=None) -> int

Every chunk is stored with a one-line header naming what it came from, so a chunk read on its
own (by retrieval or by the answer model) still says which email / note / event it belongs to.
Embeddings are float32, L2-normalised blobs tagged with `models.embed_model_name()`; chunks whose
model differs from the current one are re-embedded (no re-chunking needed).
"""
from __future__ import annotations

import re
from typing import Callable

import numpy as np

from .. import config, db, models, store
from . import dates

MAX_CHARS_PER_ITEM = 200_000      # a 5 MB text file still gets ~170 chunks, not thousands
ITEM_BATCH = 48                   # items per embedding round trip

_SENT_RE = re.compile(r"(?<=[.!?。！？])[\"')\]]*\s+(?=[A-Z0-9\"'(\[¡¿]|[^\x00-\x7f])|\n")


# ---------------------------------------------------------------- chunking

def _sentences(par: str) -> list[str]:
    parts = [p.strip() for p in _SENT_RE.split(par)]
    return [p for p in parts if p]


def _hard_split(text: str, size: int) -> list[str]:
    """Split an over-long run of text at word boundaries (or hard, for unbroken strings)."""
    out = []
    while len(text) > size:
        cut = text.rfind(" ", size // 2, size)
        if cut <= 0:
            cut = size
        out.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        out.append(text)
    return out


def _tail(text: str, overlap: int) -> str:
    """The last ~`overlap` chars of text, starting at a sentence (or word) boundary."""
    if overlap <= 0 or len(text) <= overlap:
        return "" if overlap <= 0 else text
    window = text[-overlap:]
    for rx in (r"[.!?]\s+", r"\n", r"\s+"):
        m = re.search(rx, window)
        if m and m.end() < len(window):
            return window[m.end():].strip()
    return window.strip()


def chunk_text(text: str, size: int = 1200, overlap: int = 150) -> list[str]:
    """Split text into ~`size`-char chunks on paragraph, then sentence, then word boundaries.
    Consecutive chunks share ~`overlap` chars of context."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    # units: paragraphs, broken down into sentences / word runs when too long
    units: list[tuple[str, bool]] = []          # (text, starts a new paragraph)
    for par in re.split(r"\n\s*\n+", text):
        par = par.strip()
        if not par:
            continue
        if len(par) <= size:
            units.append((par, True))
            continue
        first = True
        for s in _sentences(par):
            for piece in (_hard_split(s, size) if len(s) > size else [s]):
                units.append((piece, first))
                first = False
    chunks: list[str] = []
    cur = ""
    for u, new_par in units:
        sep = "\n\n" if new_par else " "
        if not cur:
            cur = u
        elif len(cur) + len(sep) + len(u) <= size:
            cur = cur + sep + u
        else:
            chunks.append(cur)
            tail = _tail(cur, overlap)
            cur = (tail + " " + u) if tail and len(tail) + 1 + len(u) <= size else u
    if cur:
        chunks.append(cur)
    return chunks


# ---------------------------------------------------------------- headers

def _person(author: str | None) -> str:
    if not author:
        return ""
    m = re.match(r'\s*"?([^"<]+?)"?\s*<([^>]+)>', author)
    return m.group(1).strip() if m else author.strip()


def chunk_header(item: dict) -> str:
    kind = item.get("kind") or "item"
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    parts = [f"[{kind}] {(item.get('title') or '(untitled)').strip()[:140]}"]
    ts = item.get("ts")
    when = ""
    if ts:
        dt = dates.to_dt(float(ts))
        when = dt.strftime("%Y-%m-%d %H:%M") if kind == "event" and not meta.get("all_day") else dt.strftime("%Y-%m-%d")
    if kind == "email":
        who = _person(item.get("author"))
        if meta.get("from_me"):
            who = "from me" + (f" to {', '.join(map(str, meta.get('to') or []))[:80]}" if meta.get("to") else "")
        if who:
            parts.append(who)
    elif kind == "message":
        if meta.get("chat") and meta.get("chat") != item.get("title"):
            parts.append(str(meta["chat"])[:60])
    elif kind == "event":
        if meta.get("location"):
            parts.append(str(meta["location"])[:80])
    elif kind == "note" and meta.get("folder"):
        parts.append(f"folder {meta['folder']}")
    elif kind in ("file", "screenshot") and item.get("url"):
        parts.append(str(item["url"]).rsplit("/", 1)[-1][:80])
    if when:
        parts.append(when)
    return " — ".join(p for p in parts if p)


def item_chunks(item: dict, size: int = 1200, overlap: int = 150) -> list[str]:
    header = chunk_header(item)
    body = (item.get("body") or "")[:MAX_CHARS_PER_ITEM]
    pieces = chunk_text(body, size=size, overlap=overlap)
    if not pieces:
        return [header]
    return [f"{header}\n{p}" for p in pieces]


# ---------------------------------------------------------------- embedding

def _doc_texts(texts: list[str]) -> list[str]:
    """nomic-embed-text is trained with task prefixes; other models get the plain text."""
    if "nomic" in models.embed_model_name():
        return ["search_document: " + t for t in texts]
    return texts


def query_text(q: str) -> str:
    if "nomic" in models.embed_model_name():
        return "search_query: " + q
    return q


def _embed(texts: list[str]) -> np.ndarray:
    return models.embed(_doc_texts(texts)).astype(np.float32)


def _reembed_stale(model: str, progress, should_stop, budget: int | None) -> int:
    """Chunks embedded by another model (or not at all) get new vectors. Returns chunks done."""
    conn = db.get()
    done = 0
    while True:
        if should_stop and should_stop():
            break
        n = 256 if budget is None else min(256, budget - done)
        if n <= 0:
            break
        rows = conn.execute("SELECT id, text FROM chunks WHERE embedding IS NULL OR model IS NULL OR model != ?"
                            " LIMIT ?", (model, n)).fetchall()
        if not rows:
            break
        vecs = _embed([r["text"] for r in rows])
        conn.executemany("UPDATE chunks SET embedding=?, model=? WHERE id=?",
                         [(vecs[i].tobytes(), model, r["id"]) for i, r in enumerate(rows)])
        conn.commit()
        done += len(rows)
        if progress:
            progress(f"re-embedded {done} chunks with {model}")
    return done


def pending_count() -> int:
    return db.get().execute("SELECT COUNT(*) FROM items WHERE indexed_at IS NULL").fetchone()[0]


def index_pending(progress: Callable[[str], None] | None = None, limit: int | None = None,
                  should_stop: Callable[[], bool] | None = None) -> int:
    """Chunk + embed items with indexed_at NULL (and refresh chunks from an older embed model).
    Returns the number of items indexed. Resumable: stopping keeps everything done so far."""
    conn = db.get()
    model = models.embed_model_name()
    total = 0
    _reembed_stale(model, progress, should_stop, None if limit is None else limit * 20)
    while True:
        if should_stop and should_stop():
            break
        n = ITEM_BATCH if limit is None else min(ITEM_BATCH, limit - total)
        if n <= 0:
            break
        batch = store.rows("SELECT id, kind, title, body, author, ts, url, meta FROM items"
                           " WHERE indexed_at IS NULL ORDER BY ts DESC LIMIT ?", (n,))
        if not batch:
            break
        texts: list[str] = []
        owners: list[tuple[int, int]] = []
        for it in batch:
            for i, t in enumerate(item_chunks(it)):
                texts.append(t)
                owners.append((it["id"], i))
        vecs = _embed(texts) if texts else np.zeros((0, 1), np.float32)
        ids = [it["id"] for it in batch]
        q = ",".join("?" * len(ids))
        conn.execute(f"DELETE FROM chunks WHERE item_id IN ({q})", ids)
        conn.executemany("INSERT INTO chunks(item_id, idx, text, embedding, model) VALUES(?,?,?,?,?)",
                         [(owners[j][0], owners[j][1], texts[j], vecs[j].tobytes(), model) for j in range(len(texts))])
        conn.execute(f"UPDATE items SET indexed_at=? WHERE id IN ({q})", [config.now(), *ids])
        conn.commit()
        total += len(batch)
        if progress:
            progress(f"indexed {total} items ({len(texts)} chunks in last batch)")
    return total
