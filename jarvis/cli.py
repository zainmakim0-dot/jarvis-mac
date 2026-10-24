"""jarvis — command line.

    jarvis status                 what Jarvis knows, models, permissions, last overnight run
    jarvis permissions            macOS permissions checklist
    jarvis demo                   load the synthetic demo persona and build its knowledge base
    jarvis ingest [-s SOURCE]     pull new data from your sources now
    jarvis overnight [--force]    run the full overnight pipeline (ignores power/idle with --force)
    jarvis daemon                 wait for charging + idle at night, then run overnight
    jarvis install-agent          start the daemon at login (LaunchAgent)
    jarvis uninstall-agent
    jarvis ask "question"         answer from your knowledge base
    jarvis search "query"
    jarvis cards                  Sidekick's current cards
    jarvis briefing               today's briefing
    jarvis task "goal" [--app NAME] [--url URL] [--no-wait]   give the running Jarvis a task: it works in the
                                    background (its own browser, or the Mac app) while you keep working
    jarvis task new KIND --param k=v ...   create a computer-use task (fill_form, book_travel, ...)
    jarvis task run ID            run it (pauses for approval on consequential steps)
    jarvis task approve ID | reject ID
    jarvis workflows              list task kinds
    jarvis takeover "goal" [--app NAME] [--no-keyboard]   Jarvis drives your real mouse + keyboard
                                    (asks the running Jarvis engine; press esc to stop) | takeover --stop
    jarvis backend [--supervised] everything but the UI: local API, overnight scheduler, Double Tap
                                    (the menu bar app, app/ → Jarvis.app, starts this for you)
    jarvis serve                  the local API only (for development)
    jarvis doubletap              Double Tap only: tap right ⌥ twice to draft a reply in your voice
    jarvis draft "their message" [--to NAME] [--kind email|message] [-i "shorter"]
    jarvis voice [--rebuild]      your writing-voice profile (what Double Tap imitates)
    jarvis profile [key=value ...]
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from . import config, store


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str) if not isinstance(obj, str) else obj)


def cmd_status(a) -> None:
    from . import models
    from .connectors import permissions
    s = config.load_settings()
    print(f"Home: {config.home()}")
    print("\nKnowledge base")
    for src, n in sorted(store.counts_by_source().items()):
        print(f"  {src:<12} {n:>7} items")
    print("\nModels")
    for role in ("fast", "smart", "agent", "embed"):
        ok, detail = models.available(role)
        print(f"  {role:<6} {'✓' if ok else '✗'} {s['models'][role]:<28} {detail}")
    print(f"  cloud allowed: {s['allow_cloud']}")
    print("\nPermissions")
    for p in permissions():
        print(f"  {'✓' if p['ok'] else '✗'} {p['name']:<20} {p['detail']}")
    r = store.last_run()
    print("\nLast overnight run:", "never" if not r else f"{time.ctime(r['started'])} — {r['status']} {r['stats']}")
    print(f"Open cards: {len(store.cards())}   Tasks awaiting approval: {len(store.tasks(['awaiting_approval']))}")


def cmd_permissions(a) -> None:
    from .connectors import permissions
    for p in permissions():
        print(f"{'✓' if p['ok'] else '✗'} {p['name']:<20} {p['detail']}")
        if not p["ok"] and p.get("settings_url"):
            print(f"    open: {p['settings_url']}")


def _progress(msg: str) -> None:
    print(f"  · {msg}", flush=True)


def cmd_demo(a) -> None:
    from .overnight.pipeline import run_overnight
    s = config.load_settings()
    config.save_settings({"sources": {k: (k == "demo") for k in s["sources"]}})
    print("Demo persona enabled (real sources switched off). Building knowledge base…")
    run = run_overnight(force=True, progress=_progress)
    _print({"status": run["status"], "stats": run["stats"]})
    print("Open Jarvis from the menu bar (build it once with app/build.sh).")


def cmd_ingest(a) -> None:
    from .connectors import ingest
    _print(ingest(names=a.source or None, progress=_progress))


def cmd_overnight(a) -> None:
    from .overnight.pipeline import run_overnight
    run = run_overnight(force=a.force, progress=_progress)
    _print({"status": run["status"], "stats": run["stats"]})


def cmd_daemon(a) -> None:
    from .overnight.scheduler import daemon_loop
    daemon_loop()


def cmd_install_agent(a) -> None:
    from .overnight import launchd
    _print(launchd.install())


def cmd_uninstall_agent(a) -> None:
    from .overnight import launchd
    _print(launchd.uninstall())


def cmd_ask(a) -> None:
    from .intel.ask import ask
    res = ask(" ".join(a.question))
    print(res["answer"])
    for c in res.get("citations", []):
        print(f"  [{c['n']}] {c['title']} — {c['source']} {time.strftime('%Y-%m-%d', time.localtime(c['ts']))}")


def cmd_search(a) -> None:
    from .intel.search import search
    for h in search(" ".join(a.query), k=a.k):
        it = h["item"]
        print(f"{h['score']:.3f}  [{it['source']}/{it['kind']}] {it['title'][:70]}")
        print(f"        {h['snippet'][:140]}")


def cmd_cards(a) -> None:
    for c in store.cards():
        due = time.strftime(" (due %b %d)", time.localtime(c["due_ts"])) if c["due_ts"] else ""
        print(f"#{c['id']} [{c['kind']}] {c['title']}{due}\n    {c['summary']}")


def cmd_briefing(a) -> None:
    b = store.latest_briefing()
    print(b["body_md"] if b else "No briefing yet — run `jarvis overnight --force`.")


def cmd_workflows(a) -> None:
    from .agent.workflows import WORKFLOWS
    for kind, w in WORKFLOWS.items():
        print(f"{kind:<22} {w['title']}\n    params: {', '.join(w['params'])}")


def _api(method: str, path: str, body: dict | None = None, timeout: float = 15):
    """Call the running engine's local API (the same guards the menu bar app passes)."""
    import urllib.error
    import urllib.request
    port = int(config.load_settings()["server"]["port"])
    data = json.dumps(body or {}).encode() if method != "GET" else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json", "X-Jarvis": "1"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {"error": str(e)}
    except (urllib.error.URLError, OSError) as e:
        raise SystemExit(f"Jarvis isn't running (nothing answers on 127.0.0.1:{port}: {e}).\n"
                         "Tasks and Take Over run inside the Jarvis engine (Take Over shows its on-screen overlay and "
                         "listens for Esc). Open Jarvis.app (or run `jarvis backend` in another terminal) and try again.")


