"""Jarvis dashboard: a JSON API plus a static, build-free UI, served on 127.0.0.1 only.

Other parts of Jarvis (connectors, intel, overnight, agent) are imported lazily inside the
handlers, so the dashboard keeps working — and says plainly what is missing — while any of
them is unavailable.

Security model (it is a local app, but browsers are hostile neighbours):
  * bound to 127.0.0.1 by `jarvis serve`;
  * every request must carry a Host header of 127.0.0.1:<port> or localhost:<port>
    (defeats DNS rebinding);
  * state-changing requests must carry `X-Jarvis: 1`, which a cross-origin page can't
    send without a CORS preflight we never approve (defeats CSRF);
  * artifacts are only served from inside config.artifacts_dir().
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import config, db, store
from . import pause

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
CARD_STATUSES = {"new", "seen", "done", "dismissed"}
MODEL_PROVIDERS = {"ollama", "gemini", "openrouter", "anthropic", "omniroute"}
CLOUD_KEYS = {"gemini": "GEMINI_API_KEY", "openrouter": "OPENROUTER_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
FINAL_TASK_STATUSES = {"done", "failed", "cancelled", "rejected"}
DOUBLETAP_KEYS = {"command", "option", "right_option", "left_option", "right_command", "left_command",
                  "right_control", "right_shift", "fn"}
DRAFT_KINDS = {"email", "message", "chat", "other"}
HEARTBEAT_FRESH_S = 30  # Double Tap's listener touches home()/doubletap.heartbeat every ~10s


class Unavailable(Exception):
    """A part of Jarvis this endpoint needs isn't installed or can't run right now."""


def _unavailable(feature: str, exc: BaseException | None = None) -> Unavailable:
    detail = f"{feature} is not available yet"
    if exc is not None and not isinstance(exc, ImportError):
        detail = f"{feature} is not available right now: {exc}"
    return Unavailable(detail)


def _call(feature: str, fn: Callable[[], Any]) -> Any:
    """Run `fn`, turning a missing module or an unreachable model into Unavailable (503)."""
    from ..models import ModelUnavailable
    try:
        return fn()
    except ImportError as e:
        raise _unavailable(feature, e) from e
    except ModelUnavailable as e:
        raise _unavailable(feature, e) from e


# ---------------------------------------------------------------- helpers

def _artifact_url(path: str | None) -> str | None:
    """Map a path under artifacts_dir() to its /api/artifacts URL (None if it lives elsewhere)."""
    if not path or not isinstance(path, str):
        return None
    if re.match(r"^[a-z][a-z0-9+.-]*://", path, re.I):
        return None
    root = config.artifacts_dir().resolve()
    p = Path(os.path.expanduser(path))
    p = (p if p.is_absolute() else root / p).resolve()
    try:
        rel = p.relative_to(root)
    except ValueError:
        return None
    return "/api/artifacts/" + quote(rel.as_posix())


def _iso_day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _clip(text: str | None, n: int) -> str:
    text = text or ""
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _card(c: dict) -> dict:
    actions = c.get("actions") if isinstance(c.get("actions"), list) else []
    out_actions = []
    for a in actions:
        a = dict(a) if isinstance(a, dict) else {"label": str(a), "type": "dismiss"}
        if a.get("url"):
            a["href"] = _artifact_url(a["url"]) or a["url"]
        out_actions.append(a)
    c["actions"] = out_actions
    if not isinstance(c.get("sources"), list):
        c["sources"] = []
    return c


def _task(t: dict, with_steps: bool = False) -> dict:
    pending = t.get("pending")
    if isinstance(pending, dict):
        pending = dict(pending)
        pending["screenshot_url"] = _artifact_url(pending.get("screenshot"))
        params = t.get("params") if isinstance(t.get("params"), dict) else {}
        report = (pending.get("report_path") or pending.get("report") or params.get("report_html")
                  or params.get("report_path"))
        if report:
            pending["report_path"] = report
            pending["report_url"] = _artifact_url(report)
        t["pending"] = pending
    arts = t.get("artifacts") if isinstance(t.get("artifacts"), list) else []
    t["artifacts"] = [dict(a, url=_artifact_url(a.get("path"))) if isinstance(a, dict)
                      else {"label": Path(str(a)).name, "path": str(a), "url": _artifact_url(str(a))}
                      for a in arts]
    if isinstance(t.get("result"), str) and t["result"][:1] in "[{":
        try:
            t["result"] = json.loads(t["result"])
        except json.JSONDecodeError:
            pass
    if with_steps:
        for s in t.get("steps", []):
            s["screenshot_url"] = _artifact_url(s.get("screenshot"))
    return t


def _workflows() -> dict:
    from ..agent.workflows import WORKFLOWS
    return WORKFLOWS


# ---------------------------------------------------------------- overnight runs in the background

class RunManager:
    """Runs the overnight pipeline in a background thread; one at a time."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.stop_requested = False
        self.state: dict = {"running": False, "lines": [], "started": None, "finished": None,
                            "result": None, "error": None}
        self._lines: deque = deque(maxlen=400)

    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self) -> dict:
        with self.lock:
            if self.running():
                raise HTTPException(409, "An overnight run is already in progress")
            try:
                from ..overnight.pipeline import run_overnight
            except ImportError as e:
                raise _unavailable("The overnight pipeline", e) from e
            self.stop_requested = False
            self._lines.clear()
            self.state = {"running": True, "lines": [], "started": config.now(), "finished": None,
                          "result": None, "error": None}

            def progress(msg: Any) -> None:
                self._lines.append({"ts": config.now(), "msg": str(msg)})

            def target() -> None:
                try:
                    run = run_overnight(force=True, progress=progress, should_stop=lambda: self.stop_requested)
                    self.state["result"] = run
                except Exception as e:  # noqa: BLE001 — surfaced to the UI, never crashes the server
                    self.state["error"] = f"{type(e).__name__}: {e}"
                    progress(f"Run failed: {e}")
                finally:
                    self.state["finished"] = config.now()
                    self.state["running"] = False
                    db.reset_thread_connection()

            self.thread = threading.Thread(target=target, name="jarvis-overnight", daemon=True)
            self.thread.start()
            return self.snapshot()

    def stop(self) -> dict:
        if not self.running():
            raise HTTPException(409, "No overnight run is in progress")
        self.stop_requested = True
        self._lines.append({"ts": config.now(), "msg": "Stopping after the current step…"})
        return self.snapshot()

    def snapshot(self) -> dict:
        s = dict(self.state)
        s["running"] = self.running()
        s["lines"] = list(self._lines)
        s["stop_requested"] = self.stop_requested
        return s


