"""Typed helpers over the knowledge base. Modules may also use db.get() directly for
their own queries, but writes to shared tables should go through here."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import config, db


@dataclass
class Item:
    """One thing from your digital life, as produced by a connector."""
    source: str
    ext_id: str
    kind: str                 # email | message | note | event | file | screenshot
    title: str
    body: str
    ts: float
    author: str | None = None
    participants: list[str] = field(default_factory=list)
    url: str | None = None
    meta: dict = field(default_factory=dict)

    def content_hash(self) -> str:
        h = hashlib.sha1()
        for part in (self.title, self.body, self.author or "", json.dumps(self.meta, sort_keys=True, default=str)):
            h.update(part.encode("utf-8", "replace"))
            h.update(b"\x00")
        return h.hexdigest()


def _row(r) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in ("participants", "meta", "data", "actions", "sources", "params", "artifacts", "stats", "pending", "action"):
        if k in d and isinstance(d[k], str) and d[k][:1] in "[{":
            try:
                d[k] = json.loads(d[k])
            except json.JSONDecodeError:
                pass
    return d


def rows(sql: str, args: Iterable = ()) -> list[dict]:
    return [dict(_row(r) or {}) for r in db.get().execute(sql, tuple(args)).fetchall()]


def one(sql: str, args: Iterable = ()) -> dict | None:
    return _row(db.get().execute(sql, tuple(args)).fetchone())


# ---------------------------------------------------------------- items

def upsert_item(item: Item) -> tuple[int, bool]:
    """Insert or update by (source, ext_id). Returns (id, changed). Changed items are
    re-queued for indexing and extraction."""
    conn = db.get()
    h = item.content_hash()
    cur = conn.execute("SELECT id, hash FROM items WHERE source=? AND ext_id=?", (item.source, item.ext_id))
    existing = cur.fetchone()
    now = config.now()
    vals = (item.kind, item.title or "", item.body or "", item.author, json.dumps(item.participants),
            item.ts, item.url, json.dumps(item.meta, default=str), h)
    if existing is None:
        cur = conn.execute(
            "INSERT INTO items(kind,title,body,author,participants,ts,url,meta,hash,source,ext_id,ingested_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", vals + (item.source, item.ext_id, now))
        conn.commit()
        return cur.lastrowid, True
    if existing["hash"] == h:
        return existing["id"], False
    conn.execute(
        "UPDATE items SET kind=?,title=?,body=?,author=?,participants=?,ts=?,url=?,meta=?,hash=?,"
        " ingested_at=?, indexed_at=NULL, extracted_at=NULL WHERE id=?", vals + (now, existing["id"]))
    conn.execute("DELETE FROM chunks WHERE item_id=?", (existing["id"],))
    conn.execute("DELETE FROM extractions WHERE item_id=?", (existing["id"],))
    conn.commit()
    return existing["id"], True


def get_item(item_id: int) -> dict | None:
    return one("SELECT * FROM items WHERE id=?", (item_id,))


def items_between(start: float, end: float, kinds: list[str] | None = None) -> list[dict]:
    if kinds:
        q = ",".join("?" * len(kinds))
        return rows(f"SELECT * FROM items WHERE ts>=? AND ts<? AND kind IN ({q}) ORDER BY ts", [start, end, *kinds])
    return rows("SELECT * FROM items WHERE ts>=? AND ts<? ORDER BY ts", [start, end])


def counts_by_source() -> dict[str, int]:
    return {r["source"]: r["n"] for r in rows("SELECT source, COUNT(*) n FROM items GROUP BY source")}


# ---------------------------------------------------------------- sources

def source_state(name: str) -> dict:
    return one("SELECT * FROM sources WHERE name=?", (name,)) or {"name": name, "cursor": None}


def set_source_state(name: str, **fields: Any) -> None:
    conn = db.get()
    conn.execute("INSERT OR IGNORE INTO sources(name) VALUES(?)", (name,))
    if fields:
        sets = ",".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE sources SET {sets} WHERE name=?", (*fields.values(), name))
    conn.commit()


# ---------------------------------------------------------------- extractions

def add_extraction(item_id: int, kind: str, data: dict, ts: float | None, confidence: float = 0.5,
                   method: str = "rules") -> int:
    conn = db.get()
    cur = conn.execute("INSERT INTO extractions(item_id,kind,data,ts,confidence,method) VALUES(?,?,?,?,?,?)",
                       (item_id, kind, json.dumps(data, default=str), ts, confidence, method))
    conn.commit()
    return cur.lastrowid


def extractions(kind: str, since: float | None = None, until: float | None = None) -> list[dict]:
    sql = "SELECT * FROM extractions WHERE kind=?"
    args: list = [kind]
    if since is not None:
        sql += " AND ts>=?"; args.append(since)
    if until is not None:
        sql += " AND ts<?"; args.append(until)
    return rows(sql + " ORDER BY ts", args)


# ---------------------------------------------------------------- cards

def upsert_card(kind: str, dedupe_key: str, title: str, summary: str = "", body_md: str = "",
                actions: list | None = None, sources: list | None = None, due_ts: float | None = None,
                priority: int = 2) -> int:
    """Create or refresh a card. A card the user dismissed or completed stays that way."""
    conn = db.get()
    now = config.now()
    existing = conn.execute("SELECT id, status FROM cards WHERE dedupe_key=?", (dedupe_key,)).fetchone()
    payload = (kind, title, summary, body_md, json.dumps(actions or []), json.dumps(sources or []), due_ts, priority)
    if existing:
        conn.execute("UPDATE cards SET kind=?,title=?,summary=?,body_md=?,actions=?,sources=?,due_ts=?,priority=?,"
                     " updated_at=? WHERE id=?", payload + (now, existing["id"]))
        conn.commit()
        return existing["id"]
    cur = conn.execute("INSERT INTO cards(kind,title,summary,body_md,actions,sources,due_ts,priority,dedupe_key,"
                       " created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", payload + (dedupe_key, now, now))
    conn.commit()
    return cur.lastrowid


def cards(status: list[str] | None = None) -> list[dict]:
    status = status or ["new", "seen"]
    q = ",".join("?" * len(status))
    return rows(f"SELECT * FROM cards WHERE status IN ({q}) ORDER BY priority, COALESCE(due_ts, 9e18), id", status)


def set_card_status(card_id: int, status: str) -> None:
    db.get().execute("UPDATE cards SET status=?, updated_at=? WHERE id=?", (status, config.now(), card_id))
    db.get().commit()


# ---------------------------------------------------------------- tasks

def create_task(kind: str, title: str, params: dict | None = None, status: str = "draft",
                card_id: int | None = None) -> int:
    now = config.now()
    cur = db.get().execute("INSERT INTO tasks(kind,title,params,status,card_id,created_at,updated_at)"
                           " VALUES(?,?,?,?,?,?,?)", (kind, title, json.dumps(params or {}), status, card_id, now, now))
    db.get().commit()
    return cur.lastrowid


def get_task(task_id: int) -> dict | None:
    t = one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if t:
        t["steps"] = rows("SELECT * FROM task_steps WHERE task_id=? ORDER BY n", (task_id,))
    return t


def tasks(status: list[str] | None = None, limit: int = 100) -> list[dict]:
    if status:
        q = ",".join("?" * len(status))
        return rows(f"SELECT * FROM tasks WHERE status IN ({q}) ORDER BY updated_at DESC LIMIT ?", [*status, limit])
    return rows("SELECT * FROM tasks ORDER BY updated_at DESC LIMIT ?", (limit,))


_TASK_JSON = {"params", "pending", "artifacts"}


def update_task(task_id: int, **fields: Any) -> None:
    if not fields:
        return
    vals = [json.dumps(v, default=str) if k in _TASK_JSON and v is not None and not isinstance(v, str) else v
            for k, v in fields.items()]
    sets = ",".join(f"{k}=?" for k in fields)
    db.get().execute(f"UPDATE tasks SET {sets}, updated_at=? WHERE id=?", (*vals, config.now(), task_id))
    db.get().commit()


def add_task_step(task_id: int, thought: str | None, action: dict | None, observation: str | None,
                  screenshot: str | None = None) -> int:
    conn = db.get()
    n = conn.execute("SELECT COALESCE(MAX(n),0)+1 FROM task_steps WHERE task_id=?", (task_id,)).fetchone()[0]
    conn.execute("INSERT INTO task_steps(task_id,n,thought,action,observation,screenshot,ts) VALUES(?,?,?,?,?,?,?)",
                 (task_id, n, thought, json.dumps(action) if action is not None else None, observation, screenshot,
                  config.now()))
    conn.execute("UPDATE tasks SET updated_at=? WHERE id=?", (config.now(), task_id))
    conn.commit()
    return n


# ---------------------------------------------------------------- runs, activity, profile, briefings

def start_run(kind: str) -> int:
    cur = db.get().execute("INSERT INTO runs(kind, started) VALUES(?,?)", (kind, config.now()))
    db.get().commit()
    return cur.lastrowid


def finish_run(run_id: int, status: str, stats: dict, log: str = "") -> None:
    db.get().execute("UPDATE runs SET finished=?, status=?, stats=?, log=? WHERE id=?",
                     (config.now(), status, json.dumps(stats, default=str), log, run_id))
    db.get().commit()


def last_run(kind: str = "overnight") -> dict | None:
    return one("SELECT * FROM runs WHERE kind=? ORDER BY started DESC LIMIT 1", (kind,))


def log_activity(kind: str, message: str, data: dict | None = None) -> None:
    db.get().execute("INSERT INTO activity(ts,kind,message,data) VALUES(?,?,?,?)",
                     (config.now(), kind, message, json.dumps(data or {}, default=str)))
    db.get().commit()


def activity(limit: int = 50) -> list[dict]:
    return rows("SELECT * FROM activity ORDER BY ts DESC, id DESC LIMIT ?", (limit,))


def profile() -> dict[str, str]:
    return {r["key"]: r["value"] for r in rows("SELECT key, value FROM profile ORDER BY key")}


def set_profile(key: str, value: str, source: str = "user") -> None:
    """User-entered values always win over inferred ones."""
    conn = db.get()
    if source == "inferred":
        cur = conn.execute("SELECT source FROM profile WHERE key=?", (key,)).fetchone()
        if cur and cur["source"] == "user":
            return
    conn.execute("INSERT INTO profile(key,value,source,updated) VALUES(?,?,?,?) ON CONFLICT(key) DO UPDATE SET"
                 " value=excluded.value, source=excluded.source, updated=excluded.updated",
                 (key, value, source, config.now()))
    conn.commit()


def delete_profile(key: str) -> None:
    db.get().execute("DELETE FROM profile WHERE key=?", (key,))
    db.get().commit()


def save_briefing(day: str, body_md: str) -> None:
    db.get().execute("INSERT INTO briefings(day, body_md, created_at) VALUES(?,?,?) ON CONFLICT(day) DO UPDATE SET"
                     " body_md=excluded.body_md, created_at=excluded.created_at", (day, body_md, config.now()))
    db.get().commit()


def latest_briefing() -> dict | None:
    return one("SELECT * FROM briefings ORDER BY day DESC LIMIT 1")
