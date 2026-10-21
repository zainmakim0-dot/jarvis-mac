import pytest

from sentient import db, store
from sentient.intel import index, search
from test_intel_kb import NOW, at, email, kb  # noqa: F401


@pytest.mark.parametrize("q, expected", [
    ("netflix price", '"netflix"* OR "price"*'),
    ('"quoted phrase"', '"quoted"* OR "phrase"*'),
    ("from:dana subject:proposal", '"dana"* OR "subject"* OR "proposal"*'),
    ("re-sign the e-mail", '"re" OR "sign"* OR "mail"*'),
    ("NEAR(a b) AND OR NOT", '"near"* OR "not"*'),
    ("café ünïcode 東京", '"café"* OR "ünïcode"* OR "東京"'),
    ("what's mine?", '"mine"*'),
    ("the", '"the"*'),
    ("*** ((( ::: ---", ""),
])
def test_fts_query_sanitising(q, expected):
    assert search.fts_query(q) == expected


@pytest.mark.parametrize("q", ['"', "a:b", "x -y", "(unbalanced", "col:val*", "NEAR/3", "'; DROP TABLE items;--",
                               "über-straße", "^start", "{a b}", "a + b", "😀 emoji"])
def test_nasty_queries_never_raise(kb, q):
    search.search(q)
    expr = search.fts_query(q)
    if expr:
        db.get().execute("SELECT rowid FROM items_fts WHERE items_fts MATCH ?", (expr,)).fetchall()


def test_hybrid_ranking_sanity(kb):
    hits = search.search("Netflix price change", k=5)
    assert hits[0]["item"]["id"] == kb["netflix_new"]
    ids = [h["item"]["id"] for h in hits]
    assert len(ids) == len(set(ids))  # one hit per item
    assert all(set(h) == {"item", "score", "snippet", "chunk_id"} for h in hits)
    assert hits[0]["score"] >= hits[-1]["score"]
    hits = search.search("revised proposal Dana")
    assert {kb["dana_thread"], kb["my_reply"]} <= {h["item"]["id"] for h in hits[:3]}


def test_filters(kb):
    hits = search.search("proposal", kinds=["note"])
    assert hits and all(h["item"]["kind"] == "note" for h in hits)
    hits = search.search("proposal", since=at(2026, 10, 19), until=at(2026, 10, 20))
    assert hits and all(at(2026, 10, 19) <= h["item"]["ts"] < at(2026, 10, 20) for h in hits)
    assert search.search("") == []


def test_snippet_plain_and_around_terms():
    body = ("Intro text that is not relevant at all. " * 20) + "The volume discount is 12% above 500 seats. " + \
           ("Trailing filler sentence here. " * 20)
    s = search.make_snippet(body, ["volume", "discount"])
    assert "volume discount" in s
    assert "<" not in s and "**" not in s
    assert len(s) <= 260
    assert s.startswith("…") and s.endswith("…")


def test_snippet_comes_from_matching_text(kb):
    hit = search.search("volume discount seats")[0]
    assert hit["item"]["id"] == kb["acme_note"]
    assert "Volume discount" in hit["snippet"]
    assert hit["chunk_id"] is not None


def test_recency_breaks_ties(fake_llm, monkeypatch):
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))
    old, _ = store.upsert_item(email("o", "Quarterly zebra report", "zebra numbers", at(2025, 1, 1), "A <a@a.com>"))
    new, _ = store.upsert_item(email("n", "Quarterly zebra report", "zebra numbers", at(2026, 10, 20), "A <a@a.com>"))
    index.index_pending()
    hits = search.search("zebra report")
    assert [h["item"]["id"] for h in hits[:2]] == [new, old]


def test_matrix_cache_refreshes(kb):
    search.search("netflix")
    key1 = search._cache.key
    search.search("netflix")
    assert search._cache.key == key1
    store.upsert_item(email("new1", "Kangaroo invoice", "kangaroo", at(2026, 10, 20), "K <k@k.com>"))
    index.index_pending()
    hits = search.search("kangaroo")
    assert search._cache.key != key1
    assert hits[0]["item"]["title"] == "Kangaroo invoice"
