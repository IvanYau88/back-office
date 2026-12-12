# Hugo

Hugo is a personal life-admin agent: one agent on one local model, running entirely on this desktop.
Its first job is Yahoo Mail triage.
No email content, memory, or credentials leave the machine, and there are no cloud model calls.

Hugo is being rebuilt as a single agent in stages, each stopping for review.
[`docs/stage0-survey.md`](docs/stage0-survey.md) has the plan and the reasons, and [`docs/roadmap.md`](docs/roadmap.md) lists what comes later.
The code from before the restart is at commit `eb3cded`.

## Setup

You need Python 3.14, [uv](https://docs.astral.sh/uv/), and a local [Ollama](https://ollama.com) with the model from the config.

Install the dependencies:

```
uv sync
```

Pull the default model:

```
ollama pull gemma4:12b-it-q4_K_M
```

The model server and model, its loopback URL, the retry limit, and the data and skills folders live in `hugo.toml`.
Secrets go in `.env`, which is gitignored; copy `.env.example` to start.
Personal data goes in `data/`, which is also gitignored.

## The brain

Hugo's memory is one SQLite file, `data/state.db`, created on first use and readable only by you.

```
uv run hugo brain init       # create data/state.db and data/MEMORY.md
uv run hugo brain status     # row counts and the latest runs
```

It holds five kinds of record:

- `raw_log`: every run, decision, action, outcome, and correction, in order.
  It is append-only: SQLite triggers refuse every change and every delete.
  Its entries hold small structured data only; code refuses long text, body or password fields, and `Secret` values, so a full email or a credential cannot be logged by accident.
- `episodes`: dated events in one short line, such as a correction you made.
- `facts`: durable facts.
  A fact you state is approved as written; a fact Hugo proposes waits for your approval.
- `lessons`: what Hugo learns, first as candidates and then promoted.
  Each lesson keeps who or what produced it, the runs behind it, and how often it has fired.
  Only you can promote a lesson, and the database itself refuses any other promotion.
  A lesson is either a rule, which code applies before any model call, or guidance, which a prompt may include.
- `runs`: one row per run, with its skill, whether it was a dry run, and how it ended.

Every change to memory happens inside a run and is written to `raw_log`, so the log explains how memory came to be what it is.
After every run, `data/MEMORY.md` is rebuilt from the database so you can read what Hugo knows.
Do not edit it: change memory with the commands below.

```
uv run hugo fact add "My dentist is Dr Lee." [--scope sender:lee@clinic.example]
uv run hugo fact list [--all]
uv run hugo fact approve ID
uv run hugo fact retire ID
uv run hugo lesson list [--status candidate|promoted|retired]
uv run hugo log [--run RUN_ID] [--limit N]
uv run hugo memory mirror
```

Memory is filed under one scope: `general`, `skill:<name>`, `sender:<address>`, or `domain:<domain>`.

### The retrieval gate

Before a model call, code decides whether the call needs memory and fetches only what fits.
A skill lists the scope kinds it may use; a skill that lists none never gets memory.
The gate looks up promoted lessons and approved facts in exactly the scopes that apply to the call, most specific first, and caps what a prompt may include.
Candidate lessons, proposed facts, and anything retired are never returned.
Rule lessons go to code, never into a prompt.
To see what the gate would give one call:

```
uv run hugo memory recall SKILL --sender someone@example.com
```

## The model

Hugo talks to one local model server, chosen in `hugo.toml` under `[model]`:

- `backend = "ollama"`: Ollama, the default, with `gemma4:12b-it-q4_K_M`.
- `backend = "llama-server"`: llama.cpp's server through its OpenAI-compatible API.
  Set `name` to the served file name (or its `--alias`), and start the server with a context (`-c`) of at least `num_ctx`.

Before the first request of every run, Hugo proves the model is a model file on this machine, and stops with an error if it is not.
A loopback URL alone is not enough, because Ollama can serve cloud models whose names end in `cloud` from 127.0.0.1.
Those are refused, as is a model that is not downloaded, an Ollama entry too small to be a model, and a llama-server whose model file is not on this machine or is not the configured model.

Every model call makes one narrow decision for one skill:

1. The prompt holds the skill's steps, NEVER rules, and examples, the memory the retrieval gate allowed, and the input as untrusted data between markers with a new random code each call.
2. The server constrains the answer to the skill's JSON schema (Ollama `format`, llama-server `response_format`).
3. Code checks the answer: it must parse, match the schema, and pass any extra checks.
4. A failed check goes back to the model with its exact problems, at most `max_retries` times (2), and then the item is marked "needs Zoe" and left as it is.
5. A server error is recorded as a model error and never treated as an answer.

Thinking is set per skill, in its `+++` block.
Each run writes a trace to `data/traces/<run id>.jsonl`, one line per decision: the input as the model saw it (each field cut to 2,000 characters), the memory ids used, every attempt with its answer and failed checks, token counts, timings, and tokens per second.

To prove the configured model is local and answers in the schema, and to time it:

```
uv run hugo model check            # thinking off
uv run hugo model check --think    # thinking on, if the model supports it
```

It runs a built-in skill over five made-up emails through the same path as real decisions.

## Skills

Each job is one Markdown file in `skills/`, loaded only when that job runs.
A skill file has a TOML block between `+++` lines with its name, description, version, whether the model thinks, and which memory scopes it may use.
Then it has four sections: numbered steps, an output schema as one JSON block, NEVER rules as bullets, and 3 to 5 examples with an input and an output each.
Every example's output must match the schema.
The full format is in `src/hugo/skills/loader.py`.

```
uv run hugo skill list
uv run hugo skill check [NAME ...]
```

## Run the tests

```
uv run pytest -m "not integration"     # everything that needs no Ollama
uv run pytest -m integration -s        # only the real model server tests
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Unit tests fake Ollama at `http.client` and need no network.
Integration tests call the real local Ollama, and llama-server when `HUGO_LLAMA_SERVER_URL` and `HUGO_LLAMA_SERVER_MODEL` are set, and skip themselves when a server or model is missing.
CI runs lint, format and type checks, and the tests selected by `-m "not integration"`.

## Model evals before the restart

`docs/evals/` keeps the model evals that chose `gemma4:12b`.
The latest report is [`docs/evals/2026-12-11-gpt-oss-report.md`](docs/evals/2026-12-11-gpt-oss-report.md), with [notes](docs/evals/2026-12-11-notes.md) on speed and memory on a 16 GB GPU.
The harness that produced them was retired with the old design, and those files are kept as history.

## Layout

```
hugo.toml                   the one config file, with no secrets
.env                        secrets (gitignored)
data/                       personal data (gitignored)
skills/                     one Markdown file per job
src/hugo/
  config.py                 load and check the config, loopback-only model URL
  model/http.py             the only code that connects to a model server
  model/backends.py         Ollama and llama-server, and the local-model check
  model/prompt.py           the messages for one decision
  model/client.py           one checked decision, retries, needs Zoe
  model/trace.py            data/traces/<run id>.jsonl
  model/selfcheck.py        hugo model check
  secret.py                 a value that never prints, logs, or serializes
  brain/db.py               the state.db schema, its migrations, and its own rules
  brain/store.py            runs, the raw log, episodes, facts, and lessons
  brain/scopes.py           the one shape memory is filed under
  brain/retrieval.py        the retrieval gate
  brain/mirror.py           data/MEMORY.md
  skills/loader.py          load and check one skill file
  evals/stats.py            statistics kept for the release gate
  cli.py                    the hugo command
tests/                      offline unit tests
docs/                       the survey, the roadmap, and past evals
```