class _Cache:
    def __init__(self, ttl: float) -> None:
        self.ttl, self.value, self.at = ttl, None, 0.0
        self.lock = threading.Lock()

    def get(self, fn: Callable[[], Any], refresh: bool = False) -> Any:
        with self.lock:
            if refresh or self.value is None or time.monotonic() - self.at > self.ttl:
                self.value, self.at = fn(), time.monotonic()
            return self.value


# ---------------------------------------------------------------- settings validation

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def validate_settings_patch(patch: Any, defaults: dict | None = None, path: str = "") -> None:
    """Raise ValueError unless every key exists in config.DEFAULTS with a compatible type."""
    defaults = config.DEFAULTS if defaults is None else defaults
    if not isinstance(patch, dict):
        raise ValueError(f"{path or 'settings'} must be an object")
    if not patch and not path:
        raise ValueError("Nothing to change")
    for k, v in patch.items():
        key = f"{path}.{k}" if path else k
        if k not in defaults:
            raise ValueError(f"Unknown setting: {key}")
        d = defaults[k]
        if isinstance(d, dict):
            validate_settings_patch(v, d, key)
            continue
        if isinstance(d, bool):
            ok = isinstance(v, bool)
        elif isinstance(d, (int, float)):
            ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
        elif isinstance(d, str):
            ok = isinstance(v, str) and v.strip() != ""
        elif isinstance(d, list):
            ok = isinstance(v, list) and all(isinstance(x, str) for x in v)
        else:
            ok = True
        if not ok:
            raise ValueError(f"{key} must be {_type_name(d)}")
        if key.startswith("overnight.window_") and not _TIME_RE.match(v):
            raise ValueError(f"{key} must be a 24-hour time like 00:30")
        if key == "google_calendar.ics_urls":
            from ..connectors.gcal import valid_url
            bad = [u for u in v if not valid_url(u)]
            if bad:
                raise ValueError("A Google Calendar address must be its secret iCal address "
                                 "(https://calendar.google.com/calendar/ical/…/basic.ics)")
        if key.startswith("models."):
            provider, _, name = v.partition(":")
            if not name or provider not in MODEL_PROVIDERS:
                raise ValueError(f"{key} must look like provider:model, with provider one of "
                                 + ", ".join(sorted(MODEL_PROVIDERS)))
        if key == "server.host" and v not in ("127.0.0.1", "localhost"):
            raise ValueError("server.host must stay on this Mac (127.0.0.1)")
        if key == "server.port" and not (1024 <= v <= 65535):
            raise ValueError("server.port must be between 1024 and 65535")
        if key == "doubletap.key" and v not in DOUBLETAP_KEYS:
            raise ValueError("doubletap.key must be one of " + ", ".join(sorted(DOUBLETAP_KEYS)))
        if key == "doubletap.model_role" and v not in ("fast", "smart", "agent"):
            raise ValueError("doubletap.model_role must be fast, smart or agent")
        if key == "doubletap.interval_ms" and not (150 <= v <= 1500):
            raise ValueError("doubletap.interval_ms must be between 150 and 1500")
        if key == "overnight.min_idle_minutes" and v > 240:
            raise ValueError("overnight.min_idle_minutes must be 240 or less")


def _type_name(d: Any) -> str:
    if isinstance(d, bool):
        return "true or false"
    if isinstance(d, (int, float)):
        return "a non-negative number"
    if isinstance(d, str):
        return "a non-empty string"
    if isinstance(d, list):
        return "a list of strings"
    return type(d).__name__


# ---------------------------------------------------------------- Double Tap helpers

def make_context(cls: Any, values: dict) -> Any:
    """Build a doubletap Context from the dashboard's "try it" box, whatever fields it declares."""
    import dataclasses
    import inspect
    base = {"app": "Jarvis", "bundle_id": "", "window_title": "Double Tap: try it", "selected_text": "",
            "field_text": "", "before_cursor": "", "recipient": "", "thread_text": "", "kind": "other"}
    base.update(values)
    if dataclasses.is_dataclass(cls):
        fields = dataclasses.fields(cls)
        names = {f.name for f in fields}
        for f in fields:  # unknown required fields get None rather than a TypeError
            if f.name not in base and f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                base[f.name] = None
    else:
        try:
            names = set(inspect.signature(cls).parameters)
        except (TypeError, ValueError):
            names = set(base)
    return cls(**{k: v for k, v in base.items() if k in names})


def heartbeat_path() -> Path:
    return config.home() / "doubletap.heartbeat"


def heartbeat_age() -> float | None:
    """Seconds since the Double Tap listener last checked in (None if it never has)."""
    try:
        return max(0.0, time.time() - heartbeat_path().stat().st_mtime)
    except OSError:
        return None


def _accessibility_trusted() -> tuple[bool | None, str]:
    try:
        from ApplicationServices import AXIsProcessTrusted  # type: ignore
    except Exception:  # noqa: BLE001
        return None, "Couldn't check (ApplicationServices unavailable)"
    try:
        ok = bool(AXIsProcessTrusted())
    except Exception as e:  # noqa: BLE001
        return None, f"Couldn't check: {e}"
    return ok, "Granted" if ok else "Not granted"


def _module_available(name: str) -> tuple[bool, str | None]:
    import importlib
    import sys
    if name in sys.modules:
        return (sys.modules[name] is not None), (None if sys.modules[name] is not None else f"{name} is missing")
    try:
        importlib.import_module(name)
        return True, None
    except ImportError as e:
        return False, f"Double Tap is not installed yet ({e})"
    except Exception as e:  # noqa: BLE001
        return False, f"Double Tap failed to load: {e}"


# ---------------------------------------------------------------- app

