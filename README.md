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

The model, its loopback URL, the retry limit, and the data and skills folders live in `hugo.toml`.
Secrets go in `.env`, which is gitignored; copy `.env.example` to start.
Personal data goes in `data/`, which is also gitignored.

## Run the tests

```
uv run pytest -m "not integration"     # everything that needs no Ollama
uv run pytest -m integration -s        # only the real Ollama tests
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Unit tests fake Ollama at `http.client` and need no network.
Integration tests call the real local Ollama and skip themselves when it or the model is missing.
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
src/hugo/
  config.py                 load and check the config, loopback-only model URL
  adapter.py                the only code that talks to Ollama
  secret.py                 a value that never prints, logs, or serializes
  evals/stats.py            statistics kept for the release gate
  cli.py                    the hugo command
tests/                      offline unit tests
docs/                       the survey, the roadmap, and past evals
```
