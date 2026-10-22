"""The overnight pipeline.

    run_overnight(force=False, progress=None, should_stop=None) -> dict   # the runs row

Stages: ingest → index → extract → entities/profile → voice → sidekick → prep → briefing.
Each stage is time-boxed (a soft deadline checked between batches, together with
should_stop) and wrapped in try/except: a failing stage makes the run "partial", never
"failed", and the next stages still run. Everything is incremental, so a stopped or
timed-out run resumes where it left off next time. Stats per stage: counts, seconds, errors.

Without force, the run only happens when scheduler.should_run() says so; otherwise a
{"status": "skipped", "reason": ...} dict is returned and no run is recorded.
"""
from __future__ import annotations

import fcntl
import importlib
import os
import time
import traceback
from typing import Callable

from .. import config, db, store

# soft per-stage time limits (minutes); settings.overnight.stage_minutes overrides any of them
STAGE_MINUTES = {"ingest": 60, "index": 90, "extract": 120, "entities": 20, "voice": 15, "sidekick": 30,
                 "prep": 30, "briefing": 10}
INDEX_BATCH = 200
EXTRACT_BATCH = 50


class NotAvailable(Exception):
    """A stage's module isn't installed yet (another part of Jarvis)."""


def _optional(module: str):
    try:
        return importlib.import_module(module)
    except ModuleNotFoundError as e:
        if e.name and (module == e.name or module.startswith(e.name + ".")):
            raise NotAvailable(f"{module} is not available") from e
        raise


class Ctx:
    def __init__(self, progress, should_stop, deadline: float) -> None:
        self.progress = progress
        self._should_stop = should_stop
        self.deadline = deadline
        self.timed_out = False
        self.stopped = False

    def say(self, msg: str) -> None:
        if self.progress:
            try:
                self.progress(msg)
            except Exception:  # noqa: BLE001 — a broken progress callback mustn't break the run
                pass

    def stop(self) -> bool:
        if self._should_stop:
            try:
                if self._should_stop():
                    self.stopped = True
                    return True
            except Exception:  # noqa: BLE001
                pass
        if time.monotonic() > self.deadline:
            self.timed_out = True
            return True
        return False


# ---------------------------------------------------------------- stages

def stage_ingest(ctx: Ctx) -> dict:
    from ..connectors import ingest
    report = ingest(progress=ctx.say, should_stop=ctx.stop)
    errors = [f"{k}: {v.get('detail')}" for k, v in report.items() if v.get("status") == "error"]
    return {"new": sum(v.get("new", 0) for v in report.values()),
            "updated": sum(v.get("updated", 0) for v in report.values()),
            "sources": {k: v.get("status") for k, v in report.items()}, "errors": errors}


def stage_index(ctx: Ctx) -> dict:
    from ..intel import index
    n = 0
    while not ctx.stop():
        k = index.index_pending(progress=None, limit=INDEX_BATCH, should_stop=ctx.stop)
        n += k
        if k:
            ctx.say(f"indexed {n} items")
        if k < INDEX_BATCH:
            break
    chunks = store.one("SELECT COUNT(*) n FROM chunks")["n"]
    return {"items": n, "chunks": chunks, "pending": index.pending_count()}


def _pending_extract() -> int:
    return store.one("SELECT COUNT(*) n FROM items WHERE extracted_at IS NULL")["n"]


def stage_extract(ctx: Ctx) -> dict:
    extract = _optional("jarvis.intel.extract")
    n = 0
    before = _pending_extract()
    while not ctx.stop():
        k = extract.extract_pending(progress=ctx.say, limit=EXTRACT_BATCH) or 0
        n += k
        after = _pending_extract()
        if k:
            ctx.say(f"extracted {n} items ({after} to go)")
        if k == 0 or after == 0 or after >= before:
            break
        before = after
    out = {"items": n, "extractions": store.one("SELECT COUNT(*) n FROM extractions")["n"],
           "pending": _pending_extract()}
    if hasattr(extract, "messages_pass") and not ctx.stop():   # promises in your recent texts (bounded LLM pass)
        out["messages_llm"] = extract.messages_pass(progress=ctx.say, should_stop=ctx.stop)
    return out


def stage_entities(ctx: Ctx) -> dict:
    ent = _optional("jarvis.intel.entities")
    n = ent.update_entities()
    ent.infer_profile()
    return {"entities": n or 0, "people": store.one("SELECT COUNT(*) n FROM entities WHERE kind='person'")["n"],
            "profile_keys": len(store.profile())}


def stage_voice(ctx: Ctx) -> dict:
    voice = _optional("jarvis.doubletap.voice")
    try:
        prof = voice.build_voice_profile(progress=ctx.say) or {}
    except TypeError:  # an older signature without progress
        prof = voice.build_voice_profile() or {}
    out: dict = {"built": True}
    if isinstance(prof, dict):
        if isinstance(prof.get("counts"), dict):
            out["samples"] = prof["counts"]
        if prof.get("guide_source"):
            out["guide"] = prof["guide_source"]
    return out


def stage_sidekick(ctx: Ctx) -> dict:
    from ..intel import sidekick
    errors: list[str] = []
    ids = sidekick.run_detectors(progress=ctx.say, llm=False, errors=errors)
    kinds: dict[str, int] = {}
    for c in store.cards():
        kinds[c["kind"]] = kinds.get(c["kind"], 0) + 1
    return {"cards": len(set(ids)), "open": kinds, "errors": errors}