def create_app(port: int | None = None) -> FastAPI:
    port = int(port or config.load_settings()["server"]["port"])
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    app = FastAPI(title="Jarvis", docs_url=None, redoc_url=None, openapi_url=None)
    runs = RunManager()
    app.state.runs = runs
    models_cache = _Cache(30)
    perms_cache = _Cache(30)

    # ------------------------------------------------------------ guards

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = (request.headers.get("host") or "").lower()
        if host not in allowed_hosts:
            return JSONResponse({"error": "Requests must be addressed to this Mac (bad Host header)"}, 403)
        origin = request.headers.get("origin")
        if origin and origin.lower() not in allowed_origins:
            return JSONResponse({"error": "Cross-origin requests are not allowed"}, 403)
        if request.method in UNSAFE_METHODS and request.headers.get("x-jarvis") != "1":
            return JSONResponse({"error": "Missing X-Jarvis header"}, 403)
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Frame-Options"] = "DENY"
        if not request.url.path.startswith("/api/artifacts/"):
            resp.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                "form-action 'none'")
        else:
            # Artifacts (itineraries, reports) may be HTML: sandbox them.
            resp.headers["Content-Security-Policy"] = "sandbox; default-src 'self' 'unsafe-inline' data:"
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(Unavailable)
    async def _on_unavailable(request: Request, exc: Unavailable):
        return JSONResponse({"error": str(exc)}, 503)

    @app.exception_handler(Exception)
    async def _on_error(request: Request, exc: Exception):
        return JSONResponse({"error": f"Something went wrong: {type(exc).__name__}: {exc}"}, 500)

    @app.exception_handler(StarletteHTTPException)
    async def _on_http(request: Request, exc: StarletteHTTPException):
        return JSONResponse({"error": exc.detail}, exc.status_code)

    async def _body(request: Request) -> dict:
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "Expected a JSON body")
        if not isinstance(data, dict):
            raise HTTPException(400, "Expected a JSON object")
        return data

    # ------------------------------------------------------------ Take Over helpers

    def _takeover_state() -> dict:
        try:
            from ..agent.runner import takeover_state
            return takeover_state()
        except Exception:  # noqa: BLE001
            return {"active": False, "task_id": None, "step": None, "paused": False}

    def _start_takeover(params: dict) -> int:
        """Create + start a takeover task (one at a time; only inside the engine with its AppKit loop)."""
        from ..agent import runner, screen
        from ..agent.workflows import create_workflow_task
        busy = runner.active_takeover()
        if busy is not None:
            raise HTTPException(409, f"Jarvis is already in control of your Mac (task #{busy}). Stop it first.")
        ok, why = screen.host_ready()
        if not ok:
            raise Unavailable(why)
        try:
            tid = create_workflow_task("takeover", params, None)
        except (KeyError, ValueError) as e:
            raise HTTPException(400, f"Can't start a takeover: {e}") from e
        try:
            runner.start_task(tid)
        except runner.TakeoverBusy as e:
            store.update_task(tid, status="failed", result=str(e))
            raise HTTPException(409, str(e)) from e
        store.log_activity("task", f"Take Over started: {params.get('goal', '')[:120]}", {"task_id": tid})
        return tid

    def _background_state() -> dict:
        try:
            from ..agent.runner import background_state
            return background_state()
        except Exception:  # noqa: BLE001
            return {"active": 0, "working": 0, "waiting": 0, "queued": 0, "web": 0, "app": 0, "task_ids": []}

    def _fill_status() -> dict:
        try:
            from ..fill import watcher
            return watcher.status()
        except Exception:  # noqa: BLE001
            return {"enabled": False, "button": False, "form_detected": False, "app": None,
                    "fields": {"count": 0, "kinds": {}}}

    # ------------------------------------------------------------ status

    def _models_status() -> dict:
        from .. import models
        s = config.load_settings()
        out = {}
        for role in ("fast", "smart", "agent", "embed"):
            mid = s["models"][role]
            try:
                ok, detail = models.available(role)
            except Exception as e:  # noqa: BLE001
                ok, detail = False, str(e)
            out[role] = {"id": mid, "ok": ok, "detail": detail,
                         "cloud": mid.partition(":")[0] != "ollama" and ":" in mid}
        return out

    def _permissions() -> dict:
        try:
            from ..connectors import permissions
            return {"items": permissions(), "error": None}
        except ImportError:
            return {"items": None, "error": "The permissions checklist is not available yet"}
        except Exception as e:  # noqa: BLE001
            return {"items": None, "error": f"Couldn't check permissions: {e}"}

    def _launchd() -> dict:
        try:
            from ..overnight import launchd
            return {"ok": True, **launchd.status()}
        except ImportError:
            return {"ok": False, "error": "The launch agent is not available yet"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    def _sources(s: dict) -> list[dict]:
        state = {r["name"]: r for r in store.rows("SELECT name,last_run,last_ok,status,detail,items FROM sources")}
        counts = store.counts_by_source()
        names = list(s["sources"].keys()) + [n for n in {*state, *counts} if n not in s["sources"]]
        out = []
        for n in names:
            r = state.get(n, {})
            out.append({"name": n, "enabled": bool(s["sources"].get(n, False)), "status": r.get("status"),
                        "detail": r.get("detail"), "last_run": r.get("last_run"), "last_ok": r.get("last_ok"),
                        "items": counts.get(n, 0)})
        return out

    def _counts() -> dict:
        one = lambda sql: (store.one(sql) or {}).get("n", 0)  # noqa: E731
        return {
            "items": one("SELECT COUNT(*) n FROM items"),
            "indexed": one("SELECT COUNT(*) n FROM items WHERE indexed_at IS NOT NULL"),
            "chunks": one("SELECT COUNT(*) n FROM chunks"),
            "extractions": one("SELECT COUNT(*) n FROM extractions"),
            "people": one("SELECT COUNT(*) n FROM entities WHERE kind='person'"),
            "by_kind": {r["kind"]: r["n"] for r in store.rows("SELECT kind, COUNT(*) n FROM items GROUP BY kind")},
            "cards_open": one("SELECT COUNT(*) n FROM cards WHERE status IN ('new','seen')"),
            "cards_new": one("SELECT COUNT(*) n FROM cards WHERE status='new'"),
            "approvals": one("SELECT COUNT(*) n FROM tasks WHERE status='awaiting_approval'"),
            "tasks_active": one("SELECT COUNT(*) n FROM tasks WHERE status IN ('queued','running','approved')"),
        }

    @app.get("/api/status")
    def status(refresh: bool = False, full: bool = True):
        s = config.load_settings()
        prof = store.profile()
        out = {
            "now": config.now(),
            "home": str(config.home()),
            "counts": _counts(),
            "allow_cloud": s["allow_cloud"],
            "last_run": store.last_run(),
            "run_active": runs.running(),
            "overnight": s["overnight"],
            "paused": pause.is_paused(),
            "name": prof.get("name") or prof.get("full_name") or prof.get("first_name"),
            "takeover": _takeover_state(),
            "background": _background_state(),
            "fill": _fill_status(),
        }
        if full:
            out["sources"] = _sources(s)
            out["models"] = models_cache.get(_models_status, refresh)
            perms = perms_cache.get(_permissions, refresh)
            out["permissions"], out["permissions_error"] = perms["items"], perms["error"]
            out["launchd"] = _launchd()
        return out

    # ------------------------------------------------------------ briefing + cards

    @app.get("/api/briefing")
    def briefing():
        b = store.latest_briefing()
        run = store.last_run()
        prepared: dict = {"cards": [], "tasks": [], "artifacts": []}
        if run:
            since = run["started"]
            prepared["cards"] = [_card(c) for c in store.rows(
                "SELECT id,kind,title,status,priority,due_ts,created_at,updated_at FROM cards"
                " WHERE updated_at>=? ORDER BY priority, updated_at DESC", (since,))]
            prepared["tasks"] = [_task(t) for t in store.rows(
                "SELECT id,kind,title,status,artifacts,created_at FROM tasks WHERE created_at>=?"
                " ORDER BY created_at DESC", (since,))]
            root = config.artifacts_dir()
            seen = {a["path"] for t in prepared["tasks"] for a in t["artifacts"]}
            files = []
            for p in sorted(root.iterdir()) if root.exists() else []:
                if p.is_file() and not p.name.startswith(".") and p.stat().st_mtime >= since - 1 and str(p) not in seen:
                    files.append({"label": p.name, "path": str(p), "url": _artifact_url(str(p)),
                                  "modified": p.stat().st_mtime})
            prepared["artifacts"] = files
        return {"briefing": b, "last_run": run, "prepared": prepared, "now": config.now()}

    @app.get("/api/cards")
    def list_cards(status: str | None = None):
        wanted = None if not status else (list(CARD_STATUSES) if status == "all" else status.split(","))
        if wanted and not set(wanted) <= CARD_STATUSES:
            raise HTTPException(400, f"status must be one of {', '.join(sorted(CARD_STATUSES))} or all")
        return {"cards": [_card(c) for c in store.cards(wanted)], "now": config.now()}

    def _get_card(card_id: int) -> dict:
        c = store.one("SELECT * FROM cards WHERE id=?", (card_id,))
        if not c:
            raise HTTPException(404, f"No card #{card_id}")
        return _card(c)

    @app.get("/api/cards/{card_id}")
    def get_card(card_id: int):
        return _get_card(card_id)

    @app.post("/api/cards/{card_id}/status")
    async def card_status(card_id: int, request: Request):
        body = await _body(request)
        st = body.get("status")
        if st not in CARD_STATUSES:
            raise HTTPException(400, f"status must be one of {', '.join(sorted(CARD_STATUSES))}")
        _get_card(card_id)
        store.set_card_status(card_id, st)
        return _get_card(card_id)

    @app.post("/api/cards/{card_id}/actions/{index}")
    def card_action(card_id: int, index: int):
        card = _get_card(card_id)
        actions = card["actions"]
        if index < 0 or index >= len(actions):
            raise HTTPException(404, f"Card #{card_id} has no action {index}")
        a = actions[index]
        kind = a.get("type")
        if kind == "task":
            spec = a.get("task") or {}
            if not spec.get("kind"):
                raise HTTPException(400, "This action has no task attached")

            def make() -> int:
                from ..agent.workflows import create_workflow_task
                from ..agent.runner import start_task
                try:
                    tid = create_workflow_task(spec["kind"], spec.get("params") or {}, card_id)
                except (KeyError, ValueError) as e:
                    raise HTTPException(400, f"Can't create a {spec['kind']} task: {e}") from e
                start_task(tid)
                return tid

            tid = _call("The agent", make)
            store.set_card_status(card_id, "seen")
            store.log_activity("task", f"Started “{a.get('label', spec['kind'])}” from a Sidekick card",
                               {"card_id": card_id, "task_id": tid})
            return {"type": "task", "task_id": tid, "card": _get_card(card_id)}
        if kind == "dismiss":
            store.set_card_status(card_id, "dismissed")
            return {"type": "dismiss", "card": _get_card(card_id)}
        if kind == "open":
            if card["status"] == "new":
                store.set_card_status(card_id, "seen")
            return {"type": "open", "url": a.get("href") or a.get("url"), "body_md": card.get("body_md") or "",
                    "title": card["title"]}
        if kind == "ask":
            q = (a.get("question") or card["title"]).strip()

            def run_ask():
                from ..intel.ask import ask
                return ask(q)

            return {"type": "ask", "question": q, "result": _call("Ask", run_ask)}
        raise HTTPException(400, f"Unknown action type: {kind!r}")

    # ------------------------------------------------------------ search, ask, items

    @app.get("/api/search")
    def search(q: str = "", k: int = 12):
        q = q.strip()
        if not q:
            raise HTTPException(400, "Type something to search for")
        k = max(1, min(k, 50))

        def run():
            from ..intel.search import search as _search
            return _search(q, k)

        hits = _call("Search", run)
        out = []
        for h in hits:
            it = dict(h.get("item") or {})
            it["body"] = _clip(it.get("body"), 300)
            out.append({"item": it, "score": h.get("score"), "snippet": h.get("snippet"),
                        "chunk_id": h.get("chunk_id")})
        return {"query": q, "hits": out}

    @app.post("/api/ask")
    async def ask_endpoint(request: Request):
        body = await _body(request)
        q = str(body.get("question") or "").strip()
        if not q:
            raise HTTPException(400, "Ask a question first")
        if len(q) > 4000:
            raise HTTPException(400, "That question is too long (4,000 characters at most)")
        from starlette.concurrency import run_in_threadpool

        def run():
            from ..intel.ask import ask
            return ask(q)

        res = await run_in_threadpool(_call, "Ask", run)
        return {"question": q, **res}

    @app.get("/api/items/{item_id}")
    def item(item_id: int):
        it = store.get_item(item_id)
        if not it:
            raise HTTPException(404, f"No item #{item_id}")
        it["extractions"] = store.rows("SELECT id,kind,data,ts,confidence,method FROM extractions WHERE item_id=?"
                                       " ORDER BY ts", (item_id,))
        it["artifact_url"] = _artifact_url(it.get("url"))
        return it

    # ------------------------------------------------------------ tasks

    @app.get("/api/tasks")
    def list_tasks(status: str | None = None, limit: int = 100):
        st = [s for s in status.split(",") if s] if status else None
        ts = store.tasks(st, limit=max(1, min(limit, 500)))
        counts = {r["task_id"]: r["n"] for r in store.rows(
            "SELECT task_id, COUNT(*) n FROM task_steps GROUP BY task_id")}
        out = []
        for t in ts:
            t = _task(t)
            t["step_count"] = counts.get(t["id"], 0)
            out.append(t)
        return {"tasks": out, "now": config.now()}

    def _get_task(task_id: int) -> dict:
        t = store.get_task(task_id)
        if not t:
            raise HTTPException(404, f"No task #{task_id}")
        return _task(t, with_steps=True)

    @app.get("/api/tasks/{task_id}")
    def get_task(task_id: int):
        return _get_task(task_id)

    @app.post("/api/tasks")
    async def new_task(request: Request):
        body = await _body(request)
        kind = body.get("kind")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            raise HTTPException(400, "params must be an object")
        params = {str(k): v for k, v in params.items() if v not in (None, "")}

        def make() -> int:
            wf = _workflows()
            if kind not in wf:
                raise HTTPException(400, f"Unknown workflow: {kind!r}")
            if kind == "takeover":
                return _start_takeover(params)
            from ..agent.workflows import create_workflow_task
            try:
                tid = create_workflow_task(kind, params, None)
            except (KeyError, ValueError) as e:
                raise HTTPException(400, f"Can't create that task: {e}") from e
            if body.get("start", True):
                from ..agent.runner import start_task
                start_task(tid)
            return tid

        tid = _call("The agent", make)
        return JSONResponse(_get_task(tid), 201)

    @app.post("/api/tasks/{task_id}/approve")
    async def approve(task_id: int, request: Request):
        body = await _body(request)
        if not isinstance(body.get("approved"), bool):
            raise HTTPException(400, "approved must be true or false")
        t = _get_task(task_id)
        if t["status"] != "awaiting_approval":
            raise HTTPException(409, f"Task #{task_id} isn't waiting for approval (it is {t['status']})")
        note = body.get("note")
        note = str(note).strip() if note not in (None, "") else None
        return await _decide(task_id, body["approved"], note)

    @app.post("/api/tasks/{task_id}/resume")
    async def resume(task_id: int):
        """Take Over paused because you used the mouse/keyboard (pending.type "paused"): carry on."""
        t = _get_task(task_id)
        if t["status"] != "awaiting_approval" or (t.get("pending") or {}).get("type") != "paused":
            raise HTTPException(409, f"Task #{task_id} isn't paused (it is {t['status']})")
        return await _decide(task_id, True, None)

    async def _decide(task_id: int, approved: bool, note: str | None) -> dict:
        body = {"approved": approved}
        try:
            from ..agent.runner import approve as runner_approve
        except ImportError as e:
            raise _unavailable("The agent", e) from e
        # approve() may resume the task and run until the next pause; don't hold the request open.
        done = threading.Event()
        box: dict = {}

        def target():
            try:
                box["status"] = runner_approve(task_id, body["approved"], note)
            except Exception as e:  # noqa: BLE001
                box["error"] = e
            finally:
                db.reset_thread_connection()
                done.set()

        threading.Thread(target=target, name=f"jarvis-approve-{task_id}", daemon=True).start()
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(done.wait, 1.5)
        if "error" in box:
            e = box["error"]
            from ..agent.runner import TakeoverBusy
            from ..models import ModelUnavailable
            if isinstance(e, ModelUnavailable):
                raise _unavailable("The agent", e)
            if isinstance(e, TakeoverBusy):
                raise HTTPException(409, str(e))
            raise HTTPException(500, f"Approval failed: {e}")
        store.log_activity("task", f"{'Approved' if body['approved'] else 'Rejected'} a step of task #{task_id}",
                           {"task_id": task_id, "note": note})
        out = _get_task(task_id)
        out["approve_result"] = box.get("status")
        return out

    @app.post("/api/tasks/{task_id}/watch")
    async def watch(task_id: int, request: Request):
        """Bring a background web task's own browser window onto your screen (show) or park it again."""
        body = await _body(request)
        show = body.get("show", True)
        if not isinstance(show, bool):
            raise HTTPException(400, "show must be true or false")
        _get_task(task_id)

        def run():
            from ..agent.runner import watch as _watch
            try:
                return _watch(task_id, show, activate=bool(body.get("activate", True)))
            except ValueError as e:
                raise HTTPException(409, str(e)) from e
        return _call("The agent", run)

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel(task_id: int):
        t = _get_task(task_id)
        if t["status"] in FINAL_TASK_STATUSES:
            raise HTTPException(409, f"Task #{task_id} has already finished ({t['status']})")

        def run():
            from ..agent.runner import cancel as _cancel
            _cancel(task_id)

        _call("The agent", run)
        return _get_task(task_id)

    @app.post("/api/takeover")
    async def takeover(request: Request):
        body = await _body(request)
        goal = body.get("goal")
        if not isinstance(goal, str) or not goal.strip():
            raise HTTPException(400, "Tell Jarvis what to do on your Mac")
        if len(goal) > 1000:
            raise HTTPException(400, "That goal is too long (1,000 characters at most)")
        params: dict = {"goal": goal.strip()}
        app_name = body.get("app")
        if app_name not in (None, ""):
            if not isinstance(app_name, str) or len(app_name) > 60:
                raise HTTPException(400, "app must be an app name")
            params["app"] = app_name.strip()
        if "allow_keyboard" in body:
            if not isinstance(body["allow_keyboard"], bool):
                raise HTTPException(400, "allow_keyboard must be true or false")
            params["allow_keyboard"] = body["allow_keyboard"]
        tid = _call("Take Over", lambda: _start_takeover(params))
        return JSONResponse(_get_task(tid), 201)

    @app.post("/api/takeover/stop")
    def takeover_stop():
        def run():
            from ..agent.runner import stop_takeover
            return stop_takeover("Stopped by you.")
        tid = _call("Take Over", run)
        if tid is None:
            raise HTTPException(409, "Jarvis isn't in control of your Mac right now")
        return _get_task(tid)

    @app.post("/api/takeover/pause")
    def takeover_pause():
        def run():
            from ..agent.runner import pause_takeover
            return pause_takeover("You paused Jarvis")
        tid = _call("Take Over", run)
        if tid is None:
            raise HTTPException(409, "Jarvis isn't acting on your Mac right now (nothing to pause)")
        return {"task_id": tid, "takeover": _takeover_state()}

    @app.get("/api/takeover")
    def takeover_status():
        return _takeover_state()

    # ------------------------------------------------------------ Fill with Jarvis

    @app.post("/api/fill")
    async def fill(request: Request):
        body = await _body(request)
        app_name = body.get("app")
        if app_name not in (None, ""):
            if not isinstance(app_name, str) or len(app_name) > 60:
                raise HTTPException(400, "app must be an app name")
            app_name = app_name.strip()
        else:
            app_name = None

        def run():
            from ..fill import flow
            try:
                return flow.start_fill(app_name)
            except flow.FillError as e:
                if e.status == 503:
                    raise Unavailable(str(e)) from e
                raise HTTPException(e.status, str(e)) from e
        tid = _call("Fill with Jarvis", run)
        return JSONResponse(_get_task(tid), 201)

    def _card_mod():
        from ..fill import card
        return card

    def _keychain_call(fn):
        card = _card_mod()
        try:
            return fn(card)
        except card.KeychainError as e:
            raise Unavailable(f"Couldn't use the Keychain: {e}") from e

    @app.get("/api/fill/card")
    def get_card():
        return {"card": _keychain_call(lambda card: card.masked())}

    @app.put("/api/fill/card")
    async def put_card(request: Request):
        body = await _body(request)
        if any(k in body for k in ("cvc", "cvv", "csc", "security_code", "cvc2")):
            raise HTTPException(400, "Jarvis never stores the security code (CVC). Leave it out; you type it yourself.")
        unknown = set(body) - {"number", "name", "expiry", "zip"}
        if unknown:
            raise HTTPException(400, "Unknown card field: " + ", ".join(sorted(unknown)))
        for k in ("number", "name", "expiry", "zip"):
            if k in body and body[k] is not None and not isinstance(body[k], str):
                raise HTTPException(400, f"{k} must be text")
        if not body.get("number") or not body.get("name") or not body.get("expiry"):
            raise HTTPException(400, "Add the card number, the name on the card and the expiry (MM/YY)")

        def save(card):
            try:
                return card.save_card(body["number"], body["name"], body["expiry"], body.get("zip"))
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
        masked = _keychain_call(save)
        store.log_activity("settings", f"Saved a payment card for forms ({masked['brand']} •••• {masked['last4']})")
        return {"card": masked}

    @app.delete("/api/fill/card")
    def delete_card():
        gone = _keychain_call(lambda card: card.delete_card())
        if gone:
            store.log_activity("settings", "Removed the saved payment card")
        return {"card": None, "deleted": bool(gone)}

    # ------------------------------------------------------------ OmniRoute (faster replies through a gateway)

    OMNI_ROLES = ("smart", "agent")     # Double Tap, Ask, briefs, Take Over; overnight extraction + search stay local

    def _omni_status() -> dict:
        from .. import models
        s = config.load_settings()
        on = all(s["models"][r].startswith("omniroute:") for r in OMNI_ROLES) and s.get("allow_cloud")
        try:
            ok, detail = models.available("smart") if on else (None, None)
        except Exception as e:  # noqa: BLE001
            ok, detail = False, str(e)
        config.load_env()
        return {"enabled": bool(on), "model": s["models"]["smart"].partition(":")[2] if on else None,
                "running": ok, "detail": detail, "roles": list(OMNI_ROLES), "url": models.CLOUD["omniroute"][0],
                "has_key": bool(os.environ.get("OMNIROUTE_API_KEY")),
                "dashboard": models.CLOUD["omniroute"][0].removesuffix("/v1")}

    def _omni_default_model() -> str:
        """The 'jarvis' combo (fast free models with fallbacks) when it exists in OmniRoute, else 'auto'."""
        from .. import models
        try:
            import httpx
            config.load_env()
            base, key_name = models.CLOUD["omniroute"]
            k = os.environ.get(key_name)
            r = httpx.get(f"{base}/models", timeout=3, headers={"Authorization": f"Bearer {k}"} if k else {})
            if r.status_code == 200 and any(m.get("id") == "jarvis" for m in r.json().get("data", [])):
                return "jarvis"
        except Exception:  # noqa: BLE001
            pass
        return "auto"

    @app.get("/api/omniroute")
    def omniroute_status():
        return _omni_status()

    @app.post("/api/omniroute")
    async def omniroute_set(request: Request):
        body = await _body(request)
        if "api_key" in body:                       # just saving the key OmniRoute gave you for Jarvis
            key = body.get("api_key")
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._\-]{8,200}", key.strip()):
                raise HTTPException(400, "That doesn't look like an OmniRoute API key")
            config.save_env_var("OMNIROUTE_API_KEY", key.strip())
            store.log_activity("settings", "Saved the OmniRoute API key")
            return _omni_status()
        enable = body.get("enabled")
        model = str(body.get("model") or _omni_default_model()).strip()
        if not isinstance(enable, bool) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", model):
            raise HTTPException(400, "Send {enabled: true|false, model?: 'auto'}")
        if enable:
            patch = {"allow_cloud": True, "models": {r: f"omniroute:{model}" for r in OMNI_ROLES}}
            msg = f"Double Tap, Ask and Take Over now use OmniRoute ({model})"
        else:
            restored = {r: config.DEFAULTS["models"][r] for r in OMNI_ROLES}
            current = dict(config.load_settings()["models"], **restored)
            still_cloud = any(not str(v).startswith("ollama:") for v in current.values())
            # turning OmniRoute off also turns cloud use back off, unless another role still points at the cloud
            patch = {"models": restored, **({} if still_cloud else {"allow_cloud": False})}
            msg = "Back to on-device models for Double Tap, Ask and Take Over"
        config.save_settings(patch)
        models_cache.get(_models_status, True)
        store.log_activity("settings", msg)
        return _omni_status()

    # ------------------------------------------------------------ Gmail (IMAP + app password)

    @app.get("/api/gmail")
    def gmail_status():
        from ..connectors import gmail as G
        addr = G.address()
        st = store.source_state("gmail")
        return {"connected": bool(addr), "address": addr or None, "status": st.get("status"),
                "detail": st.get("detail"), "items": store.counts_by_source().get("gmail", 0),
                "app_password_url": "https://myaccount.google.com/apppasswords"}

    @app.put("/api/gmail")
    async def gmail_connect(request: Request):
        from starlette.concurrency import run_in_threadpool
        from ..connectors import gmail as G
        body = await _body(request)
        addr, pw = body.get("address"), body.get("app_password")
        if not isinstance(addr, str) or not isinstance(pw, str):
            raise HTTPException(400, "Send your Gmail address and the app password")
        try:
            await run_in_threadpool(G.save_credentials, addr, pw)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except G.GmailError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:  # noqa: BLE001 — never echo anything that might contain the password
            raise HTTPException(500, f"Couldn't save the Gmail connection ({type(e).__name__})") from None
        store.log_activity("settings", "Connected Gmail")
        return gmail_status()

    @app.post("/api/gmail/session")
    async def gmail_session(request: Request):
        """The Jarvis app hands over the app password it keeps in the Keychain (memory only here)."""
        from ..connectors import gmail as G
        body = await _body(request)
        addr, pw = body.get("address"), body.get("app_password")
        if not isinstance(addr, str) or not isinstance(pw, str) or addr.strip().lower() != G.address():
            raise HTTPException(400, "That isn't the connected Gmail account")
        try:
            G.set_session(addr, pw)
        except ValueError:
            raise HTTPException(400, "Bad Gmail address or app password") from None
        return {"ok": True}

    @app.delete("/api/gmail")
    def gmail_disconnect():
        from ..connectors import gmail as G
        G.forget_credentials()
        store.log_activity("settings", "Disconnected Gmail")
        return gmail_status()

    @app.get("/api/workflows")
    def workflows():
        wf = _call("Workflows", _workflows)
        return {"workflows": [{"kind": k, "title": v.get("title", k), "description": v.get("description", ""),
                               "params": list(v.get("params", []))} for k, v in wf.items()]}

    # ------------------------------------------------------------ profile

    def _profile_rows() -> list[dict]:
        return store.rows("SELECT key, value, source, updated FROM profile ORDER BY key")

    @app.get("/api/profile")
    def get_profile():
        return {"facts": _profile_rows()}

    @app.put("/api/profile")
    async def put_profile(request: Request):
        body = await _body(request)
        if not body:
            raise HTTPException(400, "Nothing to save")
        for k, v in body.items():
            k = str(k).strip()
            if not k or len(k) > 80:
                raise HTTPException(400, "Each fact needs a name of 1–80 characters")
            if not isinstance(v, (str, int, float)) or isinstance(v, bool):
                raise HTTPException(400, f"{k} must be text")
        for k, v in body.items():
            v = str(v).strip()
            if v:
                store.set_profile(str(k).strip(), v, source="user")
            else:
                store.delete_profile(str(k).strip())
        return {"facts": _profile_rows()}

    @app.delete("/api/profile/{key}")
    def delete_profile(key: str):
        if not store.one("SELECT key FROM profile WHERE key=?", (key,)):
            raise HTTPException(404, f"No profile fact named {key!r}")
        store.delete_profile(key)
        return {"facts": _profile_rows()}

    # ------------------------------------------------------------ settings

    def _settings_out() -> dict:
        config.load_env()
        return {"settings": config.load_settings(), "defaults": config.DEFAULTS,
                "cloud_keys": {p: bool(os.environ.get(k)) for p, k in CLOUD_KEYS.items()}}

    @app.get("/api/settings")
    def get_settings():
        return _settings_out()

    @app.patch("/api/settings")
    async def patch_settings(request: Request):
        body = await _body(request)
        try:
            validate_settings_patch(body)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        config.save_settings(body)
        models_cache.value = None
        store.log_activity("settings", "Changed settings: " + ", ".join(_flat_keys(body)))
        return _settings_out()

    # ------------------------------------------------------------ overnight

    @app.post("/api/overnight/run")
    def overnight_run():
        snap = runs.start()
        store.log_activity("overnight", "Started an overnight run from the dashboard")
        return JSONResponse(snap, 202)

    @app.post("/api/overnight/stop")
    def overnight_stop():
        return runs.stop()

    @app.post("/api/overnight/agent")
    async def overnight_agent(request: Request):
        body = await _body(request)
        if not isinstance(body.get("installed"), bool):
            raise HTTPException(400, "installed must be true or false")

        def run():
            from ..overnight import launchd
            return launchd.install() if body["installed"] else launchd.uninstall()

        res = _call("The launch agent", run)
        return {"result": res, "launchd": _launchd()}

    @app.get("/api/overnight/pause")
    def get_pause():
        return {"paused": pause.is_paused(), "info": pause.paused_info()}

    @app.post("/api/overnight/pause")
    async def set_pause(request: Request):
        body = await _body(request)
        if not isinstance(body.get("paused"), bool):
            raise HTTPException(400, "paused must be true or false")
        pause.set_paused(body["paused"], by="dashboard")
        store.log_activity("overnight", "Paused overnight runs" if body["paused"] else "Resumed overnight runs")
        return {"paused": pause.is_paused(), "info": pause.paused_info()}

    @app.get("/api/runs")
    def list_runs(limit: int = 20):
        return {"runs": store.rows("SELECT id,kind,started,finished,status,stats FROM runs ORDER BY started DESC"
                                   " LIMIT ?", (max(1, min(limit, 200)),))}

    @app.get("/api/runs/current")
    def current_run():
        snap = runs.snapshot()
        if not snap["running"]:
            ext = store.one("SELECT id,kind,started,status FROM runs WHERE status='running' AND finished IS NULL"
                            " AND started>? ORDER BY started DESC LIMIT 1", (config.now() - 6 * 3600,))
            snap["external"] = ext
        return snap

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: int):
        r = store.one("SELECT * FROM runs WHERE id=?", (run_id,))
        if not r:
            raise HTTPException(404, f"No run #{run_id}")
        return r

    @app.get("/api/activity")
    def activity(limit: int = 60):
        return {"activity": store.activity(max(1, min(limit, 500)))}

    # ------------------------------------------------------------ Double Tap

    @app.post("/api/draft")
    async def draft(request: Request):
        body = await _body(request)
        thread = body.get("thread")
        if not isinstance(thread, str) or not thread.strip():
            raise HTTPException(400, "Paste the message you want to reply to")
        if len(thread) > 20000:
            raise HTTPException(400, "That message is too long (20,000 characters at most)")
        opt = {}
        for k in ("recipient", "kind", "instructions", "field_text"):
            v = body.get(k)
            if v is not None and not isinstance(v, str):
                raise HTTPException(400, f"{k} must be text")
            opt[k] = (v or "").strip()
        kind = opt["kind"] or "message"
        if kind not in DRAFT_KINDS:
            raise HTTPException(400, "kind must be one of " + ", ".join(sorted(DRAFT_KINDS)))
        from starlette.concurrency import run_in_threadpool

        def run():
            from ..doubletap.context import Context
            from ..doubletap.draft import draft_reply
            ctx = make_context(Context, {"thread_text": thread.strip(), "recipient": opt["recipient"],
                                         "kind": kind, "field_text": opt["field_text"],
                                         "before_cursor": opt["field_text"], "already_typed": opt["field_text"]})
            try:
                return draft_reply(ctx, opt["instructions"] or None)
            finally:
                db.reset_thread_connection()

        res = await run_in_threadpool(_call, "Double Tap", run)
        if not isinstance(res, dict):
            res = {"text": str(res)}
        return res

    def _voice():
        import importlib
        return importlib.import_module("jarvis.doubletap.voice")

    def _voice_out(vp: Any) -> dict:
        vp = vp if isinstance(vp, dict) else {}
        return {"profile": vp, "notes": vp.get("notes") or ""}

    @app.get("/api/voice")
    async def get_voice():
        from starlette.concurrency import run_in_threadpool

        def run():
            try:
                return _voice().voice_profile()
            finally:
                db.reset_thread_connection()

        return _voice_out(await run_in_threadpool(_call, "Your voice profile", run))

    @app.post("/api/voice/rebuild")
    async def rebuild_voice():
        from starlette.concurrency import run_in_threadpool

        def run():
            try:
                return _voice().build_voice_profile()
            finally:
                db.reset_thread_connection()

        vp = await run_in_threadpool(_call, "Your voice profile", run)
        store.log_activity("doubletap", "Rebuilt the Double Tap voice profile")
        return _voice_out(vp)

    @app.put("/api/voice/notes")
    async def put_voice_notes(request: Request):
        body = await _body(request)
        notes = body.get("notes")
        if not isinstance(notes, str):
            raise HTTPException(400, "notes must be text")
        if len(notes) > 4000:
            raise HTTPException(400, "Notes are limited to 4,000 characters")
        notes = notes.strip()
        from starlette.concurrency import run_in_threadpool

        def run():
            voice = _voice()
            try:
                if callable(getattr(voice, "set_notes", None)):
                    voice.set_notes(notes)
                else:  # contract: notes live in home()/voice.json under "notes"
                    p = config.home() / "voice.json"
                    try:
                        data = json.loads(p.read_text()) if p.exists() else {}
                    except (OSError, json.JSONDecodeError):
                        data = {}
                    data = data if isinstance(data, dict) else {}
                    data["notes"] = notes
                    p.write_text(json.dumps(data, indent=2))
                return voice.voice_profile()
            finally:
                db.reset_thread_connection()

        vp = await run_in_threadpool(_call, "Your voice profile", run)
        return _voice_out(vp)

    @app.get("/api/doubletap/status")
    def doubletap_status():
        s = config.load_settings()
        dt = s.get("doubletap", {})
        acc_ok, acc_detail = None, ""
        perms = perms_cache.get(_permissions)
        for p in perms.get("items") or []:
            if isinstance(p, dict) and p.get("key") == "accessibility":
                acc_ok, acc_detail = bool(p.get("ok")), p.get("detail") or ""
                break
        else:
            acc_ok, acc_detail = _accessibility_trusted()
        age = heartbeat_age()
        available, reason = _module_available("jarvis.doubletap.draft")
        return {
            "enabled": bool(dt.get("enabled")),
            "key": dt.get("key"),
            "interval_ms": dt.get("interval_ms"),
            "confirm": dt.get("confirm"),
            "model_role": dt.get("model_role"),
            "accessibility": acc_ok,
            "accessibility_detail": acc_detail,
            "accessibility_url": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
            "listener_running": age is not None and age <= HEARTBEAT_FRESH_S,
            "heartbeat_age": age,
            "available": available,
            "unavailable_reason": reason,
            "start_commands": ["the Jarvis menu bar app", "jarvis backend", "jarvis doubletap"],
        }

    # ------------------------------------------------------------ artifacts

    @app.get("/api/artifacts/{path:path}")
    def artifact(path: str):
        root = config.artifacts_dir().resolve()
        if not path or "\x00" in path:
            raise HTTPException(404, "Not found")
        target = (root / path).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            raise HTTPException(404, "Not found")
        if not target.is_file():
            raise HTTPException(404, "Not found")
        return FileResponse(target)

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def api_404(rest: str):
        raise HTTPException(404, f"No such endpoint: /api/{rest}")

    # ------------------------------------------------------------ UI

    @app.get("/")
    def index():
        return {"name": "Jarvis", "detail": "Local API for the Jarvis menu bar app. Nothing here is meant for a browser."}

    return app


def _flat_keys(d: dict, prefix: str = "") -> list[str]:
    out = []
    for k, v in d.items():
        key = f"{prefix}.{k}" if prefix else k
        out.extend(_flat_keys(v, key) if isinstance(v, dict) and v else [key])
    return out

