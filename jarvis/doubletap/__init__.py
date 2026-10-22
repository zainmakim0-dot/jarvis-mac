"""Double Tap: tap the hotkey twice in any text field → a reply drafted in your voice at the cursor.

Public entry points (lazy, so importing this package doesn't load AppKit):
    draft.draft_reply(context, instructions=None, stream=None)
    voice.voice_profile() / voice.build_voice_profile() / voice.set_notes(notes)
    hotkey.heartbeat()          listener status written by the running app
    app.attach() / app.main()
"""


def draft_reply(context, instructions=None, stream=None):
    from .draft import draft_reply as f
    return f(context, instructions=instructions, stream=stream)


def voice_profile():
    from .voice import voice_profile as f
    return f()


def build_voice_profile(use_llm=True, progress=None):
    from .voice import build_voice_profile as f
    return f(use_llm=use_llm, progress=progress)


def set_notes(notes):
    from .voice import set_notes as f
    return f(notes)


def heartbeat():
    from .hotkey import heartbeat as f
    return f()
