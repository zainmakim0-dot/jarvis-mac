"""Connectors read your sources into the knowledge base. They only ever read.

    registry() -> {name: Connector}
    ingest(names=None, progress=None) -> {source: {"new", "updated", "status", "detail"}}
    permissions() -> [{key, name, ok, detail, settings_url}]

A connector module that fails to import (missing framework, a bug) becomes an
UnavailableConnector, so one broken source never stops the others.
"""
from __future__ import annotations

import importlib
import traceback
from typing import Callable, Iterator

from .. import config, store

MODULES = {
    "mail": ("mail", "MailConnector"),
    "gmail": ("gmail", "GmailConnector"),
    "messages": ("messages", "MessagesConnector"),
    "notes": ("notes", "NotesConnector"),
    "calendar": ("calendar", "CalendarConnector"),
    "google_calendar": ("gcal", "GoogleCalendarConnector"),
    "files": ("files", "FilesConnector"),
    "screenshots": ("screenshots", "ScreenshotsConnector"),
    "demo": ("demo", "DemoConnector"),
}


class Connector:
    name: str = ""

    def __init__(self) -> None:
        self.new_cursor: str | None = None

    def check(self) -> tuple[bool, str]:
        """Can we read this source right now? (ok, reason if not)."""
        return True, "ok"

    def fetch(self, cursor: str | None, since: float) -> Iterator[store.Item]:
        """Yield items changed since `cursor` (or since `since` on the first run). Set
        self.new_cursor once exhausted; it is saved and passed back next time."""
        raise NotImplementedError


class UnavailableConnector(Connector):
    def __init__(self, name: str, reason: str) -> None:
        super().__init__()
        self.name, self.reason = name, reason

    def check(self) -> tuple[bool, str]:
        return False, self.reason

    def fetch(self, cursor, since):
        return iter(())


def registry() -> dict[str, Connector]:
    out: dict[str, Connector] = {}
    for name, (mod, cls) in MODULES.items():
        try:
            out[name] = getattr(importlib.import_module(f".{mod}", __name__), cls)()
        except Exception as e:  # noqa: BLE001
            out[name] = UnavailableConnector(name, f"connector failed to load: {type(e).__name__}: {e}")
    return out


def ingest(names: list[str] | None = None, progress: Callable[[str], None] | None = None,
           should_stop: Callable[[], bool] | None = None) -> dict:
    s = config.load_settings()
    reg = registry()
    if names is None:
        names = [n for n, on in s["sources"].items() if on]
    since = config.now() - s["lookback_days"] * 86400
    report: dict = {}
    for name in names:
        conn = reg.get(name)
        if conn is None:
            report[name] = {"new": 0, "updated": 0, "status": "error", "detail": f"unknown source {name!r}"}
            continue
        now = config.now()
        try:
            ok, detail = conn.check()
        except Exception as e:  # noqa: BLE001
            ok, detail = False, f"check failed: {e}"
        if not ok:
            store.set_source_state(name, last_run=now, status="unavailable", detail=detail)
            report[name] = {"new": 0, "updated": 0, "status": "unavailable", "detail": detail}
            if progress:
                progress(f"{name}: unavailable — {detail}")
            continue
        if progress:
            progress(f"{name}: reading…")
        new = updated = 0
        status, detail = "ok", ""
        state = store.source_state(name)
        conn.new_cursor = None
        try:
            for item in conn.fetch(state.get("cursor"), since):
                existed = store.one("SELECT 1 x FROM items WHERE source=? AND ext_id=?", (item.source, item.ext_id))
                _, changed = store.upsert_item(item)
                if changed:
                    if existed:
                        updated += 1
                    else:
                        new += 1
                if should_stop and should_stop():
                    status, detail = "ok", "stopped early; will resume next run"
                    break
            else:
                if conn.new_cursor is not None:
                    store.set_source_state(name, cursor=conn.new_cursor)
        except Exception as e:  # noqa: BLE001
            status, detail = "error", f"{type(e).__name__}: {e}"
            traceback.print_exc()
        total = store.counts_by_source().get(name, 0)
        fields = dict(last_run=now, status=status, detail=detail or f"{total} items", items=total)
        if status == "ok":
            fields["last_ok"] = now
        store.set_source_state(name, **fields)
        report[name] = {"new": new, "updated": updated, "status": status, "detail": detail or f"{total} items"}
        if progress:
            progress(f"{name}: {new} new, {updated} updated" + (f" ({detail})" if detail else ""))
        if new or updated or status != "ok":
            store.log_activity("ingest", f"{name}: {new} new, {updated} updated" + (f" — {detail}" if status != "ok" else ""),
                               report[name])
        if should_stop and should_stop():
            break
    return report


def permissions() -> list[dict]:
    from .permissions import checklist
    return checklist()
