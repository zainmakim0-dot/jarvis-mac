# Jarvis — design

A private intelligence layer for macOS. It reads your digital life **on-device**, builds a
personal knowledge base overnight while the Mac is charging, surfaces things worth your
attention (Sidekick), and does tedious computer work for you with its own virtual cursor —
always stopping for your approval before anything consequential.

## Principles

1. **Local by default.** Ingestion, indexing, extraction, embeddings and answers run on
   Ollama models on this Mac. The knowledge base never leaves the device. Cloud models are
   only used if `settings.allow_cloud` is turned on, and then only for the role you point at
   one (the UI says so plainly).
2. **Overnight, not in your way.** Heavy work waits for AC power + an idle user + the night
   window. Everything is incremental and resumable.
3. **Prepare, don't commit.** Sidekick prepares; the agent fills and navigates; *you* press the
   button that submits, pays, books, sends or deletes. Consequential actions become an
   approval request.
4. **Degrade gracefully.** Missing permission, missing model, unreachable app → that source
   or feature reports why and everything else keeps working.

## Layout and ownership

```
jarvis/
  config.py  db.py  store.py  models.py  cli.py     core (done) — shared contracts below
  connectors/   A  read sources → store.Item; permissions checklist; ingest()
  demo/         B  synthetic persona dataset (+ connectors/demo.py)
  intel/        B  index, search, ask, extract, entities, sidekick, prep, briefing
  overnight/    B  pipeline, scheduler (power/idle/window), launchd
  agent/        C  computer use: runner, web + desktop executors, virtual cursor, workflows, policy
  server/       D  local JSON API (app.py) + headless backend process (backend.py)
  app/          F  native SwiftUI menu bar app (Jarvis.app): the whole user interface
  doubletap/    E  Double Tap: hotkey → read context → draft in your voice → insert
tests/          each owner adds tests/test_<area>_*.py; conftest gives a tmp home + fake_llm
```

Owners only edit files in their own directories (plus their tests). Core files are shared and
should not be changed without a good reason; if a core change is unavoidable, keep it
additive (new helper functions), never change existing signatures.

## Core contracts (already implemented)

- `config.home()` data dir (env `JARVIS_HOME`), `config.now()` (env `JARVIS_NOW`),
  `config.load_settings()/save_settings(patch)`, `config.artifacts_dir()`.
- `db.get()` per-thread sqlite connection. Schema in `db.py` — read it.
- `store.Item(source, ext_id, kind, title, body, ts, author, participants, url, meta)`;
  `store.upsert_item(item) -> (id, changed)` (changed items get `indexed_at`/`extracted_at`
  cleared and their chunks/extractions deleted).
- `store.add_extraction / extractions`, `upsert_card / cards / set_card_status`,
  `create_task / get_task / tasks / update_task / add_task_step`, `start_run / finish_run /
  last_run`, `log_activity / activity`, `profile / set_profile`, `save_briefing / latest_briefing`,
  `rows(sql,args) / one(sql,args)` for ad-hoc reads.
- `models.chat(messages, role, system, json)`, `models.chat_json(...)`, `models.embed(texts)`,
  `models.available(role)`, `models.ModelUnavailable`, `models.override(chat=, embed=)`.
  Roles: `fast` (qwen2.5:7b), `smart` (qwen2.5:14b), `agent` (qwen2.5:14b), `embed`
  (nomic-embed-text, falls back to a 384-d hashing embedding).

## A — connectors

`jarvis/connectors/__init__.py` is written (core): `Connector` base, `UnavailableConnector`,
`registry()` (imports `connectors/<name>.py` → class in `MODULES`; import failure → unavailable),
`ingest(names, progress, should_stop)`, and `permissions()` → `connectors.permissions.checklist()`.
A writes `mail.py messages.py notes.py calendar.py files.py screenshots.py permissions.py`;
B writes `demo.py`. The contract:

```python
class Connector:                       # base
    name: str                          # mail | messages | notes | calendar | files | screenshots | demo
    def check(self) -> tuple[bool, str]          # can we read it right now? reason if not
    def fetch(self, cursor: str | None, since: float) -> Iterator[store.Item]
    new_cursor: str | None             # set by fetch once exhausted; persisted to sources.cursor

def registry() -> dict[str, Connector]           # includes DemoConnector from .demo (B writes it)
def ingest(names: list[str] | None = None, progress=None) -> dict
    # runs enabled connectors (settings.sources) or `names`, upserts items, updates the
    # sources table (status ok|unavailable|error, detail, last_run, last_ok, items),
    # logs activity, returns {source: {"new": n, "updated": n, "status": ..., "detail": ...}}
def permissions() -> list[dict]                  # [{key, name, ok, detail, settings_url}]
```

