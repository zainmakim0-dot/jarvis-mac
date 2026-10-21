import json
import os
import time
from pathlib import Path

import pytest

from sentient import config, connectors, store
from sentient.connectors import screenshots
from sentient.connectors._util import html_to_text, read_text_file, rtf_to_text
from sentient.connectors.files import FilesConnector
from sentient.connectors.screenshots import ScreenshotsConnector, vision_available

from test_connectors_fixtures import build_files, render_text_png

EXTS = [".txt", ".md", ".pdf", ".csv", ".rtf", ".html", ".json"]


@pytest.fixture
def docs(tmp_path):
    return build_files(tmp_path)


def conn(docs, **kw):
    return FilesConnector(folders=[str(docs)], extensions=EXTS, max_bytes=10_000, **kw)


def test_files_fetch(docs):
    items = {Path(i.ext_id).name: i for i in conn(docs).fetch(None, 0)}
    assert set(items) == {"plan.txt", "notes.md", "itinerary.html", "receipt.pdf", "legacy.txt", "letter.rtf",
                          "data.csv"}
    p = items["receipt.pdf"]
    assert p.kind == "file" and p.title == "receipt.pdf" and p.url == str((docs / "trip/receipt.pdf").resolve())
    assert "Receipt total 42.50 EUR" in p.body and p.meta["ext"] == ".pdf" and p.meta["size"] > 0
    h = items["itinerary.html"].body
    assert "Lisbon" in h and "Hotel Avenida, check-in Nov 3" in h and ".a{}" not in h
    assert items["legacy.txt"].body == "Café au lait – menu"
    assert "Dear team," in items["letter.rtf"].body and "Helvetica" not in items["letter.rtf"].body
    assert "Q4 plan" in items["plan.txt"].body


def test_files_cursor_watermark(docs):
    c = conn(docs)
    assert len(list(c.fetch(None, 0))) == 7
    cur = c.new_cursor
    assert list(c.fetch(cur, 0)) == []
    later = time.time() + 100
    (docs / "plan.txt").write_text("Q4 plan: ship the beta by December.\n")
    os.utime(docs / "plan.txt", (later, later))
    changed = [i for i in c.fetch(c.new_cursor, 0)]
    assert [Path(i.ext_id).name for i in changed] == ["plan.txt"] and "December" in changed[0].body
    assert json.loads(c.new_cursor)[str(docs.resolve())]["mark"] <= time.time()   # future mtimes are clamped


def test_files_moved_in_with_old_mtime(docs):
    c = conn(docs)
    since = time.time() - 180 * 86400
    list(c.fetch(None, since))
    old = time.time() - 900 * 86400
    (docs / "moved-in.txt").write_text("moved in")
    os.utime(docs / "moved-in.txt", (old, old))      # like a copy that preserves the mtime
    names = [Path(i.ext_id).name for i in c.fetch(c.new_cursor, since)]
    assert names == ["moved-in.txt"]


def test_files_respects_since_and_cap(docs):
    old = time.time() - 400 * 86400
    os.utime(docs / "data.csv", (old, old))
    names = [Path(i.ext_id).name for i in conn(docs).fetch(None, time.time() - 180 * 86400)]
    assert "data.csv" not in names and len(names) == 6
    c = conn(docs, per_run=2)
    seen, cur = set(), None
    for _ in range(6):
        seen |= {i.ext_id for i in c.fetch(cur, 0)}
        cur = c.new_cursor
    assert len(seen) == 7


def test_files_check(tmp_path, docs):
    assert conn(docs).check()[0]
    ok, why = FilesConnector(folders=[str(tmp_path / "nope")], extensions=EXTS).check()
    assert not ok and "exist" in why
    ok, why = FilesConnector(folders=[], extensions=EXTS).check()
    assert not ok and "No folders" in why


def test_files_corrupt_pdf_does_not_stop_run(docs):
    (docs / "broken.pdf").write_bytes(b"%PDF-1.4 garbage")
    items = {Path(i.ext_id).name: i for i in conn(docs).fetch(None, 0)}
    assert "broken.pdf" in items and items["broken.pdf"].body == "" and len(items) == 8


def test_files_ingest_uses_settings(docs, monkeypatch):
    config.save_settings({"files": {"folders": [str(docs)], "max_bytes": 10_000}})
    r = connectors.ingest(["files"])
    assert r["files"]["status"] == "ok" and r["files"]["new"] == 7
    assert connectors.ingest(["files"])["files"]["new"] == 0


def test_text_helpers(tmp_path):
    assert html_to_text("<p>a&amp;b</p><br/><div>c</div>") == "a&b\n\nc"
    assert rtf_to_text(r"{\rtf1 Hello \b bold\b0\par next}") == "Hello bold\nnext"
    f = tmp_path / "u16.txt"
    f.write_bytes("héllo".encode("utf-16"))
    assert read_text_file(f) == "héllo"


# ---------------------------------------------------------------- screenshots

def test_screenshots_with_fake_ocr(tmp_path):
    d = tmp_path / "shots"
    d.mkdir()
    for n in ["Screenshot 2026-10-20 at 09.00.00.png", "Screen Shot 2020-01-01 at 1.00.00 PM.jpg",
              "holiday.png", "Screenshot notes.txt"]:
        (d / n).write_bytes(b"\x89PNG\r\n\x1a\n")
    c = ScreenshotsConnector(folder=d, ocr_fn=lambda p: ["Total due", "$42.00"])
    items = list(c.fetch(None, 0))
    assert sorted(i.title for i in items) == ["Screen Shot 2020-01-01 at 1.00.00 PM.jpg",
                                              "Screenshot 2026-10-20 at 09.00.00.png"]
    assert items[0].kind == "screenshot" and items[0].body == "Total due\n$42.00"
    assert items[0].url == items[0].ext_id and set(items[0].meta) == {"width", "height"}
    assert list(c.fetch(c.new_cursor, 0)) == []


def test_screenshots_bad_image_skipped(tmp_path):
    d = tmp_path / "shots"
    d.mkdir()
    (d / "Screenshot a.png").write_bytes(b"x")
    (d / "Screenshot b.png").write_bytes(b"x")

    def ocr(p):
        if p.name.endswith("a.png"):
            raise RuntimeError("bad image")
        return ["ok"]
    items = list(ScreenshotsConnector(folder=d, ocr_fn=ocr).fetch(None, 0))
    assert [i.title for i in items] == ["Screenshot b.png"]


def test_screenshots_check_missing_folder(tmp_path):
    ok, why = ScreenshotsConnector(folder=tmp_path / "nope", ocr_fn=lambda p: []).check()
    assert not ok and "doesn't exist" in why


@pytest.mark.skipif(not vision_available(), reason="Vision framework (pyobjc) not available")
def test_screenshots_real_ocr(tmp_path, monkeypatch):
    d = tmp_path / "shots"
    d.mkdir()
    png = d / "Screenshot 2026-10-21 at 10.00.00.png"
    if not render_text_png(png, ["Invoice total 42 dollars", "Due on November 3"]):
        pytest.skip("AppKit not available to render a test image")
    monkeypatch.setattr(screenshots, "screenshot_folder", lambda: d)
    r = connectors.ingest(["screenshots"])
    assert r["screenshots"]["status"] == "ok" and r["screenshots"]["new"] == 1
    row = store.one("SELECT * FROM items WHERE source='screenshots'")
    body = row["body"].lower()
    assert "invoice total 42 dollars" in body and "november 3" in body
    assert body.index("invoice") < body.index("november")      # top-to-bottom order
    assert row["meta"] == {"width": 1200, "height": 360}