def cmd_takeover(a) -> None:
    if a.stop:
        code, out = _api("POST", "/api/takeover/stop")
        print(out.get("result") or out.get("error") or out)
        return
    goal = " ".join(a.goal or []).strip()
    if not goal:
        raise SystemExit('Tell Jarvis what to do, e.g. jarvis takeover "In Calculator, compute 12 × 7"')
    body: dict = {"goal": goal}
    if a.app:
        body["app"] = a.app
    if a.no_keyboard:
        body["allow_keyboard"] = False
    code, t = _api("POST", "/api/takeover", body)
    if code != 201:
        raise SystemExit(t.get("error") or f"Jarvis refused ({code})")
    tid = t["id"]
    print(f"Take Over #{tid}: {t.get('title')}\nJarvis takes over in 3 seconds — let go of the mouse. "
          "Press esc to stop; moving the mouse pauses it. (Ctrl-C here stops it too.)")
    seen, waiting = 0, -1
    try:
        while True:
            time.sleep(1)
            code, t = _api("GET", f"/api/tasks/{tid}")
            for s in (t.get("steps") or [])[seen:]:
                print(f"  {s.get('n')}. {s.get('thought') or ''} → {s.get('observation') or ''}".rstrip())
            seen = len(t.get("steps") or [])
            if t.get("status") in ("done", "failed", "cancelled", "rejected"):
                print(f"{t['status']}: {t.get('result') or ''}")
                return
            p = t.get("pending") or {}
            if t.get("status") == "awaiting_approval" and waiting != seen:
                waiting = seen
                print(f"  waiting for you: {p.get('summary') or p.get('question') or p.get('reason')} "
                      "(decide on screen or in Jarvis › Tasks)")
    except KeyboardInterrupt:
        _api("POST", "/api/takeover/stop")
        print("\nStopped.")


TASK_ACTIONS = ("list", "new", "run", "approve", "reject", "show")


