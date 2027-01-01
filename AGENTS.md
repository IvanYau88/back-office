# Project agent memory

This file is the project's committed home for project-intrinsic agent knowledge: build, test, release, architecture, and sharp-edge notes that should travel with the code.

- Setup, run, test, and layout commands are in `README.md`.
  CI runs the same lint, format, type, and offline test commands.
- Hugo is one local agent on one local model (Ollama or llama-server, `gemma4:12b` by default).
  It is built in stages, listed in `docs/stage0-survey.md`, with a stop for the owner's approval after each one.
  Do not build later-stage features early, and keep `docs/roadmap.md` items out until their stage.
- The code before the single-agent restart is at commit `eb3cded`.
  Retired modules can be restored from there instead of being rewritten.
- Hard rules, enforced in code, never only in prompts:
  - No email content, memory, or credentials leave this machine, and there are no cloud model calls.
    The model URL must be a loopback address (`config.py` `loopback_address`).
    The one exception, which the owner asked for on 2026-12-30, is CareerOps (below): words the owner typed for it go to their own Claude chat.
  - Secrets live in `.env` and travel as `secret.py` `Secret` values.
    Personal data lives in the gitignored `data/` folder, and old credentials in the gitignored `secrets/` folder; `tests/test_gitignore.py` guards both.
  - Never log credentials or full email bodies.
  - Mail triage may only move mail into `Hugo/` folders.
    It never deletes, sends, replies, or unsubscribes, and an allow-list of commands enforces that.
  - Every model call returns schema-checked JSON (JSON-schema constrained output, then checked by code).
    Facts and numbers always come from code or the owner, never from the model: a model may choose, label, or plan, but every number, date, name, or amount shown or stored is fetched or computed by code.
    Keep each call as narrow as the job allows; triage and job tracking stay one decision per call.
  - Hugo's own words, written or spoken, never carry text an email's sender (or a feed) wrote: `screens/provenance.py` refuses a reply that repeats it, and its `CODE_KEYS` is the one list of fields code controls.
  - Work counts only after its checks pass.
    A failed check is retried with its exact error at most `max_retries` times (2), and then the item is marked "needs owner" (`needs_owner`).
- The brain (`src/hugo/brain/`) is `data/state.db`.
  `raw_log` is append-only by SQLite trigger, and only the owner promotes a lesson, which the schema also enforces; schema CHECKs use `IS`, because SQL lets a CHECK pass on NULL.
  Every memory change goes through `Brain` inside a run and writes a `raw_log` entry.
  Log data passes `store.check_log_data`; never widen it to carry bodies or credentials.
  Schema changes are new numbered migrations in `brain/db.py`, never edits to an applied one.
- Only `src/hugo/model/http.py` opens a connection to a model server, and every model call that answers something goes through `ModelClient.decide`.
  `ModelClient.warm` only has the server read a skill's own text early: it sends no input and its reply is thrown away (`docs/ask-speed.md`).
  A backend's `verify_local` must prove the model is a file on this machine before any request; a loopback URL is not enough, because Ollama serves `cloud` models from 127.0.0.1.
  Unit tests fake Ollama and llama-server below our code, at `http.client`, with `tests/fakes.py`, and must stay offline.
  `tests/integration/` calls the real servers and skips itself when a server or model is missing.
- Mail: only `src/hugo/mail/imap.py` talks to the mail server, through `GuardedIMAP`, whose `_command` runs `mail/policy.py` `check_command` on every command.
  Widening that allow-list beyond reads and UID MOVE into `Hugo/` folders breaks a hard rule.
  A runtime move happens only as a pending action the owner approved (`runtime/actions.py`), which the schema enforces; approving needs `allow_moves`.
  Tests use `tests/mail_fakes.py` `FakeImap`, which runs the same check, and never reach Yahoo.
  The model sees `triage/signals.py` `model_input` only, never a raw email; `mail/message.py` strips hidden content first.
  Lint autofixes have turned `\u` escapes into literal invisible characters twice: write them as raw-string regex escapes or `\N{NAME}`.
- Network: only `src/hugo/notify/discord.py` and `src/hugo/money/net.py` open HTTPS connections, and `src/hugo/voice/client.py` is the board's only connection to the voice service on 127.0.0.1.
  The board also nudges the worker after storing a question, through the `AF_UNIX` socket file `data/worker.wake` (`runtime/wake.py`), which carries no data and is never a network listener.
  `money/net.py` fetches prices and feeds from the hosts in its `ALLOWED_HOSTS`, sending only ticker symbols, and QuantStats is called only with pandas Series, so it never downloads.