Item conventions (others rely on these):
- email: `title`=subject, `body`=plain text (HTML stripped), `author`="Name <addr>",
  `participants`=all addresses, `meta={mailbox, to, cc, message_id, has_attachments, account}`,
  `url`="message://<message-id>".
- message: one Item per conversation per day (`ext_id`=chat guid + date) so threads read
  naturally; `body` lines "Name: text", and the user's own lines are always "Me: text";
  `meta={chat, service, handles, from_me: n_lines_from_me}`; `title` = chat display name / contact.
- email from the user (Sent mailbox, or author address is one of the user's accounts) carries
  `meta.from_me=True`. Double Tap learns the user's voice from these and from "Me:" lines.
- note: `title`, `body` plain text, `meta={folder}`.
- event: `ts`=start, `meta={end, location, calendar, attendees:[{name,email}], notes, all_day, url}`,
  `body`=notes + location + attendees text. Include events from `now-lookback` to `now+60 days`.
- file: `url`=absolute path, `title`=filename, `body`=extracted text (pdf via pypdf), `meta={ext, size}`.
- screenshot: `url`=path, `body`=OCR text (Vision framework), `meta={width,height}`.

Real sources: Mail (`~/Library/Mail/V*/MailData/Envelope Index` + `.emlx`, needs Full Disk
Access), Messages (`~/Library/Messages/chat.db`, FDA; decode `attributedBody` when `text` is
NULL), Notes (JXA/AppleScript via `osascript`, Automation permission), Calendar (EventKit via
pyobjc, falling back to JXA), Files (settings.files), Screenshots (screencapture location,
`Screenshot*`/`Screen Shot*` PNGs, OCR via `Vision.VNRecognizeTextRequest`). Read databases
read-only (`file:...?mode=ro`, copy to tmp if locked). Never modify user data.

Permissions checklist keys: `full_disk_access`, `accessibility`, `screen_recording`,
`calendars`, `automation_notes`, `ollama` (with the System Settings deep links
`x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles` etc.).

## B — intelligence + overnight + demo

```python
# intel/index.py
def chunk_text(text, size=1200, overlap=150) -> list[str]
def index_pending(progress=None, limit=None) -> int     # items with indexed_at NULL → chunks+embeddings
# intel/search.py
def search(query, k=10, kinds=None, since=None, until=None) -> list[dict]
    # hybrid: FTS5 bm25 + cosine over chunk embeddings, reciprocal-rank fusion
    # each hit: {"item": item_row_dict, "score": float, "snippet": str, "chunk_id": int|None}
# intel/ask.py
def ask(question, k=8) -> {"answer": str, "citations": [{"n", "item_id", "title", "source", "kind", "ts"}]}
    # role "smart"; answers only from retrieved context, cites [n]; if model unavailable
    # returns the top hits as the answer with a note.
# intel/extract.py
def extract_pending(progress=None, limit=None) -> int
    # rules first (regex: money, dates, flight numbers, confirmation codes, "renews on"...),
    # then LLM (role "fast", JSON) only on items a keyword prefilter flags. Sets extracted_at.
# intel/entities.py
def update_entities() -> int          # people from authors/participants/attendees; mentions
def infer_profile() -> None           # store.set_profile(..., source="inferred"): name, email, phone...
# intel/sidekick.py
def run_detectors(progress=None) -> list[int]   # card ids created/refreshed
# intel/prep.py
def prepare_meeting(event_item_id) -> str        # markdown brief
def build_itinerary(trip_key) -> dict            # {"md": str, "path": html artifact}
def build_expense_report(start, end) -> int      # task id (kind expense_report, status awaiting_approval)
# intel/briefing.py
def build_briefing(progress=None) -> str         # markdown; store.save_briefing(today, md)
# overnight/pipeline.py
def run_overnight(force=False, progress=None, should_stop=None) -> dict  # the runs row (dict)
    # ingest → index → extract → entities/profile → sidekick → prep → briefing
    # each stage time-boxed + try/except: one failure makes the run "partial", not "failed"
# overnight/power.py   on_ac_power() -> bool, idle_seconds() -> float, battery() -> dict
# overnight/scheduler.py  should_run(now=None) -> (bool, reason); daemon_loop()
    # daemon also stops a running pipeline if the user comes back / unplugs (should_stop)
# overnight/launchd.py  install() / uninstall() / status() -> dict  (~/Library/LaunchAgents/com.jarvis.daemon.plist)
```

Extraction `data` shapes (UI and agent rely on them):
- `subscription`: `{service, amount, currency, period: monthly|yearly|weekly, renews_on: "YYYY-MM-DD", manage_url?, last_used?}`
- `flight`: `{airline, flight_number, from, to, depart: ISO, arrive: ISO, confirmation, passenger?}`
- `hotel`: `{name, address, check_in: "YYYY-MM-DD", check_out, confirmation}`
- `car`: `{company, pickup: ISO, dropoff: ISO, location, confirmation}`
- `receipt`: `{merchant, amount, currency, date: "YYYY-MM-DD", category, business: bool, trip_key?}`
- `task`: `{text, due?: "YYYY-MM-DD", from?}`  (commitments: "I'll send it by Friday")
- `ts` column = the date that matters (renewal, departure, check-in, purchase, due).

Card kinds and `actions` (`[{label, type: "task"|"open"|"dismiss"|"ask", task?: {kind, title, params}, url?, question?}]`):
- `subscription` — renewing in ≤14 days (priority 1 if ≤3 days or price went up / looks unused).
  Actions: "Cancel for me" → task `cancel_subscription {service, manage_url}`; "Keep".
- `meeting_prep` — meetings in the next ~36h with external attendees or a non-trivial topic;
  `body_md` = brief (who they are, last threads, open commitments, docs). Action: "Open brief".
- `travel` — grouped trip (flights+hotels+cars within a window, keyed `trip:<dest>:<date>`);
  missing pieces flagged (no hotel for a night, no ride from airport). Actions: "Build itinerary",
  "Find a hotel" → task `book_travel`.
- `expense` — business receipts not yet reported. Action: "Compile expense report" → task.
- `task` — commitments you made that are due soon.
- `digest` — anything else important (bills due, deliveries, docs waiting for signature).

Demo persona (`jarvis/demo/`, `connectors/demo.py` `DemoConnector(name="demo")`): one
coherent, realistic person (~150–250 items) generated **relative to `config.now()`** so it is
always "current": emails (incl. subscription renewals with prices, a price increase, flight +
hotel confirmations for a trip next week, receipts from a past business trip, meeting threads,
newsletters/noise), messages, notes, calendar events (tomorrow's meetings with external
people), a couple of files, a screenshot OCR text. It must exercise every card kind.

## C — computer use

```python
# agent/workflows.py
WORKFLOWS: dict[str, {"title", "description", "params": [names], "goal": template, "start_url"?: template}]
    # fill_form, book_travel, cancel_subscription, expense_report(submit), custom (free goal),
    # desktop (goal on a native app)
def create_workflow_task(kind, params, card_id=None, status="queued") -> int
# agent/runner.py
def run_task(task_id, max_steps=None) -> str   # blocking; returns final status
def start_task(task_id) -> None                 # background thread (used by the server)
def approve(task_id, approved: bool, note=None, resume=True) -> str
def cancel(task_id) -> None
# agent/policy.py
def needs_approval(action, element) -> str | None   # reason, using settings.agent.approval_keywords
```

- **Agent loop**: observe → decide (role `agent`, JSON action) → policy → act → record step
  (`store.add_task_step` with thought, action, observation, screenshot path). Context given to
  the model: goal, the user's profile (`store.profile()`), relevant knowledge-base snippets
  (`intel.search`), the current observation, the last few steps.
- **Observation, not pixels**: the web executor gives a compact numbered list of interactive
  elements (role, name/label, value, options) plus page title/URL/visible text excerpt, so a
  text-only local model can operate it. Screenshots are still captured for the user's review.
- **Actions**: `goto(url)`, `click(ref)`, `type(ref, text)`, `select(ref, option)`,
  `check(ref)`, `scroll(dir)`, `press(key)`, `wait(s)`, `extract(note)`, `ask_user(question)`,
  `done(summary)`, `fail(reason)`.
- **Web executor**: Playwright driving its *own* Chrome window (persistent profile in
  `home()/browser-profile`, `channel=settings.agent.browser_channel`), so your browser and
  your mouse are untouched. A **virtual cursor** (injected overlay: a distinct glowing pointer
  that glides to each target, ripples on click, label of the current step) shows what it is doing.
- **Desktop executor** (macOS native apps): Accessibility API via pyobjc — snapshot the
  frontmost/target app's AX tree into numbered elements, `AXPress`, set `AXValue`, keyboard
  via `CGEventPostToPid` (does not move your cursor). A transparent click-through overlay
  window draws the virtual cursor. Needs Accessibility permission; reports cleanly if missing.
- **Take Over** (`agent/screen.py`, workflow `takeover`, executor `"screen"`): operates the whole
  Mac with the *real* pointer and keyboard. observe() = frontmost app + focused window AX elements
  (with on-screen centres), its menu bar / open menu, other running apps (Chromium/Electron get
  `AXManualAccessibility`/`AXEnhancedUserInterface`). act(): click = glide the cursor (~250 ms of
  mouse-moved events) and click; type = click to focus then key events with the text attached;
  press; scroll; switch_app / open_app; every posted event is tagged with `SYNTHETIC_TAG` in
  `kCGEventSourceUserData`. **Focus guard**: before each event the front pid/window must still be the
  observed one (and the spot under the cursor must belong to it), else `FocusChanged` → re-observe.
  **Human override**: a listen-only `CGEventTap` on the main run loop; Esc (keycode 53, no modifiers)
  → `StopRequested` / status `cancelled` "Stopped — you pressed Esc"; untagged mouse / key / scroll
  input while acting → `HumanOverride` → pending `{type: "paused"}` with Resume (approve or
  `POST /api/tasks/{id}/resume`) / Stop. Pure classifiers: `classify_event`, `OverrideClassifier`.
  **Overlay** (main thread, click-through, all screens and Spaces): glowing violet border, status
  pill under the menu bar, the violet virtual cursor, a 3 s countdown; approvals show Approve /
  Reject buttons in a non-activating panel (never keyboard shortcuts). Never types into
  `AXSecureTextField` (the runner turns it into a question). One takeover at a time
  (`runner.TakeoverBusy`), never replayed after a restart (failed "Interrupted"), time limit
  `agent.takeover_max_minutes` (excluding time spent waiting for you). Policy: Return, ⌘Q/⌘W/⌘⌫,
  window close buttons, "Don't Save"/Quit/Move to Trash/Allow…; `policy.app_reason`: Jarvis,
  password managers, System Settings › Privacy & Security → every action; Terminal-like apps → first
  action. Runs only inside the engine (`screen.host_ready()`); `jarvis takeover` posts to its API.
  API: `POST /api/takeover {goal, app?, allow_keyboard?}`, `POST /api/takeover/stop`,
  `POST /api/takeover/pause`, `GET /api/takeover`, `/api/status` → `takeover: {active, task_id,
  step, paused, waiting, state}`.
- **Fill with Jarvis** (`jarvis/fill/`, settings `fill.enabled` / `fill.button`): the engine's form watcher
  (`fill.attach()`, hosted by `server/backend.py` like Double Tap) polls the front *browser* (Safari, Chrome,
  Arc, Brave, Edge, Firefox, Orion, Vivaldi — by bundle id) every ~1.5 s on a background thread: one bounded AX
  walk of the focused window (≤1,800 nodes, 0.7 s, 0.3 s AX messaging timeout; Chromium gets
  `AXManualAccessibility`), then cheap re-checks of the known fields. Text fields inside the web area are
  classified by `fields.classify_field(label, placeholder, role, autocomplete, identifier)` (email, name,
  first/last, phone, company, address lines, city, state, zip, country, card number / expiry / name, cvc,
  password; search, coupon, gift-card, one-time-code fields are None). ≥2 visible empty non-password fields →
  a form. Values are only tested for emptiness; nothing about pages is logged; `/api/status` → `fill`
  reports counts and kinds only. The floating non-activating pill "⟡ Fill with Jarvis" (`fill/button.py`) sits
  at the bottom-right of the browser window, hides when another app comes to the front, the form goes away or
  the page changes, and its × hides it for that page (window title + host). Never while a takeover runs.
  Clicking it (or `POST /api/fill {app?}`, or "Fill this form" in the menu bar app, which targets the browser
  you were in) starts a takeover with `params {goal, app: <browser>, fill: true, host, card, cvc}`: the goal
  names the browser and page, lists the detected fields (label = kind) and uses the takeover's `fill_goal`
  (fill fields, never submit). **Card data**: number, name, expiry, billing ZIP live only in the login Keychain
  (generic password "Jarvis payment card", via `/usr/bin/security`, secret on stdin; `fill/card.py`, adapter
  faked in tests); never a CVC. The model only sees placeholders (`{{card_number}}`, `{{card_expiry}}`,
  `{{card_name}}`, `{{card_zip}}`) in its profile; `policy.card_reason` makes such a type action an approval
  "Enter your card ending 4242 on <host>?" (host from the web area's AXURL); one approval covers that page's
  card fields in that task; ScreenExecutor substitutes the real values only for approved actions, records
  "card number (•••• 4242)", masks card numbers in observations and stops taking screenshots once card data
  is on the page. The model's action JSON is stripped of runner-only keys (approved, card_host…). A
  security-code field (or `{{cvc}}`, or `done` with a CVC on the form) → a pause "Type your security code,
  then press Resume". `policy.typing_refusal`: password fields (secure or labelled) → a question instead.
  API: `GET /api/fill/card` (masked), `PUT /api/fill/card {number, name, expiry, zip?}` (Luhn; a cvc key is
  refused), `DELETE /api/fill/card`.
- **Approval**: before a consequential action (policy) the runner screenshots, sets
  `status=awaiting_approval`, `pending={action, element, reason, screenshot}`, and stops.
  `approve(..., True)` performs that exact action and continues; reject → `rejected`.
  `ask_user` also pauses (`pending.type="question"`; the answer comes in `note`).
- **expense_report** tasks created by B arrive `awaiting_approval` with a report artifact;
  approving one with `params.submit_url` runs the web agent to submit it, else marks it `done`.
- Tests: a local fixture site (forms, multi-step booking, a "cancel subscription" flow with a
  confirm button) served on a random port; agent driven by a scripted fake LLM; plus a
  `live`-marked test with the real local model.

## D — dashboard

`server/app.py: create_app() -> FastAPI` serving `server/static/` and a JSON API on 127.0.0.1:

```
GET  /api/status                 counts, sources table, models, permissions, last run, daemon/launchd status
GET  /api/briefing               latest briefing
GET  /api/cards                  open cards;  POST /api/cards/{id}/status {status}
POST /api/cards/{id}/actions/{i} run action i (task → create_workflow_task + start_task)
GET  /api/search?q=              hybrid search
POST /api/ask {question}         answer + citations
GET  /api/items/{id}             one item (for citations)
GET  /api/tasks, /api/tasks/{id} (with steps);  POST /api/tasks {kind, params}
POST /api/tasks/{id}/approve {approved, note};  POST /api/tasks/{id}/cancel
GET  /api/workflows
GET  /api/profile;  PUT /api/profile {key: value};  DELETE /api/profile/{key}
GET  /api/settings;  PATCH /api/settings
POST /api/overnight/run          start a forced run in the background; GET /api/runs
GET  /api/activity
GET  /api/artifacts/{path}       files under artifacts_dir only
```

Views: **Today** (morning briefing + Sidekick cards with their actions), **Ask** (chat over
your knowledge base, citations open the item), **Tasks** (approval queue first: what the agent
wants to do, screenshot, Approve/Reject; live step timeline for running tasks; new task from a
workflow), **Knowledge** (sources with status/counts/last run, permissions checklist with deep
links, overnight schedule + "Run now", activity log), **Profile** (form-fill facts),
**Settings** (models, cloud toggle with an honest privacy note, overnight window, folders).
`server/menubar.py`: NSStatusItem showing the open-card / pending-approval count, menu with
"Open Jarvis", "Run overnight now", "Pause".

## E — Double Tap (instant replies in your voice)

Tap the hotkey twice (default: right ⌥, `settings.doubletap`) in any text field — a Mail reply,
Messages, Slack, a web textarea — and Jarvis drafts the reply *you* would write, using the
conversation on screen plus your history with that person, then puts it at your cursor.

```python
# doubletap/hotkey.py
class DoubleTapDetector:      # pure state machine, unit-tested: feed(key, down, t) -> bool (fired)
    # a "tap" = the modifier pressed and released alone (no other key/modifier in between) within
    # ~300ms; two taps within interval_ms fire. Holding, chording (⌥+letter) or typing resets it.
def start_listener(on_fire) -> object   # NSEvent global+local monitors for flagsChanged/keyDown
                                        # (needs Accessibility; returns None + reason if missing)
# doubletap/context.py
@dataclass Context: app, bundle_id, window_title, selected_text, field_text, before_cursor,
                    recipient (best guess: name/email/handle), thread_text (conversation on screen),
                    kind ("email"|"message"|"chat"|"other")
def capture() -> Context            # AX: frontmost app → focused element (AXValue, AXSelectedText,
                                    # AXSelectedTextRange), window title; Mail: quoted original
                                    # in the reply body + To field; Messages: chat.db rows for the
                                    # open conversation (window title / selected chat) — read-only
# doubletap/voice.py
def my_texts(kind=None, recipient=None, limit=...) -> list[dict]   # the user's own writing from the KB
def build_voice_profile() -> dict   # stats (length, greeting/sign-off habits, capitalisation,
                                    # punctuation, emoji, contractions, per-channel differences)
                                    # + an LLM-written style guide; saved to home()/voice.json;
                                    # run as an overnight stage
def voice_profile() -> dict         # cached load (builds a stats-only one if missing)
def examples(context, k=6) -> list[str]   # the user's own past messages most like this one,
                                          # same recipient first, same channel second
# doubletap/draft.py
def draft_reply(context, instructions=None, stream=None) -> dict
    # {"text", "recipient", "kind", "examples_used", "kb_hits", "model", "ms"}
    # prompt = voice guide + few-shot examples + relevant KB facts (intel.search on the thread)
    # + the thread; if the field already has text, continue/finish it rather than replace it.
    # Never invents commitments the user didn't make: dates/numbers only from the context.
# doubletap/insert.py
def insert(text, context) -> str    # AX set AXSelectedText on the focused element (inserts at the
                                    # cursor, keeps undo) → fallback: clipboard + ⌘V via CGEvent,
                                    # restoring the previous clipboard. Returns the method used.
# doubletap/panel.py                # floating non-activating NSPanel near the caret: "Drafting…",
                                    # then the draft; ↩ insert, ⌘R regenerate, esc dismiss, type to
                                    # give an instruction ("shorter", "say no politely")
# doubletap/app.py
def attach() -> object               # wire hotkey → capture → draft (background thread) → panel/insert
                                     # into an already-running NSApplication (the menu bar app calls it)
def main() -> None                   # `jarvis doubletap`: standalone accessory app
```

Server (D): `POST /api/draft {thread, recipient?, kind?, instructions?, field_text?}` → draft_reply
on a Context built from the body; `GET /api/voice` → voice_profile(); `POST /api/voice/rebuild`.
UI: a **Double Tap** view: hotkey + status (Accessibility granted? listener running?), your voice
profile (stats + style guide, editable notes appended to the guide via settings-free
`voice.json` "notes"), and a "try it" box (paste a message → draft).
The menu bar app (`server/menubar.py`) calls `doubletap.app.attach()` when
`settings.doubletap.enabled`, so one process hosts the menu bar icon, the hotkey and the panel.
Overnight pipeline (B) runs `doubletap.voice.build_voice_profile()` as a stage after entities.
Nothing typed is sent anywhere; drafts are never sent automatically — you press send.

## F — the menu bar app (replaces the browser dashboard)

The user interface is a native menu bar extra (`app/`, SwiftUI, `swiftc` via `app/build.sh` →
`~/Applications/Jarvis.app`, `LSUIElement`, bundle id `local.jarvis`). There is no web UI.

- **Engine supervision**: the app spawns `<repo>/.venv/bin/jarvis backend --supervised` (repo path
  baked into Info.plist `JarvisRepo`, env `JARVIS_APP=1`), waits for `READY 127.0.0.1:<port>`,
  restarts it with backoff, and SIGTERMs it on quit. Because the engine is the app's child, macOS
  attributes Full Disk Access / Accessibility / Screen Recording to Jarvis.app. `server/backend.py`
  hosts the API (uvicorn thread), the overnight scheduler (`daemon_loop` thread) and Double Tap (AppKit
  run loop), and exits if its parent goes away.
- **Panel**: NSPopover from the status item (400×600): Today, Ask, Tasks, Settings; right-click menu
  for Run overnight now / Pause / Double Tap / Open at Login / Quit. Badge = approvals, then new cards
  (`/api/status` → `counts.approvals`, `counts.cards_new`). Notifications for new approvals and the
  morning "prepared N things".
- The section-D API above is the contract between the app and the engine (Host + `X-Jarvis` guards
  unchanged). `jarvis serve` runs the API alone for development.
