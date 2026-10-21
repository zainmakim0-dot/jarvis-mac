"""Helpers for scripting a fake agent model against observations of the fixture site."""
from __future__ import annotations

import json
import re

LINE = re.compile(r'^\[(\d+)\] (\S+) "((?:[^"\\]|\\.)*)"(.*)$')


def page_of(messages) -> str:
    """The CURRENT PAGE section of the agent's step message."""
    msg = messages[0]["content"]
    return msg.split("CURRENT PAGE", 1)[-1]


def elements(obs: str) -> list[dict]:
    out = []
    in_els = False
    for line in obs.splitlines():
        if line.startswith("ELEMENTS"):
            in_els = True
            continue
        if not in_els:
            continue
        m = LINE.match(line)
        if not m:
            continue
        rest = m.group(4)
        val = re.search(r'(?:value|selected)="((?:[^"\\]|\\.)*)"', rest)
        out.append({"ref": int(m.group(1)), "role": m.group(2), "name": json.loads('"' + m.group(3) + '"'),
                    "value": json.loads('"' + val.group(1) + '"') if val else None,
                    "checked": "checked=true" in rest, "line": line})
    return out


def ref(obs: str, name: str, role: str | None = None) -> int | None:
    for e in elements(obs):
        if name.lower() in e["name"].lower() and (role is None or e["role"] == role):
            return e["ref"]
    return None


def el(obs: str, name: str, role: str | None = None) -> dict | None:
    for e in elements(obs):
        if name.lower() in e["name"].lower() and (role is None or e["role"] == role):
            return e
    return None


def title(obs: str) -> str:
    m = re.search(r"^TITLE: (.*)$", obs, re.M)
    return m.group(1) if m else ""


def reply(action: dict, thought: str = "scripted") -> str:
    return json.dumps({"thought": thought, "action": action})


def fill_next(obs: str, fields: list[tuple[str, str, str]]) -> dict | None:
    """First (kind, label, value) that isn't done yet → its action. kind: type | select | check."""
    for kind, label, value in fields:
        e = el(obs, label)
        if e is None:
            continue
        if kind == "type" and (e["value"] or "") != value:
            return {"type": "type", "ref": e["ref"], "text": value}
        if kind == "select" and (e["value"] or "") != value:
            return {"type": "select", "ref": e["ref"], "option": value}
        if kind == "check" and not e["checked"]:
            return {"type": "check", "ref": e["ref"], "checked": True}
    return None
