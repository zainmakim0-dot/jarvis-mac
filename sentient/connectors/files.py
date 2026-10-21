"""Documents in the folders listed in settings.files (Documents, Desktop, Downloads by default).

Text is extracted locally (pdf via pypdf, html/rtf stripped, plain text with an encoding
fallback). The cursor is a per-folder change-time watermark; ext_id is the absolute path.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterator

from .. import config, store
from . import Connector
from ._util import MAX_BODY_CHARS, fda_reason, html_to_text, read_text_file, rtf_to_text, tidy

PER_RUN = 2000
MAX_PDF_PAGES = 300
SKIP_DIRS = {"node_modules", "Library", "__pycache__", "venv", "site-packages", "bower_components",
             "Pods", "DerivedData", "build", "dist", "target", ".git", "Photos Library.photoslibrary"}
SKIP_SUFFIXES = (".app", ".photoslibrary", ".bundle", ".framework", ".pkg", ".xcodeproj", ".xcworkspace",
                 ".lproj", ".musiclibrary", ".tvlibrary", ".imovielibrary", ".fcpbundle", ".logicx")


def extract_text(path: Path, ext: str) -> str:
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:  # noqa: BLE001
                return ""
        out: list[str] = []
        size = 0
        for i, page in enumerate(reader.pages):
            if i >= MAX_PDF_PAGES or size > MAX_BODY_CHARS:
                break
            try:
                t = page.extract_text() or ""
            except Exception:  # noqa: BLE001 — one broken page
                continue
            out.append(t)
            size += len(t)
        return tidy("\n\n".join(out))
    text = read_text_file(path)
    if ext in (".html", ".htm"):
        return html_to_text(text)
    if ext == ".rtf":
        return rtf_to_text(text)
    return text[:MAX_BODY_CHARS]


class FilesConnector(Connector):
    name = "files"

    def __init__(self, folders: list[str] | None = None, extensions: list[str] | None = None,
                 max_bytes: int | None = None, per_run: int | None = None) -> None:
        super().__init__()
        self._folders, self._exts, self._max = folders, extensions, max_bytes
        self.per_run = per_run or PER_RUN

    def _settings(self) -> tuple[list[Path], set[str], int]:
        s = config.load_settings().get("files", {})
        folders = self._folders if self._folders is not None else s.get("folders", [])
        exts = self._exts if self._exts is not None else s.get("extensions", [])
        mx = self._max if self._max is not None else int(s.get("max_bytes", 5_000_000))
        return ([Path(os.path.expanduser(f)).resolve() for f in folders],
                {e.lower() if e.startswith(".") else "." + e.lower() for e in exts}, mx)

    def check(self) -> tuple[bool, str]:
        folders, exts, _ = self._settings()
        if not folders:
            return False, "No folders configured (Settings › Folders)"
        if not exts:
            return False, "No file types configured (settings.files.extensions)"
        readable, denied, missing = [], [], []
        for f in folders:
            try:
                os.listdir(f)
                readable.append(f)
            except PermissionError:
                denied.append(f)
            except (FileNotFoundError, NotADirectoryError):
                missing.append(f)
        if readable:
            return True, "ok" if not denied else f"ok (can't read {', '.join(map(str, denied))})"
        if denied:
            return False, fda_reason(", ".join(str(d) for d in denied))
        return False, f"None of the configured folders exist: {', '.join(map(str, missing))}"

    def _walk(self, root: Path, exts: set[str], max_bytes: int, st8: dict) -> Iterator[tuple[float, str, int]]:
        """Files changed since the folder's watermark. A file counts if its content is within the
        lookback (mtime >= floor) or it arrived after we started watching (ctime >= start: moved
        or copied in with an old mtime)."""
        mark, floor, start = st8["mark"], st8["floor"], st8["start"]

        def onerror(e):  # unreadable subfolder: skip it
            pass
        for dirpath, dirnames, filenames in os.walk(root, onerror=onerror, followlinks=False):
            dirnames[:] = [d for d in dirnames
                           if not d.startswith(".") and d not in SKIP_DIRS and not d.endswith(SKIP_SUFFIXES)]
            for fn in filenames:
                if fn.startswith((".", "~$")):
                    continue
                ext = os.path.splitext(fn)[1].lower()
                if ext not in exts:
                    continue
                p = os.path.join(dirpath, fn)
                try:
                    st = os.stat(p, follow_symlinks=False)
                except OSError:
                    continue
                if not os.path.isfile(p) or st.st_size > max_bytes or st.st_size == 0:
                    continue
                changed = max(st.st_mtime, st.st_ctime)
                if changed > mark and (st.st_mtime >= floor or st.st_ctime >= start):
                    yield changed, p, st.st_size

    def fetch(self, cursor: str | None, since: float) -> Iterator[store.Item]:
        folders, exts, max_bytes = self._settings()
        try:
            saved = json.loads(cursor) if cursor else {}
            if not isinstance(saved, dict):
                saved = {}
        except (json.JSONDecodeError, TypeError):
            saved = {}
        now = config.now()
        states: dict[str, dict] = {}
        for root in folders:
            v = saved.get(str(root))
            if isinstance(v, dict):
                states[str(root)] = {"mark": float(v.get("mark", -1)), "floor": float(v.get("floor", since)),
                                     "start": float(v.get("start", now))}
            else:  # first time we see this folder
                states[str(root)] = {"mark": -1.0, "floor": since, "start": now}
        candidates: list[tuple[float, str, int, str]] = []
        seen_paths: set[str] = set()
        for root in folders:
            key = str(root)
            for changed, p, size in self._walk(root, exts, max_bytes, states[key]):
                if p in seen_paths:  # nested configured folders
                    continue
                seen_paths.add(p)
                candidates.append((changed, p, size, key))
        candidates.sort()
        n = min(self.per_run, len(candidates))
        while 0 < n < len(candidates) and candidates[n][0] == candidates[n - 1][0]:
            n += 1  # never split files sharing a timestamp across runs
        out = dict(saved)
        out.update(states)
        for changed, p, size, key in candidates[:n]:
            out[key]["mark"] = max(out[key]["mark"], min(changed, now))  # a future mtime can't block the rest
            item = self._item(Path(p), size)
            if item is not None:
                yield item
        self.new_cursor = json.dumps(out)

    def _item(self, path: Path, size: int) -> store.Item | None:
        ext = path.suffix.lower()
        try:
            st = path.stat()
            body = extract_text(path, ext)
        except Exception:  # noqa: BLE001 — unreadable/corrupt file: index the name only
            try:
                st = path.stat()
            except OSError:
                return None
            body = ""
        return store.Item(source=self.name, ext_id=str(path), kind="file", title=path.name, body=body,
                          ts=float(st.st_mtime), url=str(path),
                          meta={"ext": ext, "size": size, "folder": str(path.parent)})
