# Sentient

A private intelligence layer for your Mac. It reads your digital life on-device, builds a personal
knowledge base overnight while the Mac is charging, prepares things for you each morning, does
tedious web and app work with its own virtual cursor, and drafts replies in your own voice — all on
local models (Ollama on Apple Silicon). Nothing leaves the Mac unless you turn cloud models on.

| | |
|---|---|
| **Overnight context building** | Mail, Messages, Notes, Calendar, files and screenshots (OCR) → a local SQLite knowledge base with hybrid search, structured facts (subscriptions, flights, hotels, receipts, commitments) and people. Runs only on AC power, when you're away, in the night window. |
| **Sidekick** | Morning briefing + cards: renewals (price increases, unused services), meeting briefs for tomorrow, trips with missing pieces (a night without a hotel, no ride from the airport), an expense report compiled from business receipts, commitments you made that are due, bills / signatures / deliveries. |
| **Computer use** | Fill forms, book travel, cancel subscriptions, file expense reports — in its own Chrome window with a glowing virtual cursor, or in Mac apps via Accessibility. Anything that submits, pays, books, sends or deletes pauses for your approval. |
| **Double Tap** | Tap right ⌥ twice in any text field: Sentient reads the conversation, drafts the reply you would write (learned from your sent mail and messages), and puts it at your cursor. Nothing is sent until you press send. |

## Quick start

Sentient lives in your menu bar, to the right of the notch — no Dock icon, no windows, no browser.
Click the sun-on-the-horizon icon for **Today** (briefing + Sidekick cards), **Ask**, **Tasks**
(approvals) and **Settings**. Right-click it for Run overnight now, Pause, Double Tap and Quit.

Needs: macOS on Apple Silicon, [Ollama](https://ollama.com) with
`ollama pull qwen2.5:14b qwen2.5:7b nomic-embed-text`, Google Chrome, [uv](https://docs.astral.sh/uv/),
and the Xcode Command Line Tools.

```bash
cd ~/sentient
uv sync
app/build.sh --run        # builds ~/Applications/Sentient.app and starts it
```

The app starts the engine (`sentient backend`) itself and stops it when you quit. With no data yet,
the panel offers **Run the demo** (a synthetic persona, Maya Chen) — or point it at your own life:

1. Open Sentient → Settings → Permissions and grant **Sentient** Full Disk Access (Mail, Messages)
   and Accessibility (Double Tap, Mac-app tasks). Permissions belong to the app, not Terminal.
2. Settings → Knowledge: switch your sources on (the demo switches them off), then **Run now**.
3. Turn on **Open at Login** (right-click menu). From then on it builds overnight while charging.

Data lives in `~/Library/Application Support/Sentient` (override with `SENTIENT_HOME`).

## Commands

Everything is also available from the terminal:

```
sentient status | permissions | demo | ingest [-s SOURCE] | overnight [--force]
sentient backend | daemon | install-agent | uninstall-agent   (headless use without the app)
sentient ask "question" | search "query" | cards | briefing
sentient task new KIND -p key=value … | task run ID | task approve ID | task reject ID | workflows
sentient doubletap | draft "their message" [--to NAME] | voice [--rebuild]
sentient profile [key=value …]
```

App flags: `Sentient.app/Contents/MacOS/Sentient --selftest [--full]` checks it against the running
engine; `--snapshot DIR [--sample]` renders every panel section to PNGs. `sentient://today`,
`sentient://ask?q=…`, `sentient://tasks`, `sentient://settings` open the panel from scripts/Shortcuts.

## Privacy and safety

- Local models by default; cloud providers are refused unless `allow_cloud` is on (Settings), and
  then only for the role you point at one.
- Sources are opened read-only; Sentient never modifies your mail, messages, notes or files.
- The engine's API (what the menu bar app talks to) listens on 127.0.0.1 only, checks the Host
  header and requires a custom header on every state-changing request.
- The agent's browser can only open http(s) pages and every connection it makes goes through a
  guard proxy: it can never reach Sentient's own API, and reaches this Mac / your local network only
  when you started the task on that address yourself.
- Double Tap never logs what you type or what it drafts.

## Development

```bash
uv run pytest -m "not live"                    # ~550 tests, ~2 min
SENTIENT_LIVE=1 uv run pytest -m live          # real local model drives the agent on a fixture site
```

Architecture and module contracts: [`docs/DESIGN.md`](docs/DESIGN.md). The menu bar app is SwiftUI
in `app/Sources` (built with plain `swiftc` by `app/build.sh`).
