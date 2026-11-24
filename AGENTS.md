# Project agent memory

This file is the project's committed home for project-intrinsic agent knowledge: build, test, release, architecture, and sharp-edge notes that should travel with the code.

- Setup, run, test, and layout commands are in `README.md`.
  CI runs the same lint, format, type, and offline test commands.
- The project is built in stages with a captain review after each one.
  Do not build later-stage features early.
  README lists what is out of scope.
- Naming: code, files, log values, and docs say lead and subagent, never Marshal or minion.
  Old task and log records that store "minion" are left as they are and must keep displaying (`tests/test_admin_lead_views.py`).
  A request owns one or more subagent tasks: each request has its own `request_id` (`tasks.new_request_id`), separate from the task id.
  Every task has a unique id and a `state/<id>/` folder with `meta.json` and `result.md`.
  `result.md` starts with a summary of at most 100 words, enforced in `tasks.py`.
- Safety is enforced in code, not prompts: read-only tools only (`tools/registry.py`), loopback-only model URL (`config.py`), tool output delimited as untrusted data, and tool set and limits fixed before the loop starts (`subagent.py`).
  `tests/test_untrusted_content.py` guards this, so keep it passing.
- Only `adapter.py` may talk to Ollama.
  Unit tests use `tests/fakes.py` and must stay offline.
- Gmail: the one scope (`gmail.readonly`) and the host allow-list live only in `gmail/policy.py`, and `gmail/http.py` is the only Gmail network code.
  Tokens, client secrets, and codes travel as `gmail/secret.py` `Secret` values; `tests/test_gmail_no_secrets.py` and `tests/test_gmail_network.py` guard this, so keep them passing.
  Gmail tests use `tests/gmail_fakes.py` and never call Google.
- `tests/integration/` calls the real Ollama and uses the GPU.
  It skips itself when Ollama or the model is missing.
- Never write the em dash character in any text.
  Markdown has one sentence per line.
- Decisions: `decide/switch.py` is the one place that says what may be sent to the cloud backend, and `CloudGate.ask` is the only route to it.
  Never log context text, a backend's raw answer, or exception text.
  `RawAnswer` and the triage summarizer's `RawSummary` are deliberately not dataclasses, because `LogRecord.to_json` uses `asdict`; `tests/test_decide_no_echo.py` guards this.
  A mail source is never an argument: it is bound to `Content`, and only `gmail/content.py` sets it, from the fetching mailbox and the API's `labelIds`.
  The switch matches the mailbox's address, which `connect()` reads from Google's profile endpoint; an account label is a display name and must never decide what may be sent.
  A real cloud backend's `ask_cloud` must start with `redeem_permit(request, permit)`.
  The local and escalation slots get text with no switch, so they take exactly a `LocalDecider` (`decide/local.py`) over a `LocalModel`, checked when the setup is built and again before each request (`tests/test_decide_local_only.py`).
  Tests fill them with `tests/decide_fakes.py` `FakeBackend(...).decider`, which fakes Ollama at `http.client`; never add a seam above the model.
  `tests/test_decide_boundary.py` drives `decide()` with a counting fake cloud backend, and its source scans enforce all of the above.
  Keep it passing, and route new code through `CloudGate.ask` and the Gmail builder instead of editing that test.
  See [Decisions](README.md#decisions).
- Triage (`triage/`, `tools/gmail_tools.py`): read-only and records only.
  Mail enters `decide()` only as `Content` from `gmail/content.py`, built from a `FetchedMessage`; the mailbox's address and label come from the `GmailClient`, which only `connect()` builds, so never pass an address or an account label next to a client.
  `TriageSetup` takes exactly a `LocalSummarizer` (`summarizer.py`) over exactly an `adapter.py` `LocalModel`, which validates its own construction and connects only to the `LoopbackAddress` it checked; never accept a model by what it looks like (`tests/test_triage_summarizer.py`).
  Tests fake Ollama for it below the model, at `http.client`, with `tests/fakes.py` `fake_ollama_port`.
  Only `gmail/storage.py` makes a `StoredToken` (`SecretsStore.record_sign_in` or a token file), and `record_sign_in` holds the only copy of the one-label-one-address rule.
  Mail text is never logged by triage code; `tests/test_triage_workflow.py` scans the code for write calls and checks this.
  Each proposal also writes one TERMINAL step record, because the admin page needs a request id in the task's log to record Allow or Deny.
  Category labels come from `LABELS` in `evals/cases.py`, so keep one list.
- Model evals live in `src/back_office/evals/`, with cases in `evals/cases/` and committed reports and results in `docs/evals/`; README "Model evals" covers running and reading them.
  The done check's one-code-fence rule is `unfence` in `subagent.py`, and the eval harness reuses it, so keep one copy.
  The report's fence counts come from `check_fence` next to it, which calls the same parser.
  The real loop retries an Ollama tool-call parse error (`MalformedResponseError`) within `max_retries`, like the eval does.
  Eval inputs reuse the subagent prompt builders in `subagent.py`, so editing those prompts changes every case hash and an older results file can no longer be resumed.
  Real-model eval runs stay out of CI.
  Attempts record `grader_version`; changing grading rules means bumping `GRADER_VERSION`, keeping the old rules reproducible, and regrading into a separate file (`eval regrade`), never editing a results file.
- Log record shape lives only in `logs.py` (`LogRecord`).
  The admin page reads it from there.
- "Decided" for a task is defined once in `admin/service.py` (`is_decided`, `needs_captain`, `board_status`), so the rail badge and the Needs you column cannot disagree.
  Every scrolling box in `app.css` must be `position: relative` or sticky, because `.sr-only` is absolutely positioned and would otherwise stretch the document.
- New code uses the names "lead" and "subagent".
- The [admin page](README.md#admin-page) must never import the adapter, runner, or subagent (`tests/test_admin_isolation.py`).
  Only `admin/decisions.py` touches the append-only decisions file.
  The page shows record, log, and model text with `textContent` only, so never use `innerHTML` in `admin/static/`.
  See `tests/test_admin_browser.py` for the browser regression test, which also checks phone width and 44px targets.
- A task's `meta.json` keeps its brief, who wrote it, and its allowed tools with their read-only flags, written at creation (`tasks.py` `brief_fields`).
  The admin page reads tool access from there because it may not import the registry.
  The lead chat is a shell: only demo mode has a chat file (`admin/chat.py`).

## Maintaining this file

Keep this file for knowledge useful to almost every future agent session in this project.
Do not repeat what the codebase already shows; point to the authoritative file or command instead.
Prefer rewriting or pruning existing entries over appending new ones.
When updating this file, preserve this bar for all agents and keep entries concise.
