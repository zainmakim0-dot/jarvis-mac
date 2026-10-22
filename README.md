# Jarvis

A private intelligence layer for your Mac. It reads your digital life on-device, builds a personal
knowledge base overnight while the Mac is charging, prepares things for you each morning, does
tedious web and app work with its own virtual cursor, and drafts replies in your own voice — all on
local models (Ollama on Apple Silicon). Nothing leaves the Mac unless you turn cloud models on.

| | |
|---|---|
| **Overnight context building** | Mail, Messages, Notes, Calendar, files and screenshots (OCR) → a local SQLite knowledge base with hybrid search, structured facts (subscriptions, flights, hotels, receipts, commitments) and people. Runs only on AC power, when you're away, in the night window. |
| **Sidekick** | Morning briefing + cards: renewals (price increases, unused services), meeting briefs for tomorrow, trips with missing pieces (a night without a hotel, no ride from the airport), an expense report compiled from business receipts, commitments you made that are due, bills / signatures / deliveries. |
| **Computer use** | Fill forms, book travel, cancel subscriptions, file expense reports — in its own Chrome window with a glowing virtual cursor, or in Mac apps via Accessibility. Anything that submits, pays, books, sends or deletes pauses for your approval. |
| **Take Over** | Tell Jarvis what to do and it drives your real screen, mouse and keyboard in any app while you watch: a glowing border and a status pill show it's in control, it still pauses before anything that sends, pays, deletes or quits, touching the mouse pauses it, and **esc** stops it instantly. |
| **Fill with Jarvis** | On a checkout or sign-up page, a big **⟡ Fill with Jarvis** button appears next to your browser window. One click and Jarvis fills your email, name, address and saved card while you watch — then stops: you type the security code and press Pay yourself. |
| **Double Tap** | Tap right ⌥ twice in any text field: Jarvis reads the conversation, drafts the reply you would write (learned from your sent mail and messages), and puts it at your cursor. Nothing is sent until you press send. |

## Quick start

Jarvis lives in your menu bar, to the right of the notch — no Dock icon, no windows, no browser.
Click the sun-on-the-horizon icon for **Today** (briefing + Sidekick cards), **Ask**, **Tasks**
(approvals) and **Settings**. Right-click it for Run overnight now, Pause, Double Tap and Quit.

Needs: macOS on Apple Silicon, [Ollama](https://ollama.com) with
`ollama pull qwen2.5:14b qwen2.5:7b nomic-embed-text`, Google Chrome, [uv](https://docs.astral.sh/uv/),
and the Xcode Command Line Tools.

```bash
cd ~/jarvis
uv sync
app/build.sh --run        # builds ~/Applications/Jarvis.app and starts it
```

The app starts the engine (`jarvis backend`) itself and stops it when you quit. With no data yet,
Today shows a short **Set up Jarvis** checklist for your own Mac:

1. Grant **Jarvis** Full Disk Access (Mail, Messages), Calendar, Notes, Accessibility (Double Tap,
   Take Over) and Screen Recording (screenshots in task reviews) — each row has a Grant… button.
   Permissions belong to the app, not Terminal.
2. Press **Read my Mac now**; progress shows live on Today.
3. Turn on **Open at Login** (right-click menu). From then on it builds overnight while charging.

Data lives in `~/Library/Application Support/Jarvis` (override with `JARVIS_HOME`).

## Commands

Everything is also available from the terminal:

```
jarvis status | permissions | demo | ingest [-s SOURCE] | overnight [--force]
jarvis backend | daemon | install-agent | uninstall-agent   (headless use without the app)
jarvis ask "question" | search "query" | cards | briefing
jarvis task new KIND -p key=value … | task run ID | task approve ID | task reject ID | workflows
jarvis takeover "goal" [--app NAME] [--no-keyboard] | takeover --stop   (needs Jarvis running)
jarvis doubletap | draft "their message" [--to NAME] | voice [--rebuild]
jarvis profile [key=value …]
```

App flags: `Jarvis.app/Contents/MacOS/Jarvis --selftest [--full]` checks it against the running
engine; `--snapshot DIR [--sample]` renders every panel section to PNGs. `jarvis://today`,
`jarvis://ask?q=…`, `jarvis://tasks`, `jarvis://settings` open the panel from scripts/Shortcuts;
`jarvis://takeover?goal=…` fills in a Take Over goal (you still press Take Over yourself).

## Privacy and safety

- Local models by default; cloud providers are refused unless `allow_cloud` is on (Settings), and
  then only for the role you point at one.
- Sources are opened read-only; Jarvis never modifies your mail, messages, notes or files.
- The engine's API (what the menu bar app talks to) listens on 127.0.0.1 only, checks the Host
  header and requires a custom header on every state-changing request.
- The agent's browser can only open http(s) pages and every connection it makes goes through a
  guard proxy: it can never reach Jarvis's own API, and reaches this Mac / your local network only
  when you started the task on that address yourself.
- Double Tap never logs what you type or what it drafts.
- Fill with Jarvis only checks whether form fields are empty (it never reads or logs what's on the page).
  Your payment card lives only in your Mac's Keychain; the model only ever sees placeholders, Jarvis asks
  "Enter your card ending 4242 on <site>?" before typing it, task steps show "•••• 4242", and it never
  stores or types the security code.
- Take Over only runs inside the engine with its overlay and Esc monitor up, one at a time, with a
  time limit (`agent.takeover_max_minutes`). It checks the front window before every click or
  keystroke, never types into password fields, and asks before Return, ⌘Q/⌘W, "Don't Save",
  Send/Pay/Delete-style buttons, and any action in Jarvis itself, password managers or
  System Settings › Privacy & Security.

## Development

```bash
uv run pytest -m "not live"                    # ~550 tests, ~2 min
JARVIS_LIVE=1 uv run pytest -m live          # real local model drives the agent on a fixture site
```

Architecture and module contracts: [`docs/DESIGN.md`](docs/DESIGN.md). The menu bar app is SwiftUI
in `app/Sources` (built with plain `swiftc` by `app/build.sh`).