def stage_prep(ctx: Ctx) -> dict:
    from ..intel import prep
    n = prep.upgrade_briefs(progress=ctx.say, should_stop=ctx.stop)
    out = {"briefs": n}
    if "reply_drafts" in getattr(prep, "LAST_STATS", {}):
        out["reply_drafts"] = prep.LAST_STATS["reply_drafts"]
    return out


def stage_briefing(ctx: Ctx) -> dict:
    from ..intel import briefing
    md = briefing.build_briefing(progress=ctx.say)
    return {"chars": len(md)}


STAGES: list[tuple[str, Callable[[Ctx], dict]]] = [
    ("ingest", stage_ingest),
    ("index", stage_index),
    ("extract", stage_extract),
    ("entities", stage_entities),
    ("voice", stage_voice),
    ("sidekick", stage_sidekick),
    ("prep", stage_prep),
    ("briefing", stage_briefing),
]


# ---------------------------------------------------------------- driver

class _Lock:
    """One overnight run at a time across processes (daemon, dashboard, CLI)."""

    def __init__(self) -> None:
        self.f = None

    def acquire(self) -> bool:
        self.f = open(config.home() / "overnight.lock", "a+")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.f.close()
            self.f = None
            return False
        self.f.seek(0)
        self.f.truncate()
        self.f.write(str(os.getpid()))
        self.f.flush()
        return True

    def release(self) -> None:
        if self.f:
            try:
                fcntl.flock(self.f, fcntl.LOCK_UN)
            finally:
                self.f.close()
                self.f = None


def _skipped(reason: str) -> dict:
    return {"id": None, "kind": "overnight", "started": config.now(), "finished": config.now(),
            "status": "skipped", "reason": reason, "stats": {}, "log": reason}


def run_overnight(force: bool = False, progress: Callable[[str], None] | None = None,
                  should_stop: Callable[[], bool] | None = None) -> dict:
    if not force:
        from .scheduler import should_run
        ok, reason = should_run()
        if not ok:
            return _skipped(reason)
    lock = _Lock()
    if not lock.acquire():
        return _skipped("another overnight run is already in progress")
    try:
        return _run(progress, should_stop)
    finally:
        lock.release()


def _limits() -> dict[str, float]:
    o = config.load_settings().get("overnight", {})
    over = o.get("stage_minutes") if isinstance(o.get("stage_minutes"), dict) else {}
    return {k: float(over.get(k, v)) for k, v in STAGE_MINUTES.items()}


def _run(progress, should_stop) -> dict:
    run_id = store.start_run("overnight")
    store.log_activity("overnight", f"Overnight run #{run_id} started", {"run_id": run_id})
    limits = _limits()
    stages: dict[str, dict] = {}
    log: list[str] = []
    status = "ok"
    t_run = time.monotonic()

    def say(msg: str) -> None:
        log.append(msg)
        if progress:
            try:
                progress(msg)
            except Exception:  # noqa: BLE001
                pass

    stopped = False
    for name, fn in STAGES:
        if stopped or (should_stop and _safe(should_stop)):
            stopped = True
            stages[name] = {"status": "skipped", "reason": "stopped"}
            continue
        say(f"— {name}")
        t0 = time.monotonic()
        ctx = Ctx(lambda m, n=name: say(f"{n}: {m}"), should_stop, t0 + limits[name] * 60)
        try:
            st = fn(ctx) or {}
            st_status = "ok"
            if st.get("errors"):
                st_status = "partial"
        except NotAvailable as e:
            st, st_status = {"detail": str(e)}, "not available"
            say(f"{name}: not available ({e})")
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            st = {"errors": [f"{type(e).__name__}: {e}"]}
            st_status = "error"
            say(f"{name}: failed — {type(e).__name__}: {e}")
        st["seconds"] = round(time.monotonic() - t0, 2)
        if ctx.stopped:
            st_status, stopped = "stopped", True
        elif ctx.timed_out:
            st_status = "timed out"
            st.setdefault("note", f"hit the {limits[name]:g} min limit; continues next run")
        st["status"] = st_status
        stages[name] = st
        if st_status in ("error", "partial", "timed out"):
            status = "partial"
        say(f"{name}: {st_status} in {st['seconds']}s")
        db.get().commit()
    if stopped:
        status = "stopped"
    stats = {"stages": stages, "seconds": round(time.monotonic() - t_run, 2),
             "items": store.one("SELECT COUNT(*) n FROM items")["n"],
             "cards_open": store.one("SELECT COUNT(*) n FROM cards WHERE status IN ('new','seen')")["n"]}
    store.finish_run(run_id, status, stats, "\n".join(log[-400:]))
    msg = {"ok": "finished", "partial": "finished with some problems", "stopped": "stopped early"}[status]
    store.log_activity("overnight", f"Overnight run #{run_id} {msg} ({stats['seconds']:.0f}s)",
                       {"run_id": run_id, "status": status,
                        "stages": {k: v.get("status") for k, v in stages.items()}})
    return store.one("SELECT * FROM runs WHERE id=?", (run_id,))


def _safe(fn) -> bool:
    try:
        return bool(fn())
    except Exception:  # noqa: BLE001
        return False