def cmd_task(a) -> None:
    words = list(a.words or [])
    if words and words[0] not in TASK_ACTIONS:
        return cmd_task_goal(" ".join(words), a)
    a.action = words[0] if words else "list"
    a.target = words[1] if len(words) > 1 else None
    from .agent import runner
    if a.action in ("run", "approve", "reject") and a.target:
        t = store.get_task(int(a.target))
        if t and runner._executor_kind(t) == "screen":
            raise SystemExit("Take Over tasks run inside the Jarvis engine (they need its overlay and Esc monitor). "
                             "Use `jarvis takeover \"goal\"` with Jarvis running, and decide on screen or in "
                             "Jarvis › Tasks.")
    if a.action == "new":
        from .agent.workflows import create_workflow_task
        params = dict(p.split("=", 1) for p in (a.param or []))
        tid = create_workflow_task(a.target, params)
        print(f"task #{tid} created — run with: jarvis task run {tid}")
    elif a.action == "run":
        status = runner.run_task(int(a.target))
        t = store.get_task(int(a.target))
        print(f"task #{a.target}: {status}")
        if t and t.get("pending"):
            print("Waiting for approval:", json.dumps(t["pending"], indent=2))
            print(f"approve with: jarvis task approve {a.target}")
    elif a.action in ("approve", "reject"):
        print(runner.approve(int(a.target), a.action == "approve", resume=True))
    elif a.action == "show":
        _print(store.get_task(int(a.target)))
    else:
        for t in store.tasks():
            print(f"#{t['id']:<4} {t['status']:<18} {t['kind']:<20} {t['title']}")


def cmd_task_goal(goal: str, a) -> None:
    """`jarvis task "goal"`: hand it to the running engine, which decides web / app / screen."""
    goal = goal.strip()
    if not goal:
        raise SystemExit('Tell Jarvis what to do, e.g. jarvis task "add milk to my Reminders"')
    params: dict = {"goal": goal}
    if getattr(a, "app", None):
        params["app"] = a.app
    if getattr(a, "url", None):
        params["url"] = a.url
    code, t = _api("POST", "/api/tasks", {"kind": "task", "params": params}, timeout=60)
    if code != 201:
        raise SystemExit(t.get("error") or f"Jarvis refused ({code})")
    tid, p = t["id"], t.get("params") or {}
    mode = p.get("mode")
    where = {"web": "in its own browser, in the background", "app": f"in {p.get('app')}, in the background",
             "screen": "on your screen — only if you say yes"}.get(mode, "")
    print(f"Task #{tid}: {t.get('title')}\nJarvis will do this {where}. "
          + ((p.get("route") or {}).get("reason") or "") + ".")
    if t.get("status") == "awaiting_approval":
        pend = t.get("pending") or {}
        print(f"  waiting for you: {pend.get('question') or pend.get('reason')} (answer in Jarvis › Tasks)")
        return
    if getattr(a, "no_wait", False):
        print("Follow it in Jarvis › Tasks.")
        return
    seen, waiting = 0, -1
    try:
        while True:
            time.sleep(1)
            code, t = _api("GET", f"/api/tasks/{tid}")
            for s in (t.get("steps") or [])[seen:]:
                print(f"  {s.get('n')}. {s.get('thought') or ''} → {s.get('observation') or ''}".rstrip())
            seen = len(t.get("steps") or [])
            if t.get("status") in ("done", "failed", "cancelled", "rejected"):
                print(f"{t['status']}: {t.get('result') or ''}")
                return
            pend = t.get("pending") or {}
            if t.get("status") == "awaiting_approval" and waiting != seen:
                waiting = seen
                print(f"  waiting for you: {pend.get('summary') or pend.get('question') or pend.get('reason')} "
                      "(decide in Jarvis › Tasks)")
    except KeyboardInterrupt:
        print(f"\nStopped watching; task #{tid} keeps going in the background (Jarvis › Tasks).")


def cmd_serve(a) -> None:
    import uvicorn
    from .server.app import create_app
    s = config.load_settings()["server"]
    print(f"Jarvis API on http://{s['host']}:{s['port']} (the menu bar app is the interface)")
    uvicorn.run(create_app(), host=s["host"], port=s["port"], log_level="warning")


def cmd_backend(a) -> None:
    from .server.backend import main as backend_main
    backend_main(supervised=a.supervised)


def cmd_doubletap(a) -> None:
    from .doubletap.app import main as doubletap_main
    doubletap_main()


