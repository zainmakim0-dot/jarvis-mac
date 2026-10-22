"""The "Pause overnight" flag, shared by the menu bar, the dashboard and the scheduler.

There is no setting for it (pausing is a temporary state, not a preference), so it is a file:
`home()/paused`. While it exists the overnight scheduler should not start a run. The file holds
a small JSON note saying when and from where it was paused.
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import config


def pause_path() -> Path:
    return config.home() / "paused"


def is_paused() -> bool:
    return pause_path().exists()


def paused_info() -> dict | None:
    p = pause_path()
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text() or "{}")
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def set_paused(paused: bool, by: str = "dashboard") -> bool:
    p = pause_path()
    if paused:
        p.write_text(json.dumps({"since": config.now(), "by": by}))
    else:
        p.unlink(missing_ok=True)
    return is_paused()
