"""Small helpers shared by the real-source connectors. Everything here only reads."""
from __future__ import annotations

import html
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

APPLE_EPOCH = 978307200  # 2001-01-01T00:00:00Z in Unix seconds

FDA_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"
AUTOMATION_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation"
CALENDARS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Calendars"

MAX_BODY_CHARS = 200_000


def host_app() -> str:
    """Best guess at the app macOS attributes our permissions to (Terminal, iTerm, Sentient...)."""
    if os.environ.get("SENTIENT_APP") == "1" or os.environ.get("__CFBundleIdentifier") == "local.sentient":
        return "Sentient"
    tp = os.environ.get("TERM_PROGRAM", "")
    names = {"Apple_Terminal": "Terminal", "iTerm.app": "iTerm", "vscode": "Visual Studio Code",
             "WarpTerminal": "Warp", "ghostty": "Ghostty"}
    if tp:
        return names.get(tp, tp)
    return "the app running Sentient (Terminal, or Python if launched by launchd)"


def fda_reason(what: str) -> str:
    return (f"Can't read {what} — grant Full Disk Access to {host_app()} in System Settings › "
            "Privacy & Security › Full Disk Access, then restart it")


# ---------------------------------------------------------------- sqlite

class SqliteDenied(Exception):
    """The file exists but macOS won't let us read it (usually missing Full Disk Access)."""


def _connect_ro(path: Path, immutable: bool = False) -> sqlite3.Connection:
    uri = f"file:{quote(str(path))}?mode=ro" + ("&immutable=1" if immutable else "")
    conn = sqlite3.connect(uri, uri=True, timeout=2, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    return conn


def open_sqlite_ro(path: Path) -> tuple[sqlite3.Connection, Path | None]:
    """Open a database read-only. If it is locked (or the WAL can't be shared), copy it
    (plus -wal/-shm) to a temp dir and open the copy. Returns (conn, tempdir_or_None);
    the caller should pass the tempdir to cleanup() when done.
    Raises FileNotFoundError, SqliteDenied, or sqlite3.Error."""
    path = Path(path)
    if not path.exists():
        # exists() is False both when missing and when TCC hides the parent dir
        try:
            os.listdir(path.parent)
        except PermissionError as e:
            raise SqliteDenied(str(e)) from e
        except FileNotFoundError:
            pass
        raise FileNotFoundError(str(path))
    try:
        with open(path, "rb") as f:
            f.read(16)
    except PermissionError as e:
        raise SqliteDenied(str(e)) from e
    try:
        return _connect_ro(path), None
    except sqlite3.OperationalError as e:
        msg = str(e).lower()
        if "authorization denied" in msg:
            raise SqliteDenied(str(e)) from e
    tmp = Path(tempfile.mkdtemp(prefix="sentient-ro-"))
    try:
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(path) + suffix)
            if src.exists():
                shutil.copy2(src, tmp / (path.name + suffix))
        return _connect_ro(tmp / path.name), tmp
    except PermissionError as e:
        cleanup(tmp)
        raise SqliteDenied(str(e)) from e
    except Exception:
        cleanup(tmp)
        raise


def cleanup(tmp: Path | None) -> None:
    if tmp:
        shutil.rmtree(tmp, ignore_errors=True)


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


# ---------------------------------------------------------------- time

def apple_to_unix(v: float | int | None) -> float | None:
    """Apple epoch (2001) value in seconds or nanoseconds → Unix seconds."""
    if v is None:
        return None
    v = float(v)
    if abs(v) > 1e11:  # nanoseconds (macOS 10.13+ Messages)
        v = v / 1e9
    return v + APPLE_EPOCH


def unix_to_apple(ts: float, nanos: bool) -> int | float:
    v = ts - APPLE_EPOCH
    return int(v * 1e9) if nanos else v


def local_day(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def local_day_bounds(day: str) -> tuple[float, float]:
    d = datetime.strptime(day, "%Y-%m-%d")
    return d.timestamp(), (d + timedelta(days=1)).timestamp()


# ---------------------------------------------------------------- text

class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol",
             "blockquote", "pre", "hr", "section", "article", "header", "footer", "dt", "dd"}
    SKIP = {"script", "style", "head", "title", "noscript", "template", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_startendtag(self, tag, attrs):
        if tag in ("br", "hr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(s: str | None) -> str:
    if not s:
        return ""
    p = _TextExtractor()
    try:
        p.feed(s)
        p.close()
        text = "".join(p.parts)
    except Exception:  # noqa: BLE001 — malformed markup: crude fallback
        text = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return tidy(text)


def tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ").replace("\u200b", "")
    lines = [re.sub(r"[ \t\f\v]+", " ", ln).strip() for ln in text.split("\n")]
    out: list[str] = []
    blank = 0
    for ln in lines:
        if ln:
            blank = 0
            out.append(ln)
        else:
            blank += 1
            if blank == 1 and out:
                out.append("")
    return "\n".join(out).strip()[:MAX_BODY_CHARS]


def rtf_to_text(s: str) -> str:
    """Crude RTF strip: good enough for search, not for display."""
    s = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes.fromhex(m.group(1)).decode("cp1252", "replace"), s)
    s = re.sub(r"\\u(-?\d+)\??", lambda m: chr(int(m.group(1)) % 65536), s)
    # drop destination groups like {\fonttbl ...} {\colortbl ...} {\*\expandedcolortbl ...}
    for _ in range(3):
        s = re.sub(r"\{\\(?:\*\\)?(?:fonttbl|colortbl|expandedcolortbl|stylesheet|info|pict|"
                   r"listtable|listoverridetable|generator)[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", "", s)
    s = re.sub(r"\\(par|line|row)\b ?", "\n", s)
    s = re.sub(r"\\tab\b ?", "\t", s)
    s = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", s)
    s = re.sub(r"\\([{}\\])", r"\1", s)
    s = s.replace("{", "").replace("}", "")
    return tidy(s)


def read_text_file(path: Path, limit: int = 5_000_000) -> str:
    with open(path, "rb") as f:
        raw = f.read(limit)
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    for enc in ("utf-8", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", "replace")


# ---------------------------------------------------------------- osascript

class ScriptError(Exception):
    def __init__(self, reason: str, code: str = "error"):
        super().__init__(reason)
        self.reason, self.code = reason, code


def run_jxa(script: str, timeout: float, app: str, argv: list[str] | tuple = ()) -> str:
    """Run a JXA script (its run(argv) gets `argv`), returning stdout. Raises
    ScriptError(reason, code) with code 'denied' | 'timeout' | 'missing' | 'error'."""
    if sys.platform != "darwin" or not shutil.which("osascript"):
        raise ScriptError("osascript is only available on macOS", "missing")
    try:
        p = subprocess.run(["osascript", "-l", "JavaScript", "-", *argv], input=script, capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ScriptError(f"{app} didn't answer within {int(timeout)}s — if a permission dialog is "
                          f"showing, click OK, or allow {host_app()} to control {app} in System Settings › "
                          "Privacy & Security › Automation", "timeout") from None
    if p.returncode != 0:
        err = (p.stderr or "").strip()
        if "-1743" in err or "not authorized" in err.lower() or "not allowed" in err.lower():
            raise ScriptError(f"Not allowed to control {app} — allow {host_app()} → {app} in System Settings › "
                              "Privacy & Security › Automation", "denied")
        if "-600" in err or "-10814" in err or "can't get application" in err.lower():
            raise ScriptError(f"{app} isn't available on this Mac", "missing")
        raise ScriptError(f"{app} script failed: {err[-300:] or 'exit ' + str(p.returncode)}", "error")
    return p.stdout
