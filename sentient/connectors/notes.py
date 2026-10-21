"""Apple Notes via JXA (`osascript -l JavaScript`). Needs Automation permission for Notes.

Incremental by modification date: the cursor is the newest modification time seen. Each
run reads at most PER_RUN notes (oldest-modified first) and resumes from there next time.
Locked (password-protected) notes come through with an empty body.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Callable, Iterator

from .. import store
from . import Connector
from ._util import ScriptError, html_to_text, run_jxa

NOTES_APP = Path("/System/Applications/Notes.app")
TIMEOUT = 120
CHECK_TIMEOUT = 30
PER_RUN = 400
RUNNER: Callable[[str, list[str], float], str] | None = None   # tests swap in a fake osascript

SKIP_FOLDERS = {"Recently Deleted", "Zuletzt gelöscht", "Supprimés récemment", "Eliminados recientemente"}

# Bulk-read ids + modification dates (one Apple event each), then fetch only the changed notes.
LIST_SCRIPT = r"""
function run(argv) {
  const since = Number(argv[0]) * 1000, limit = Number(argv[1]), strict = argv[2] === 'strict';
  const Notes = Application('Notes');
  const ids = Notes.notes.id(), mods = Notes.notes.modificationDate();
  const changed = [];
  for (let i = 0; i < ids.length; i++) {
    const m = mods[i] ? mods[i].getTime() : 0;
    if (strict ? m > since : m >= since) changed.push([m, ids[i]]);
  }
  changed.sort((a, b) => a[0] - b[0]);
  let n = Math.min(limit, changed.length);
  while (n > 0 && n < changed.length && changed[n][0] === changed[n - 1][0]) n++;  // keep ties together
  const out = [];
  for (const [m, id] of changed.slice(0, n)) {
    try {
      const n = Notes.notes.byId(id);
      let folder = '';
      try { folder = n.container().name(); } catch (e) {}
      let body = '';
      try { body = n.body(); } catch (e) {}   // locked notes throw
      let created = null;
      try { created = n.creationDate().getTime() / 1000; } catch (e) {}
      out.push({id: id, name: n.name(), body: body, folder: folder, modified: m / 1000, created: created});
    } catch (e) {}
  }
  return JSON.stringify({total: ids.length, changed: changed.length, notes: out});
}
"""

CHECK_SCRIPT = "Application('Notes').notes.length"


class NotesConnector(Connector):
    name = "notes"

    def __init__(self, runner: Callable[[str, list[str], float], str] | None = None,
                 per_run: int | None = None, timeout: float | None = None) -> None:
        """`runner(script, argv, timeout) -> stdout` is overridable for tests."""
        super().__init__()
        self.runner = runner or RUNNER or _osascript
        self.per_run = per_run or PER_RUN
        self.timeout = timeout or TIMEOUT

    def check(self) -> tuple[bool, str]:
        if self.runner is _osascript and RUNNER is None:
            if sys.platform != "darwin" or not shutil.which("osascript"):
                return False, "Notes is only available on macOS"
            if not NOTES_APP.exists() and not Path("/Applications/Notes.app").exists():
                return False, "Notes.app isn't installed"
        try:
            self.runner(CHECK_SCRIPT, [], CHECK_TIMEOUT)
        except ScriptError as e:
            return False, e.reason
        except Exception as e:  # noqa: BLE001
            return False, f"Couldn't talk to Notes: {e}"
        return True, "ok"

    def fetch(self, cursor: str | None, since: float) -> Iterator[store.Item]:
        try:
            start, strict = (float(cursor), "strict") if cursor else (since, "")
        except ValueError:
            start, strict = since, ""
        out = self.runner(LIST_SCRIPT, [repr(start), str(self.per_run), strict], self.timeout)
        data = json.loads(out.strip() or "{}")
        newest = start
        for n in data.get("notes", []):
            try:
                newest = max(newest, float(n.get("modified") or 0))
                if (n.get("folder") or "") in SKIP_FOLDERS:
                    continue
                body = html_to_text(n.get("body") or "")
                title = (n.get("name") or "").strip() or (body.split("\n", 1)[0][:80] if body else "Untitled note")
                # Notes repeats the title as the first line of the body
                if body.startswith(title):
                    body = body[len(title):].lstrip("\n")
                yield store.Item(source=self.name, ext_id=str(n["id"]), kind="note", title=title, body=body,
                                 ts=float(n.get("modified") or 0), url=None,
                                 meta={"folder": n.get("folder") or "", "created": n.get("created")})
            except Exception:  # noqa: BLE001 — skip one odd note
                continue
        # next run asks for notes modified strictly after this (ties are never split by the cap)
        self.new_cursor = repr(newest)


def _osascript(script: str, argv: list[str], timeout: float) -> str:
    return run_jxa(script, timeout, "Notes", argv)
