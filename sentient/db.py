"""SQLite knowledge base: schema and connections.

One file, WAL mode, FTS5 for keyword search. Embeddings are float32 blobs on
chunks; search does brute-force cosine in numpy (fine for ~1M chunks on an M-series Mac).
"""
from __future__ import annotations

import sqlite3
import threading
import time

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id            INTEGER PRIMARY KEY,
    source        TEXT NOT NULL,            -- mail | messages | notes | calendar | files | screenshots | demo
    ext_id        TEXT NOT NULL,            -- stable id within the source
    kind          TEXT NOT NULL,            -- email | message | note | event | file | screenshot
    title         TEXT NOT NULL DEFAULT '',
    body          TEXT NOT NULL DEFAULT '',
    author        TEXT,
    participants  TEXT NOT NULL DEFAULT '[]',  -- JSON list
    ts            REAL NOT NULL,            -- when it happened (sent / modified / event start)
    url           TEXT,                     -- file path, message:// link, etc.
    meta          TEXT NOT NULL DEFAULT '{}',  -- JSON: source-specific (event end, location, attachments...)
    hash          TEXT NOT NULL,            -- content hash; reprocess when it changes
    ingested_at   REAL NOT NULL,
    indexed_at    REAL,                     -- chunked + embedded
    extracted_at  REAL,                     -- structured extraction done
    UNIQUE(source, ext_id)
);
CREATE INDEX IF NOT EXISTS items_ts ON items(ts);
CREATE INDEX IF NOT EXISTS items_kind ON items(kind);

CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
    title, body, author, content='items', content_rowid='id', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS items_ai AFTER INSERT ON items BEGIN
  INSERT INTO items_fts(rowid, title, body, author) VALUES (new.id, new.title, new.body, new.author);
END;
CREATE TRIGGER IF NOT EXISTS items_ad AFTER DELETE ON items BEGIN
  INSERT INTO items_fts(items_fts, rowid, title, body, author) VALUES ('delete', old.id, old.title, old.body, old.author);
END;
CREATE TRIGGER IF NOT EXISTS items_au AFTER UPDATE OF title, body, author ON items BEGIN
  INSERT INTO items_fts(items_fts, rowid, title, body, author) VALUES ('delete', old.id, old.title, old.body, old.author);
  INSERT INTO items_fts(rowid, title, body, author) VALUES (new.id, new.title, new.body, new.author);
END;

CREATE TABLE IF NOT EXISTS chunks (
    id         INTEGER PRIMARY KEY,
    item_id    INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    idx        INTEGER NOT NULL,
    text       TEXT NOT NULL,
    embedding  BLOB,                        -- float32, L2-normalised
    model      TEXT                         -- embedding model id that produced it
);
CREATE INDEX IF NOT EXISTS chunks_item ON chunks(item_id);

-- Structured facts pulled out of items: subscriptions, flights, hotels, receipts, tasks...
CREATE TABLE IF NOT EXISTS extractions (
    id         INTEGER PRIMARY KEY,
    item_id    INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,               -- subscription | flight | hotel | car | receipt | task | meeting
    data       TEXT NOT NULL,               -- JSON
    ts         REAL,                        -- the date that matters (renewal date, departure, purchase)
    confidence REAL NOT NULL DEFAULT 0.5,
    method     TEXT NOT NULL DEFAULT 'rules' -- rules | llm
);
CREATE INDEX IF NOT EXISTS extractions_kind ON extractions(kind, ts);

CREATE TABLE IF NOT EXISTS entities (
    id       INTEGER PRIMARY KEY,
    kind     TEXT NOT NULL,                 -- person | org | project | place
    name     TEXT NOT NULL,
    key      TEXT NOT NULL UNIQUE,          -- normalised (email address or lowercase name)
    meta     TEXT NOT NULL DEFAULT '{}',
    last_seen REAL
);
CREATE TABLE IF NOT EXISTS mentions (
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    item_id   INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    PRIMARY KEY (entity_id, item_id)
);

