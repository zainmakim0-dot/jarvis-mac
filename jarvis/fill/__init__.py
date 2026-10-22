"""Fill with Jarvis: a big button for web forms (email, address, payment...) that starts a fill-only Take Over.

    fields.py   classify_field / detect_form — pure, unit-tested
    watcher.py  FormWatcher: polls the front browser's AX tree (~1.5 s, bounded) and drives the button
    button.py   the floating non-activating "⟡ Fill with Jarvis" pill (AppKit, main thread)
    flow.py     build_goal / start_fill: the takeover restricted to that browser, with the field hints
    card.py     the payment card: macOS Keychain only, placeholders for the model, masking everywhere

attach() is called by the engine (server/backend.py) when settings.fill.enabled is on.
"""
from __future__ import annotations


def attach():
    """Start the watcher + floating button inside the running engine (main thread). Returns the watcher."""
    from . import watcher
    from .button import FillButton
    w = watcher.FormWatcher()
    btn = FillButton(on_fill=w.clicked_fill, on_dismiss=w.clicked_dismiss)
    w.button = btn
    return w.start()
