import os

import pytest

from sentient import db, models


@pytest.fixture(autouse=True)
def sentient_home(tmp_path, monkeypatch):
    """Every test gets an empty Sentient home and database."""
    monkeypatch.setenv("SENTIENT_HOME", str(tmp_path / "home"))
    db.reset_thread_connection()
    yield tmp_path / "home"
    db.reset_thread_connection()


@pytest.fixture
def fake_llm():
    """Route chat() to a scripted function and embeddings to the hash fallback.

    Usage:
        def test_x(fake_llm):
            fake_llm.reply = lambda messages, role, system, json: '{"ok": true}'
    """
    class Fake:
        reply = staticmethod(lambda messages, role, system, json: "{}" if json else "ok")
        calls: list = []

    fake = Fake()

    def chat(messages, role, system, json):
        fake.calls.append({"messages": messages, "role": role, "system": system, "json": json})
        return fake.reply(messages, role, system, json)

    with models.override(chat=chat, embed=lambda texts: models._hash_embed(texts)):
        yield fake


def live() -> bool:
    return os.environ.get("SENTIENT_LIVE") == "1"