-- Sidekick output: things worth your attention, each with suggested actions.
CREATE TABLE IF NOT EXISTS cards (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,              -- subscription | meeting_prep | travel | expense | task | digest
    dedupe_key  TEXT NOT NULL UNIQUE,       -- re-running the detectors updates rather than duplicates
    title       TEXT NOT NULL,
    summary     TEXT NOT NULL DEFAULT '',
    body_md     TEXT NOT NULL DEFAULT '',
    actions     TEXT NOT NULL DEFAULT '[]', -- JSON [{label, type: open|task|dismiss, task?:{kind,title,params}, url?}]
    sources     TEXT NOT NULL DEFAULT '[]', -- JSON list of item ids
    due_ts      REAL,
    priority    INTEGER NOT NULL DEFAULT 2, -- 1 high .. 3 low
    status      TEXT NOT NULL DEFAULT 'new',-- new | seen | done | dismissed
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);

-- Work Sentient does for you. Anything consequential waits in awaiting_approval.
CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,              -- fill_form | book_travel | expense_report | cancel_subscription | custom | desktop
    title       TEXT NOT NULL,
    params      TEXT NOT NULL DEFAULT '{}',
    status      TEXT NOT NULL DEFAULT 'draft', -- draft | queued | running | awaiting_approval | approved | rejected | done | failed | cancelled
    card_id     INTEGER REFERENCES cards(id) ON DELETE SET NULL,
    pending     TEXT,                       -- JSON: the action waiting for approval
    result      TEXT,                       -- JSON / markdown summary
    artifacts   TEXT NOT NULL DEFAULT '[]', -- JSON list of {label, path}
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS task_steps (
    id        INTEGER PRIMARY KEY,
    task_id   INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    n         INTEGER NOT NULL,
    thought   TEXT,
    action    TEXT,                         -- JSON
    observation TEXT,
    screenshot TEXT,                        -- path
    ts        REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    name      TEXT PRIMARY KEY,
    cursor    TEXT,                         -- opaque per-connector resume point
    last_run  REAL,
    last_ok   REAL,
    status    TEXT,                         -- ok | unavailable | error
    detail    TEXT,
    items     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS runs (
    id        INTEGER PRIMARY KEY,
    kind      TEXT NOT NULL,                -- overnight | ingest | manual
    started   REAL NOT NULL,
    finished  REAL,
    status    TEXT NOT NULL DEFAULT 'running', -- running | ok | partial | failed | stopped
    stats     TEXT NOT NULL DEFAULT '{}',
    log       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS activity (
    id      INTEGER PRIMARY KEY,
    ts      REAL NOT NULL,
    kind    TEXT NOT NULL,
    message TEXT NOT NULL,
    data    TEXT NOT NULL DEFAULT '{}'
);

-- Facts about you used to fill forms (name, email, address, passport expiry...). Editable in the UI.
CREATE TABLE IF NOT EXISTS profile (
    key     TEXT PRIMARY KEY,
    value   TEXT NOT NULL,
    source  TEXT NOT NULL DEFAULT 'user',   -- user | inferred
    updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS briefings (
    id       INTEGER PRIMARY KEY,
    day      TEXT NOT NULL UNIQUE,          -- YYYY-MM-DD (local)
    body_md  TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""

_local = threading.local()


_create_lock = threading.Lock()


def connect(path=None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path or config.db_path()), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    # Switching to WAL and creating the schema can't wait on the busy timeout, so two threads
    # opening a brand-new database at once would see "database is locked": serialise, and retry
    # briefly for another process doing the same.
    with _create_lock:
        for attempt in range(20):
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(SCHEMA)
                break
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) or attempt == 19:
                    raise
                time.sleep(0.05 * (attempt + 1))
    return conn


def get() -> sqlite3.Connection:
    """A per-thread connection to the current SENTIENT_HOME database."""
    path = str(config.db_path())
    conn = getattr(_local, "conn", None)
    if conn is None or getattr(_local, "path", None) != path:
        conn = connect(path)
        _local.conn, _local.path = conn, path
    return conn


def reset_thread_connection() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
    _local.conn = None
    _local.path = None
