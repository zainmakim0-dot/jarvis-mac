import numpy as np

from sentient import db, models, store
from sentient.intel import index, search
from test_intel_kb import NOW, at, email


def test_chunk_short_and_empty():
    assert index.chunk_text("") == []
    assert index.chunk_text("   \n ") == []
    assert index.chunk_text("Hello there.") == ["Hello there."]


def test_chunk_prefers_paragraph_boundaries():
    paras = [f"Paragraph {i}. " + "word " * 40 for i in range(10)]
    text = "\n\n".join(p.strip() for p in paras)
    chunks = index.chunk_text(text, size=600, overlap=0)
    assert len(chunks) > 1
    assert all(len(c) <= 600 for c in chunks)
    # every chunk starts at a paragraph start when there's no overlap
    assert all(c.startswith("Paragraph") for c in chunks)
    assert "".join(chunks).count("Paragraph") == 10


def test_chunk_long_paragraph_splits_on_sentences_with_overlap():
    sents = [f"Sentence number {i} talks about topic {i}." for i in range(80)]
    text = " ".join(sents)
    chunks = index.chunk_text(text, size=400, overlap=80)
    assert len(chunks) > 3
    assert all(len(c) <= 400 for c in chunks)
    for c in chunks:
        assert c.rstrip().endswith(".")  # no sentence cut in half
    # consecutive chunks share some context
    assert any(chunks[i].split()[-1] in chunks[i + 1] for i in range(len(chunks) - 1))
    # nothing lost
    for s in sents:
        assert any(s in c for c in chunks)


def test_chunk_unbroken_text_is_hard_split():
    text = "x" * 3000
    chunks = index.chunk_text(text, size=1000, overlap=0)
    assert all(len(c) <= 1000 for c in chunks)
    assert sum(len(c) for c in chunks) == 3000


def test_chunk_header_formats():
    e = {"kind": "email", "title": "Q4 plan", "author": "Dana W <dana@acme.com>", "ts": at(2026, 10, 19), "meta": {}}
    assert index.chunk_header(e) == "[email] Q4 plan — Dana W — 2026-10-19"
    ev = {"kind": "event", "title": "Review", "ts": at(2026, 10, 22, 10), "meta": {"location": "Zoom"}}
    assert index.chunk_header(ev) == "[event] Review — Zoom — 2026-10-22 10:00"
    assert index.item_chunks({"kind": "note", "title": "Empty", "body": "", "ts": at(2026, 1, 1), "meta": {}}) \
        == ["[note] Empty — 2026-01-01"]


def test_index_pending_and_reembed(fake_llm, monkeypatch):
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))
    a, _ = store.upsert_item(email("a", "Hello", "Body one. " * 300, at(2026, 10, 1), "X <x@x.com>"))
    b, _ = store.upsert_item(email("b", "Other", "short", at(2026, 10, 2), "Y <y@y.com>"))
    assert index.pending_count() == 2
    assert index.index_pending() == 2
    assert index.pending_count() == 0
    rows = store.rows("SELECT * FROM chunks WHERE item_id=? ORDER BY idx", (a,))
    assert len(rows) > 1
    assert all(r["text"].startswith("[email] Hello") for r in rows)
    assert {r["model"] for r in rows} == {models.embed_model_name()} == {"override"}
    v = np.frombuffer(rows[0]["embedding"], dtype=np.float32)
    assert abs(np.linalg.norm(v) - 1) < 1e-4
    # chunks from an older embed model are re-embedded (not re-chunked)
    db.get().execute("UPDATE chunks SET model='old-model', embedding=NULL")
    db.get().commit()
    n_chunks = store.one("SELECT COUNT(*) n FROM chunks")["n"]
    assert index.index_pending() == 0
    assert store.one("SELECT COUNT(*) n FROM chunks WHERE model='override' AND embedding IS NOT NULL")["n"] == n_chunks
    # a changed item is re-chunked
    store.upsert_item(email("b", "Other", "now longer text about invoices", at(2026, 10, 2), "Y <y@y.com>"))
    assert index.index_pending() == 1
    assert "invoices" in store.one("SELECT text FROM chunks WHERE item_id=?", (b,))["text"]
    search.clear_cache()


def test_index_pending_limit_and_stop(fake_llm):
    for i in range(10):
        store.upsert_item(email(f"m{i}", f"Mail {i}", "text", at(2026, 10, 1) + i, "X <x@x.com>"))
    assert index.index_pending(limit=3) == 3
    assert index.pending_count() == 7
    assert index.index_pending(should_stop=lambda: True) == 0
    assert index.index_pending() == 7
