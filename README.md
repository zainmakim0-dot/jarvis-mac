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

Needs: macOS on Apple Silicon, [Ollama](https://ollama.com) with
`ollama pull qwen2.5:14b qwen2.5:7b nomic-embed-text`, Google Chrome, and
[uv](https://docs.astral.sh/uv/).

```bash
cd ~/sentient
uv sync
uv run playwright install chromium   # fallback browser for the agent

uv run sentient demo        # try it on a synthetic persona (Maya Chen) — ~2 min
uv run sentient serve       # dashboard at http://127.0.0.1:8777
```

Use your own data instead of the demo:

```bash
uv run sentient permissions          # what to grant in System Settings (Full Disk Access, Accessibility…)
uv run sentient overnight --force    # build your knowledge base now (first run can take a while)
uv run sentient install-agent        # from now on, run overnight automatically (LaunchAgent)
uv run sentient menubar              # menu bar icon + Double Tap hotkey
```

Re-enable real sources after the demo from the dashboard (Knowledge → sources), since `sentient demo`
switches them off. Data lives in `~/Library/Application Support/Sentient` (override with `SENTIENT_HOME`).

## Commands

```
sentient status | permissions | demo | ingest [-s SOURCE] | overnight [--force]
sentient daemon | install-agent | uninstall-agent
sentient ask "question" | search "query" | cards | briefing
sentient task new KIND -p key=value … | task run ID | task approve ID | task reject ID | workflows
sentient serve | menubar | doubletap | draft "their message" [--to NAME] | voice [--rebuild]
sentient profile [key=value …]
```

## Privacy and safety

- Local models by default; cloud providers are refused unless `allow_cloud` is on (Settings), and
  then only for the role you point at one.
- Sources are opened read-only; Sentient never modifies your mail, messages, notes or files.
- The dashboard listens on 127.0.0.1 only, checks the Host header and requires a custom header on
  every state-changing request.
- The agent's browser can only open http(s) pages, can never reach the Sentient dashboard, and can
  only reach this Mac / your local network when you started the task on that address yourself.
- Double Tap never logs what you type or what it drafts.

## Development

```bash
uv run pytest -m "not live"                    # ~550 tests, ~2 min
SENTIENT_LIVE=1 uv run pytest -m live          # real local model drives the agent on a fixture site
```

Architecture and module contracts: [`docs/DESIGN.md`](docs/DESIGN.md).
