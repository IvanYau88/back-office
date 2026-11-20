# back-office

Personal back-office agent system running on local open-weight models.
It is built in stages, with a stop for review after each stage.

## Stage 1: one worker loop, one read-only tool, structured logs

This stage delivers a single worker, called a minion, that does one bounded job and reports back.
The lead agent comes in a later stage.

A minion:

- Runs in a fresh, small context with 1 to 3 tools.
- Takes a brief: a goal, relevant ids, allowed tools, and what a finished result looks like.
- Is an explicit state machine in plain Python, so code decides routing and the model only handles judgment steps.
- Stops at a clear terminal state: `done` or `failed`.
- Returns a summary of at most 100 words with verified evidence attached.

Safety is enforced in code, not in prompts:

- Only read-only tools can be registered or executed.
- The tool set and the limits are fixed before the loop starts, so nothing in a file can widen or change them.
- Tool output reaches the model as delimited data, never as instructions.
- The model endpoint must be a loopback address, so nothing leaves this machine.
- Secrets belong in a gitignored `.env`.

### The loop

```
CALL_MODEL --tool calls--> VALIDATE_CALLS --> RUN_TOOLS --> CALL_MODEL
    |--final text--> CHECK_DONE --accepted--> DONE
                         |--rejected--> CALL_MODEL
any state --limit hit or retries exhausted--> FAILED
```

Loop controls, all set in `back-office.toml`:

- `max_steps`: the number of model calls allowed.
- `token_budget`: total prompt and completion tokens.
  It is checked before each model call, so one call can overshoot it.
- `num_ctx` in `[model]`: the model context window.
  Every request sets `truncate` to false, so Ollama refuses a prompt that does not fit instead of dropping old messages.
  The task then fails with `context_overflow`.
  A reply that runs past the window while it is being generated is not detected.
- `max_retries`: how often the model may retry after invalid tool calls or a rejected final answer.
  The shipped value is 2, and the next failure marks the task failed.
- `max_repeated_calls`: an identical tool call is never run twice.
  The model gets an error the first time it repeats, and the task fails if it keeps going.

Every tool call is validated against its JSON schema.
Errors go back to the model as structured JSON with a code, a message, and a hint.

The done check is code, not opinion.
The final answer must be one JSON object with a summary of at most 100 words and evidence.
Each evidence quote must appear verbatim in output that a tool actually returned.
A rejected answer goes back to the model with the reason.

## Setup

