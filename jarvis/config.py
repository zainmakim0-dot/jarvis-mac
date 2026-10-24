"""Paths, settings and the clock.

Everything Jarvis knows lives under one directory (JARVIS_HOME, default
~/Library/Application Support/Jarvis). Nothing is written anywhere else
except the optional LaunchAgent plist.
"""
from __future__ import annotations

import json
import os
import time
from copy import deepcopy
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def home() -> Path:
    p = Path(os.environ.get("JARVIS_HOME") or Path.home() / "Library/Application Support/Jarvis")
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return home() / "jarvis.db"


def artifacts_dir() -> Path:
    """Generated files: itineraries, expense reports, agent screenshots."""
    p = home() / "artifacts"
    p.mkdir(parents=True, exist_ok=True)
    return p


def now() -> float:
    """Epoch seconds. Overridable (JARVIS_NOW) so tests and demos are reproducible."""
    v = os.environ.get("JARVIS_NOW")
    return float(v) if v else time.time()


DEFAULTS: dict = {
    # Which sources the overnight run reads. "demo" is a synthetic persona for trying Jarvis out.
    "sources": {
        "mail": False,              # Apple Mail; off: Gmail is read directly
        "gmail": True,              # needs gmail.address + an app password in the Keychain
        "messages": True,
        "notes": True,
        "calendar": False,          # Apple Calendar (EventKit); off: Google Calendar is read directly
        "google_calendar": True,    # needs google_calendar.ics_urls
        "files": True,
        "screenshots": True,
        "demo": False,
    },
    # Gmail over IMAP (imap.gmail.com) with a Google app password kept in the Keychain.
    "gmail": {"address": ""},
    # Google Calendar: each calendar's "Secret address in iCal format" (Settings › Integrate calendar).
    "google_calendar": {"ics_urls": []},
    "files": {
        "folders": ["~/Documents", "~/Desktop", "~/Downloads"],
        "extensions": [".txt", ".md", ".pdf", ".csv", ".rtf", ".html", ".json"],
        "max_bytes": 5_000_000,
    },
    # Lookback for the first ingest of each source (days).
    "lookback_days": 365,
    "overnight": {
        "window_start": "00:30",   # local time
        "window_end": "06:30",
        "require_ac_power": True,
        "min_idle_minutes": 10,    # user must be away from the keyboard
        "check_every_minutes": 15,
    },
    # Model ids are "<provider>:<model>". Providers: ollama (on-device), gemini, openrouter, anthropic.
    # Cloud providers are refused unless allow_cloud is true.
    "models": {
        "fast": "ollama:qwen2.5:7b",      # extraction, classification, short summaries
        "smart": "ollama:qwen2.5:14b",    # briefings, meeting prep, answers
        "agent": "ollama:qwen2.5:14b",    # computer use
        "embed": "ollama:nomic-embed-text",
    },
    "allow_cloud": False,
    "agent": {
        "max_steps": 40,
        # Actions whose target text matches these words pause for your approval.
        "approval_keywords": ["submit", "pay", "purchase", "buy", "book", "confirm", "place order",
                              "send", "delete", "cancel subscription", "checkout", "sign", "transfer"],
        "browser_channel": "chrome",
        "headless": False,
        # Take Over (Jarvis drives your real mouse and keyboard): hard time limit per takeover,
        # not counting the time it waits for you.
        "takeover_max_minutes": 10,
        # Background tasks ("Give Jarvis a task"): the agent's browser stays off-screen and never takes
        # the focus, Mac apps are worked through Accessibility without bringing them forward.
        "background": True,
        "max_background_web": 2,     # browser tasks running at once
        "max_background_app": 1,     # Mac-app tasks running at once
        "router_role": "fast",       # model that decides web / app / screen when the rules can't tell
    },
    "server": {"host": "127.0.0.1", "port": 8777},
    # Double Tap: tap the key twice quickly to draft a reply in your voice where your cursor is.
    "doubletap": {
        "enabled": True,
        "key": "right_option",      # right_option | left_option | right_command | right_control | right_shift | fn
        "interval_ms": 350,         # max gap between the two taps
        "model_role": "smart",      # fast for snappier, rougher drafts
        "confirm": False,           # false: write the draft straight into the reply box (never sent); true: panel first
        "keep_warm": True,          # keep the model loaded while you're at the Mac so drafts take a second, not ~30
    },
    # Fill with Jarvis: notice web forms in your browser and offer a button that fills them (Take Over).
    "fill": {
        "enabled": True,            # watch the front browser for fillable forms
        "button": True,             # show the floating "Fill with Jarvis" button
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def settings_path() -> Path:
    return home() / "settings.json"


def load_settings() -> dict:
    p = settings_path()
    user = json.loads(p.read_text()) if p.exists() else {}
    return _merge(DEFAULTS, user)


def save_settings(patch: dict) -> dict:
    """Deep-merge `patch` into the saved settings and return the effective settings."""
    p = settings_path()
    user = json.loads(p.read_text()) if p.exists() else {}
    user = _merge(user, patch)
    p.write_text(json.dumps(user, indent=2))
    return _merge(DEFAULTS, user)


def save_env_var(key: str, value: str) -> None:
    """Set KEY=value in <home>/.env (owner-only) and in this process."""
    p = home() / ".env"
    lines = [ln for ln in (p.read_text().splitlines() if p.exists() else []) if not ln.startswith(f"{key}=")]
    lines.append(f"{key}={value}")
    p.write_text("\n".join(lines) + "\n")
    os.chmod(p, 0o600)
    os.environ[key] = value


def load_env() -> None:
    """Load KEY=VALUE lines from <project>/.env and <home>/.env (cloud keys are optional)."""
    for f in (PROJECT_ROOT / ".env", home() / ".env"):
        if not f.exists():
            continue
        for line in f.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