- Notifications: `discord.py` is Hugo's Discord bot, making only the requests `notify/policy.py` `check_request` allows (post a message, add its own reaction, list who reacted, in one channel), with a message `policy.message` builds from counts; never send stored text, and unit tests fail on any real HTTPS connection or fetch (`tests/conftest.py`).
  A reaction only acknowledges or snoozes an outbox entry: the reaction code must never import approvals, mail, or the model (`tests/test_reactions.py` checks this).
- The board (`src/hugo/board/`) listens on 127.0.0.1, or a Tailscale address only with `[board] tailscale = true` (which also lets `tailscale serve` reach it by its `.ts.net` name); it escapes every stored value, needs the `.env` token and a CSRF token, and approves only through `runtime/actions.py`.
  Its CSP allows only its own `board.css`, `board.js`, vendored Geist font files (`static/fonts/`, listed in `server.py` `FONTS`), and `connect-src 'self'` and `media-src 'self'` for a call: never inline script or style, so draw with classes and inline SVG, and never a model call from the board (`tests/test_board.py` checks).
- Voice (`src/hugo/voice/`, `board/voice.py`, `docs/voice.md`): a call only asks, storing the transcript as an Ask Hugo question; it never approves, moves mail, or acts (`tests/test_voice.py` checks imports).
  Speech runs only in `hugo voice serve`, and only `voice/speech.py` imports the speech libraries; recordings stay in memory and are never logged; spoken replies are the screen's reply, checked or code-built (`voice/reply.py`), in the Settings voice the board names on each `/speak`.
  Model files, and every voice the owner may pick (`VOICES`: Piper voices, and Kokoro voices run with onnxruntime and Piper's own espeak-ng; licences checked on each model card), are pinned by SHA-256 in `voice/files.py` and downloaded by hand, never by Hugo; tests fake the libraries' objects with `tests/voice_fakes.py`.
  Every reply leaves at one level with a -1 dBFS true-peak ceiling (`speech.level`), and `board.js` lets go of the microphone before a reply plays, since an open one makes a phone play through call audio.
  Screenshots and tests use the made-up mailbox in `tests/board_world.py` (`uv run python -m tests.board_demo`), never real mail.
- Screen plans (`src/hugo/screens/`) answer Ask Hugo's free questions: the board stores the question (`questions`; an event and raw_log carry only its id) and the worker's `AskJob` plans it with `skills/screen-plan.md`, which sees the question only, checks it with `catalog.plan_problems`, fetches with the read-only `tools`, writes a first-person reply with `skills/screen-reply.md` that `planner.reply_problems` checks against what was fetched, and stores data that `render` draws under the reply; `screens/answer.py` is that one path, for the job and the eval alike.
  Small talk is answered by code before any plan (`screens/chat.py`), only when every word is small talk; Hugo speaks as "I", never "Hugo".
  Questions belong to `conversations`: Ask Hugo shows Hugo, the last two exchanges, and an answer's blocks on a card over Hugo, and History (`/ask?all=1`) shows the whole thread with New chat.
  A reply line shows only a stored reply, so nothing the model wrote appears before its checks pass.
  The card shows sooner: `questions.found` holds what code fetched while the reply is written, and never the model's words.
  `catalog`, `tools`, `render`, and `store` are the board's side and never import `hugo.model`; the skill's schema must equal `catalog.plan_schema()`.
  A question that leans on the last one (`screens/follow.py` `leans`, code) also shows the planner the owner's last one or two questions, never an answer; one that stands alone is planned alone.
  The skill loader keeps only numbered lines of a Steps section, so anything the model must read there, such as the catalog, is a numbered step.
  `hugo screens eval` measures the planner on `evals/screen-questions/` against a made-up world (`uv run python -m tests.board_demo --world DIR`), never the real `state.db`.
- Moving an application (`board/jobs.py`, `screens/jobmove.py`) is the owner's edit, through `jobsearch/store.py` `owner_edit` and `undo_stage`, from the Jobs page or from words typed to Ask Hugo.
  Code reads the words, in the board's typed `/ask` only: never in the worker, where a call's question would move one too, and never from an email's text.
- CareerOps (`src/hugo/careerops/`, `docs/careerops.md`) passes the owner's typed words, and nothing else of theirs, to their Claude Code chat in the cloud, and only `client.py` runs `claude`.
  Nothing but the owner's typing starts it: no email, timer, voice call, or model.
  Its answer is shown as Claude's and read by no model or job; only the last line's fixed fields, checked by `words.py`, reach the Jobs board, through `jobsearch/store.py` `report_job`, where the owner's own moves win.
  Tests fake `client._run` and never start `claude` (`tests/conftest.py`).
- Notes (`src/hugo/notes/`): the job only proposes, and only the owner keeps a line, which the schema enforces for lines from mail.
  An unedited email line is the sender's words, guarded by `provenance.py`; an owner's line or edit is not.
- Show me where (`src/hugo/point/`) points and never acts: add no code that clicks, types, or moves the mouse or the focus (`tests/test_point.py` checks); clicking lives in `src/hugo/act/` only.
  `policy.py` runs before a window is read and again before a picture; the picture and the control names never reach a file, a log, or a trace (`trace_input=False`).
  Its PowerShell scripts take whole numbers only.
  Try it on your own test window (a guest browser profile), never on the owner's screen.
- Do it for me (`src/hugo/act/`, approved by the owner on 2026-12-29) works through a task the owner typed on The Hub, and starts from nothing else: no email, timer, voice call, or model may start one.
  `act/policy.py` decides in code which programs are never used and which presses wait for the owner's yes; `job.py` lets the model type only words that are in the goal.
  It presses through Windows' accessibility interface on the control itself: never add code that moves the mouse, sends keys, or takes the focus (`tests/test_act.py` checks).
  A step planned ahead (`next` in `skills/act-step.md`) is a full round without the model: a new look, `_problems`, `needs_yes`, and the stop; never run a plan as one batch, and never press a switch from one.
  Never tell the model that a press changed nothing: it then presses the same button again and again.
  A window's plain text goes only to `skills/act-check.md`, of whose output code uses nothing but `answer` (done, not done, or cannot tell); never give the text, or `found`, to the step skill, the owner, or a log.
  All scripts of a task share one PowerShell (`point/windows.py` `Session`), so a script never uses `exit` and disposes the pictures it makes.
  A task that a dead worker left is ended, never run again.
  Typed to Ask Hugo, a task starts by its first verb (`wants_doing`, code, never the planner), or because it goes on with the task just before it in the chat (`goes_on`, code) or asks how it went (`asks_after`, code: a look that presses nothing), and its question's answer holds only the task's id (`Answer.task`).
  `act/view.py` hands the board pictures of the working window through `$XDG_RUNTIME_DIR`, which is memory: take one only of windows `_look` just allowed, and never put one in `data/`, a log, a trace, or a model call.
  Try it only on your own test windows, with a `Desk` whose `tops` returns nothing else.
- The worker reads `skills/*.md` fresh on each run but keeps its Python in memory, and the board reads `static/` live: after changing a skill together with code, restart the services at once.
  `code_last = true` in a skill puts the boundary code just before the input, so the server can reuse the unchanged start; check it with `scripts/experiments/hidden_orders.py` before using it on another skill.
- Hugo is user-agnostic: code, stored values, prompts, docs, tests, and `hugo.toml` say "the owner" or `owner`, never a person's name.
  The owner's name lives only in `state.db`'s `owner` table (`hugo setup`), and only text for people and skill `{owner}` placeholders show it.
  `src/hugo/legacy.py` holds the old stored names, for migration 4 and old eval runs; never add a name anywhere else.
- Never write the em dash character in any text.
  Long Markdown documents have one sentence per line.
- Commits and pull requests never carry agent attribution: no co-author line, no "Generated with" line, no session link.
  `.claude/settings.json` (`attribution`) turns them off for every Claude Code session in this repository; keep it that way.
  Open a pull request only when the owner asks for one.
- Committed eval reports and results in `docs/evals/` are history from before the restart.
  Never edit a results file.
  Stage 4 lives in `src/hugo/evals/`: `hugo eval` scores a set through `triage.pipeline.decide_email`, the same path as `hugo triage`, and never counts lesson firings or writes the message ledger.
- Eval sets: dev is `data/eval/`, test is the held-out `data/eval/test/`, each with its own runs and baseline (`--set`).
  Changes are tuned on dev and checked on test.
  The test set is never used to tune skills, prompts, examples, or code rules: report what it shows and let the owner decide, never change a skill because of it.
  Labels are always the owner's own judgement; never suggest, guess, or pre-fill one, and never show Hugo's answer for an email before the owner labels it.

## Maintaining this file

Keep this file for knowledge useful to almost every future agent session in this project.
Do not repeat what the codebase already shows; point to the authoritative file or command instead.
Prefer rewriting or pruning existing entries over appending new ones.
When updating this file, preserve this bar for all agents and keep entries concise.