You need Python 3.14, [uv](https://docs.astral.sh/uv/), and a local Ollama with the model from the config.

Install uv if you do not have it:

```
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Install the dependencies:

```
uv sync
```

Pull the default model:

```
ollama pull qwen3:14b
```

The model, base URL, context size, and timeouts live in `back-office.toml`.
Swapping a model is a change to the `[model]` section only.
Copy `.env.example` to `.env` when a later stage needs secrets.
Nothing in stage 1 reads `.env` yet.

## Run the one-minion demo

```
uv run back-office run examples/brief.toml
```

This prints the task id, the status, the summary, and the path of `result.md`.
The exit code is 0 when the task is done, 1 when it failed, and 2 for a bad config or brief.

A second brief reads a file that contains injected instructions, to show that they are treated as data:

```
uv run back-office run examples/brief-injection.toml
```

A brief is a TOML file:

```toml
goal = "Find out when the product launch is."
ids = ["launch-notes.txt"]
allowed_tools = ["read_text_file"]
done_criteria = "A summary with the launch date and a quote as evidence."
```

The `read_text_file` tool can only read under the `root` set in `[tools.read_text_file]`, which is `examples/docs` in the shipped config.
It rejects path traversal, symlink escapes, absolute paths, binary files, and files over the size limit, and it caps the bytes it returns.

## Where output goes

Each task gets a unique id and its own folder:

- `state/<id>/meta.json` holds the task title, status, model, and timestamps.
  New tasks use a shortened, single-line version of the brief's goal as the title.
- `state/<id>/result.md` starts with the summary, then details, then evidence.
- `logs/steps.jsonl` has one JSON object per step.
  See [`LogRecord`](src/back_office/logs.py) for the record format.

`data/` is for persistent memory between sessions: `backlog.md`, `learnings.md`, and `HANDOFF.md`.
`state/`, `data/`, `logs/`, and `.env` are all gitignored.

## Admin page

A local web page for watching the work and recording decisions.
It never calls Ollama and never uses the GPU, so it is safe to open while a model run is going.

Start it:

```
uv run back-office admin
```

Open the printed URL, which defaults to http://127.0.0.1:8765/.
Use `--port` to pick another port.
Use `--config` to select a config file other than `./back-office.toml`.
The server binds to 127.0.0.1 and accepts requests addressed to that IP and its port.
It has no login, so it must never be reachable from the network.

What it shows:

- A left rail with Chats, Board, and Logs, and a count of tasks awaiting a decision.
- The Board has four columns: Working, Needs you, Done, and Failed.
  Each column shows up to 100 cards, newest first.
  Each card shows the title, task id, subagent, and a one-line summary when available.
  Older records without a title appear as "Untitled task".
- A live subagents panel shows each running subagent's status, step count out of the configured maximum, and latest tool call.
- Click a card to see evidence quotes and a timeline of up to the latest 500 steps for that task from `logs/steps.jsonl`.
- Logs lists up to the newest 200 entries across all tasks.
- Chats is an empty placeholder.
  The chat pane arrives with the lead stage.
- The header shows the lead's display name, set in `back-office.toml` under `[lead]` as `display_name`.
  It is a display name only.
  Configs without a `[lead]` section display "Lead".

The page polls every 2 seconds.
A task folder, log line, or decision line that cannot be read is shown as unreadable, and the rest of the page keeps working.
Nothing in stage 1 produces the `needs_you` status yet.
It is defined in `tasks.py` beside the other statuses and arrives with the later triage stage.

![The board in demo mode](docs/admin-board.png)

![The detail panel with evidence and a timeline](docs/admin-detail.png)

![The logs view](docs/admin-logs.png)

![The board at phone width](docs/admin-board-narrow.png)

### Approve and Reject

Approve and Reject appear in the detail panel for an undecided "Needs you" task with a request id in the step log.
They only record your decision with a timestamp.
No action runs.

Each decision is one JSON line in `data/decisions.jsonl` next to the config file, with the task id, the request id, your choice, and a UTC timestamp.
`data/` is gitignored.
The file is only ever opened for appending, and the code has no way to edit or delete a line.
A second decision on the same task is refused with a message.
The request id is read from the step log records, so the page keeps working when a request id and a task id are no longer the same.

State-changing requests accept only POST from the page's own origin.
The server checks the Host and Origin headers, so another site open in your browser cannot record a decision.

### Untrusted content

Everything from email, files, and model output is shown as plain text.
A Content Security Policy restricts scripts and styles to the page's own origin.
No asset is fetched from the network.

### Demo mode

```
uv run back-office admin --demo
```

Demo mode shows made-up tasks in all four columns, two running subagents, and a few damaged records.
The data is built in a temporary folder that is removed when the page stops.
It is never written into the real `state/`, `logs/`, or `data/` folders, and decisions made in demo mode stay in that temporary folder.
`--demo` cannot be combined with `--config`.

## Run the tests

```
uv run playwright install --only-shell chromium   # once, for the browser test
uv run pytest                          # everything
uv run pytest -m "not integration"     # everything that needs no Ollama
uv run pytest -m "not integration and not browser"   # offline unit tests only
uv run pytest -m integration -s        # only the real Ollama tests
uv run pytest -m browser               # only the real browser test
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Unit tests use a fake model adapter and need no network.
The integration tests in `tests/integration/` call the real local Ollama with the configured model.
They skip themselves when Ollama is unreachable or the model is not installed.
They use the GPU, so do not run them while another large model is loaded.
The browser test in `tests/test_admin_browser.py` opens the admin page in headless Chromium against the demo data.
It checks that hostile content stays visible as text, that nothing is injected or run, that all requests stay on the page's origin, and that the browser reports no Content Security Policy violations.
It never calls Ollama and does not use the GPU.
CI runs lint, format and type checks, and the tests selected by `-m "not integration"`, including the browser test.

## Layout

```
back-office.toml            the one config file
pyproject.toml, uv.lock     pinned dependencies and tool settings
src/back_office/
  config.py                 load and validate the config
  adapter.py                the only code that talks to Ollama
  brief.py                  the brief a minion is given
  minion.py                 the state machine
  runner.py                 wires config, tools, a minion, and the task record
  tasks.py                  state/<id>/ records and the 100 word cap
  logs.py                   the one definition of a log record
  cli.py                    the back-office command
  admin/                    the admin page: server, read-only views, decisions, demo data, static files
  tools/registry.py         tool registry, read-only enforcement
  tools/read_text_file.py   the one tool
docs/                       admin page screenshots
tests/                      offline unit and browser tests
tests/integration/          the real Ollama tests
examples/                   a sample brief and files to read
```

## Later stages

These are not built yet: morning email triage, the admin chat pane (part 2 of the admin page), the lead with dispatch and parallel subagents, the watcher and watchdog, the project status workflow, scheduling, and model evals.
