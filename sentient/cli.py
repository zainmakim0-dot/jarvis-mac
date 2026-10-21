"""sentient — command line.

    sentient status                 what Sentient knows, models, permissions, last overnight run
    sentient permissions            macOS permissions checklist
    sentient demo                   load the synthetic demo persona and build its knowledge base
    sentient ingest [-s SOURCE]     pull new data from your sources now
    sentient overnight [--force]    run the full overnight pipeline (ignores power/idle with --force)
    sentient daemon                 wait for charging + idle at night, then run overnight
    sentient install-agent          start the daemon at login (LaunchAgent)
    sentient uninstall-agent
    sentient ask "question"         answer from your knowledge base
    sentient search "query"
    sentient cards                  Sidekick's current cards
    sentient briefing               today's briefing
    sentient task new KIND --param k=v ...   create a computer-use task (fill_form, book_travel, ...)
    sentient task run ID            run it (pauses for approval on consequential steps)
    sentient task approve ID | reject ID
    sentient workflows              list task kinds
    sentient backend [--supervised] everything but the UI: local API, overnight scheduler, Double Tap
                                    (the menu bar app, app/ → Sentient.app, starts this for you)
    sentient serve                  the local API only (for development)
    sentient doubletap              Double Tap only: tap right ⌥ twice to draft a reply in your voice
    sentient draft "their message" [--to NAME] [--kind email|message] [-i "shorter"]
    sentient voice [--rebuild]      your writing-voice profile (what Double Tap imitates)
    sentient profile [key=value ...]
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
    print("Open Sentient from the menu bar (build it once with app/build.sh).")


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
    print(b["body_md"] if b else "No briefing yet — run `sentient overnight --force`.")


def cmd_workflows(a) -> None:
    from .agent.workflows import WORKFLOWS
    for kind, w in WORKFLOWS.items():
        print(f"{kind:<22} {w['title']}\n    params: {', '.join(w['params'])}")


def cmd_task(a) -> None:
    from .agent import runner
    if a.action == "new":
        from .agent.workflows import create_workflow_task
        params = dict(p.split("=", 1) for p in (a.param or []))
        tid = create_workflow_task(a.target, params)
        print(f"task #{tid} created — run with: sentient task run {tid}")
    elif a.action == "run":
        status = runner.run_task(int(a.target))
        t = store.get_task(int(a.target))
        print(f"task #{a.target}: {status}")
        if t and t.get("pending"):
            print("Waiting for approval:", json.dumps(t["pending"], indent=2))
            print(f"approve with: sentient task approve {a.target}")
    elif a.action in ("approve", "reject"):
        print(runner.approve(int(a.target), a.action == "approve", resume=True))
    elif a.action == "show":
        _print(store.get_task(int(a.target)))
    else:
        for t in store.tasks():
            print(f"#{t['id']:<4} {t['status']:<18} {t['kind']:<20} {t['title']}")


def cmd_serve(a) -> None:
    import uvicorn
    from .server.app import create_app
    s = config.load_settings()["server"]
    print(f"Sentient API on http://{s['host']}:{s['port']} (the menu bar app is the interface)")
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
    p = argparse.ArgumentParser(prog="sentient", description="A private intelligence layer for your Mac.")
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
    sp = sub.add_parser("task"); sp.add_argument("action", nargs="?", default="list",
                                                 choices=["list", "new", "run", "approve", "reject", "show"])
    sp.add_argument("target", nargs="?"); sp.add_argument("--param", "-p", action="append"); sp.set_defaults(fn=cmd_task)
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