def cmd_draft(a) -> None:
    from .doubletap.context import Context
    from .doubletap.draft import draft_reply
    thread = " ".join(a.message)
    ctx = Context(app="cli", recipient=a.to or "", thread_text=thread, kind=a.kind)
    res = draft_reply(ctx, instructions=a.instructions)
    print(res["text"])
    print(f"\n— {res.get('model')} · {res.get('ms')} ms · {res.get('examples_used') or 0} examples of your writing used")


def cmd_voice(a) -> None:
    from .doubletap import voice
    _print(voice.build_voice_profile() if a.rebuild else voice.voice_profile())


def cmd_profile(a) -> None:
    for kv in a.pairs or []:
        k, _, v = kv.partition("=")
        if v:
            store.set_profile(k.strip(), v.strip())
        else:
            store.delete_profile(k.strip())
    _print(store.profile())


def main(argv: list[str] | None = None) -> None:
    config.load_env()
    p = argparse.ArgumentParser(prog="jarvis", description="A private intelligence layer for your Mac.")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("permissions").set_defaults(fn=cmd_permissions)
    sub.add_parser("demo").set_defaults(fn=cmd_demo)
    sp = sub.add_parser("ingest"); sp.add_argument("-s", "--source", action="append"); sp.set_defaults(fn=cmd_ingest)
    sp = sub.add_parser("overnight"); sp.add_argument("--force", action="store_true"); sp.set_defaults(fn=cmd_overnight)
    sub.add_parser("daemon").set_defaults(fn=cmd_daemon)
    sub.add_parser("install-agent").set_defaults(fn=cmd_install_agent)
    sub.add_parser("uninstall-agent").set_defaults(fn=cmd_uninstall_agent)
    sp = sub.add_parser("ask"); sp.add_argument("question", nargs="+"); sp.set_defaults(fn=cmd_ask)
    sp = sub.add_parser("search"); sp.add_argument("query", nargs="+"); sp.add_argument("-k", type=int, default=10)
    sp.set_defaults(fn=cmd_search)
    sub.add_parser("cards").set_defaults(fn=cmd_cards)
    sub.add_parser("briefing").set_defaults(fn=cmd_briefing)
    sub.add_parser("workflows").set_defaults(fn=cmd_workflows)
    sp = sub.add_parser("task", help='"goal" (background task for the running Jarvis) | list | new KIND | run ID | '
                                     'approve ID | reject ID | show ID')
    sp.add_argument("words", nargs="*"); sp.add_argument("--param", "-p", action="append")
    sp.add_argument("--app", help="the Mac app to do it in"); sp.add_argument("--url", help="the web page to start on")
    sp.add_argument("--no-wait", action="store_true", help="don't follow its steps here"); sp.set_defaults(fn=cmd_task)
    sp = sub.add_parser("takeover", help="Jarvis drives your real mouse and keyboard (needs Jarvis running)")
    sp.add_argument("goal", nargs="*"); sp.add_argument("--app", help="only use this app")
    sp.add_argument("--no-keyboard", action="store_true", help="mouse clicks only")
    sp.add_argument("--stop", action="store_true", help="stop the running takeover"); sp.set_defaults(fn=cmd_takeover)
    sp = sub.add_parser("serve"); sp.add_argument("--no-open", action="store_true", help=argparse.SUPPRESS)
    sp.set_defaults(fn=cmd_serve)
    sp = sub.add_parser("backend"); sp.add_argument("--supervised", action="store_true"); sp.set_defaults(fn=cmd_backend)
    sub.add_parser("doubletap").set_defaults(fn=cmd_doubletap)
    sp = sub.add_parser("draft"); sp.add_argument("message", nargs="+"); sp.add_argument("--to")
    sp.add_argument("--kind", default="message", choices=["email", "message", "chat", "other"])
    sp.add_argument("-i", "--instructions"); sp.set_defaults(fn=cmd_draft)
    sp = sub.add_parser("voice"); sp.add_argument("--rebuild", action="store_true"); sp.set_defaults(fn=cmd_voice)
    sp = sub.add_parser("profile"); sp.add_argument("pairs", nargs="*"); sp.set_defaults(fn=cmd_profile)
    a = p.parse_args(argv)
    if not getattr(a, "fn", None):
        p.print_help()
        sys.exit(0)
    a.fn(a)


if __name__ == "__main__":
    main()
