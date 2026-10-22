"""Shared fakes for the Take Over tests: a ScreenExecutor stand-in and a scripted model."""
from __future__ import annotations

import json

from jarvis.agent.executor import Executor, format_element
from jarvis.agent.screen import TakeoverControl

ELEMENTS = {
    1: {"ref": 1, "role": "button", "ax_role": "AXButton", "name": "1", "center": [100, 200]},
    2: {"ref": 2, "role": "button", "ax_role": "AXButton", "name": "2", "center": [140, 200]},
    3: {"ref": 3, "role": "button", "ax_role": "AXButton", "name": "Multiply", "center": [180, 200]},
    4: {"ref": 4, "role": "button", "ax_role": "AXButton", "name": "Equals", "center": [220, 200]},
    5: {"ref": 5, "role": "button", "ax_role": "AXButton", "name": "Delete", "center": [260, 200]},
    6: {"ref": 6, "role": "textbox", "ax_role": "AXTextField", "subrole": "AXSecureTextField", "secure": True,
        "name": "Password", "value": "", "center": [300, 260]},
    7: {"ref": 7, "role": "textbox", "ax_role": "AXTextField", "name": "Search", "value": "", "center": [300, 300]},
}


class FakeScreen(Executor):
    kind = "screen"

    def __init__(self, app: str = "Calculator", bundle_id: str = "com.apple.calculator", title: str = "Calculator"):
        self.control = TakeoverControl()
        self.observed = {"pid": 4242, "app": app, "bundle_id": bundle_id, "window_title": title, "window_id": 9}
        self.acts: list[dict] = []
        self.parks: list[dict] = []
        self.resumes: list[dict] = []
        self.steps_shown: list[str] = []
        self.on_act = None           # (fake, action) -> None, runs before the action "happens"
        self.raise_once = None       # an exception to raise from the next act
        self.closed = False
        self.started = False

    def start(self, start_url=None):
        self.started = True
        self.control.set_mode("active")

    def observe(self):
        lines = [f"FRONT APP: {self.observed['app']}", f"FRONT WINDOW: “{self.observed['window_title']}”",
                 "WINDOW TEXT:", "0", f"ELEMENTS ({len(ELEMENTS)}):"]
        lines += [format_element(e) for e in ELEMENTS.values()]
        return "\n".join(lines), {k: dict(v) for k, v in ELEMENTS.items()}

    def act(self, action, element, approved=False):
        self.control.checkpoint()
        if self.on_act is not None:
            self.on_act(self, action)
        if self.raise_once is not None:
            e, self.raise_once = self.raise_once, None
            raise e
        self.control.checkpoint()      # what the real executor does before each posted event
        self.acts.append(dict(action, approved=approved))
        return f"Did {action.get('type')}."

    def focused(self):
        return None

    def set_step(self, text):
        self.steps_shown.append(text)
        self.control.step = text

    def on_park(self, pending):
        self.parks.append(pending)
        self.control.set_mode("parked")

    def on_resume(self, pending):
        self.resumes.append(pending)
        self.control.clear_pause()
        self.control.set_mode("active")

    def resume_state(self):
        return {"executor": "screen"}

    def close(self):
        self.closed = True
        self.control.set_mode("off")


def script(fake_llm, replies):
    """Make the fake model answer with these decisions in order (then `done`)."""
    queue = list(replies)

    def reply(messages, role, system, json_):
        if queue:
            r = queue.pop(0)
            if callable(r):
                r = r()
            return r if isinstance(r, str) else json.dumps(r)
        return json.dumps({"thought": "Finished", "action": {"type": "done", "summary": "84"}})
    fake_llm.reply = reply
    return queue


def click(ref, thought=None):
    return {"thought": thought or f"Clicking [{ref}]", "action": {"type": "click", "ref": ref}}
