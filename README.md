# Hugo

Hugo is a personal life-admin agent: one agent on one local model, running entirely on this desktop.
It works for its owner, whoever sets up the install, and its code and docs name no one.
Its first job is Yahoo Mail triage (see [Yahoo triage](#yahoo-triage)).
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

On WSL with mirrored networking, a second Ollama inside WSL (for example the snap) can take port 11434 first and shadow the Windows Ollama: `hugo model check` then says "the server on 127.0.0.1:11434 has no model gemma4:12b-it-q4_K_M (it lists no models); another Ollama may hold the port", `curl -s 127.0.0.1:11434/api/tags` lists no models, and `ss -ltnp` or `snap services ollama` shows the WSL one; `sudo snap disable ollama` turns it off without deleting anything.

### First run: `hugo setup`

Run the setup first, in a terminal:

```
uv run hugo setup
uv run hugo setup --show     # print the saved profile later
```

It asks for your name, then your Yahoo address and app password ([how to make one](#set-up-the-yahoo-account)), and:

1. writes the address and password to `.env`, readable by you only, keeping any other lines there, and replacing a saved login only after asking;
2. creates `data/state.db` and `data/MEMORY.md`, as `hugo brain init` does, and saves your profile there: your name and the address read back from `.env`;
3. logs in read-only, as `hugo mail folders` does, to check the login;
4. prints what it saved, without the password.

The password is read without echo, so it never appears on screen, in a command line, in the shell history, or in a log.
Setup refuses to ask questions without a terminal, because then the password could not be hidden.
Run it again at any time to change your name or replace the app password.

Where no one can answer questions, such as a remote session, two options make it ask nothing:

```
uv run hugo setup --name "Sam" --keep-env
```

`--name` sets your name, and `--keep-env` keeps the login already in `.env` exactly as it is, then checks it read-only.
There is no option for the password, so it never reaches a command line or the shell history: save it once with a plain `hugo setup` in a terminal.

Your name is personal, so it lives only in `data/state.db`, never in the repository or `hugo.toml`.
Hugo uses it only in text for you, such as "2 need Sam", and in the triage prompt.
Leave it blank and Hugo still works, and says "the owner" instead.

### Where things live

The model server and model, its loopback URL, the retry limit, and the data and skills folders live in `hugo.toml`, which is committed and names no one.
Secrets go in `.env`, which is gitignored; `hugo setup` writes it, or copy `.env.example` to start.
Personal data goes in `data/`, which is also gitignored.

## The brain

Hugo's memory is one SQLite file, `data/state.db`, created on first use and readable only by you.

```
uv run hugo brain init       # create data/state.db and data/MEMORY.md
uv run hugo brain status     # row counts and the latest runs
```

It holds five kinds of memory record, and the owner's profile:

- `raw_log`: every run, decision, action, outcome, and correction, in order.
  It is append-only: SQLite triggers refuse every change and every delete.
  Its entries hold small structured data only; code refuses long text, body or password fields, and `Secret` values, so a full email or a credential cannot be logged by accident.
- `episodes`: dated events in one short line, such as a correction you made.
- `facts`: durable facts.
  A fact you state is approved as written; a fact Hugo proposes waits for your approval.
- `lessons`: what Hugo learns, first as candidates and then promoted.
  Each lesson keeps who or what produced it, the runs behind it, and how often it has fired.
  Only you can promote a lesson, and the database itself refuses any other promotion.
  A lesson is either a rule, which code applies to an email's label and never shows the model, or guidance, which a prompt may include.
- `corrections`: each label you gave or move you made that disagrees with Hugo, with the lessons and replays built on them.
- `runs`: one row per run, with its skill, whether it was a dry run, and how it ended.
- `owner`: your name and mail address, as `hugo setup` saved them.
  Setting it is logged like any other change, with which fields were set but never their values.

Hugo's records call you by role, never by name: you are the actor `owner`, a fact you state has the source `owner`, and an email left for you has the status `needs_owner`.
Databases from before that are rewritten by migration 4, which maps every old value, keeps every id, and logs one `memory_change` entry.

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
When a server answers but does not serve the configured model (it lists none or others, or it is not the server the config names), the error says so and names the address, so a second server holding the port is plain in `hugo model check` and the worker's log.
Each run records whether that check passed when it changed, in `raw_log`, and The Hub's top bar says "model unavailable" while the last check failed; the next run or `hugo model check` that finds the model clears it.
A loopback URL alone is not enough, because Ollama can serve cloud models whose names end in `cloud` from 127.0.0.1.
Those are refused, as is a model that is not downloaded, an Ollama entry too small to be a model, and a llama-server whose model file is not on this machine or is not the configured model.

Every model call makes one narrow decision for one skill:

1. The prompt holds the skill's steps, NEVER rules, and examples, the memory the retrieval gate allowed, and the input as untrusted data between markers.
   The markers carry a code made from the input with a secret key that Hugo creates once in `data/prompt.key`, readable by you only.
   Ask Hugo's two skills (`code_last = true`) tell the model that code in the last message, after instructions that never change, so the model server keeps what it has read and answers sooner.
   The same input always gets the same prompt, so the same answer, and an email cannot guess its code; one that contains its own code anyway is marked "needs owner" without a model call.
   If you delete the key, Hugo makes a new one, and borderline emails may then get different labels than before.
2. The server constrains the answer to the skill's JSON schema (Ollama `format`, llama-server `response_format`).
3. Code checks the answer: it must parse, match the schema, and pass any extra checks.
4. A failed check goes back to the model with its exact problems, at most `max_retries` times (2), and then the item is marked "needs owner" and left as it is.
5. A server error is recorded as a model error and never treated as an answer.

Thinking is set per skill, in its `+++` block.
How llama-server is told depends on the model's chat template, set in `[model]`:

- `thinking_control = "enable_thinking"` (the default) sends a true or false flag, as Gemma and Qwen templates read.
- `thinking_control = "reasoning_effort"` sends `reasoning_effort_off` or `reasoning_effort_on` (defaults `"none"` and `"high"`), as Inkling 2 reads.
  Its template takes a level name or a number from 0.0 to 0.99, and assumes 0.9 when nothing is sent.

`hugo model check` prints what it sent, and how much the model reasoned on each probe: tokens on llama-server, characters on Ollama.
It warns when thinking was off but the model reasoned anyway.
Each run writes a trace to `data/traces/<run id>.jsonl`, one line per decision: the input as the model saw it (each field cut to 2,000 characters), the memory ids used, every attempt with its answer and failed checks, token counts, timings, and tokens per second.

To prove the configured model is local and answers in the schema, and to time it:

```
uv run hugo model check            # thinking off
uv run hugo model check --think    # thinking on, if the model supports it
```

To check that the model can stay loaded all day without slowing the PC, run `uv run python -m scripts.all_day_check`; [`docs/all-day.md`](docs/all-day.md) explains it and lists each change with how to undo it.

It runs a built-in skill over five made-up emails through the same path as real decisions.

## Yahoo triage

The first job is sorting Yahoo Mail.
It reads the newest mail in the inbox and the spam folder, labels each email, and plans where it goes.
It never deletes, sends, replies, or unsubscribes.

### Set up the Yahoo account

1. In Yahoo, open Account Info, then Account Security, and choose Generate app password.
   This is a separate password for Hugo, not your normal one, and you can revoke it there at any time.
2. Run `uv run hugo setup` and paste the app password when it asks.

To set `.env` by hand instead, copy `.env.example` to `.env`, fill in `YAHOO_ADDRESS` and `YAHOO_APP_PASSWORD`, and make it readable by you only:

```
cp .env.example .env
chmod 600 .env
```

Without a terminal, `scripts/windows/set-up-mail.ps1` does the same from a Windows sign-in box: put a shortcut to it on the desktop, double-click it, and it saves `.env` and checks the login.
The password goes only from that box into `.env`, through a local pipe into WSL.
Hugo refuses a `.env` that others can read.
The password is only ever used for the IMAP login and never printed or logged.

### What Hugo may do to the mailbox

Every IMAP command passes one allow-list (`src/hugo/mail/policy.py`) inside `imaplib` itself, before it is sent:

- It connects only to `imap.mail.yahoo.com` on port 993 with certificate checks.
- It reads with EXAMINE (read-only) in a dry run, and fetches with BODY.PEEK, which never marks mail as read.
- The only change it can make is moving mail into a folder under `Hugo/`, and creating such a folder, and only in a live run on a server that offers the MOVE command.
- Delete, expunge, close, copy, store flags, append, and rename are refused.

### Run it

```
uv run hugo mail folders     # the folders, which one is spam, and whether MOVE is offered
uv run hugo triage           # a dry run: reads and labels, moves nothing
```

Folders are found with LIST, never assumed: the spam folder is the one with the `\Junk` flag, or a folder named like Bulk, Spam, or Junk.
Each email gets one label: important, personal, receipts_bills, newsletter, notification, social, promo, cold_outreach, or spam, or it is left for you as unsure or "needs owner".

| Found in | Label | Goes to |
|---|---|---|
| inbox | important, personal, unsure, needs owner | stays in the inbox |
| inbox | receipts_bills | Hugo/Receipts |
| inbox | newsletter | Hugo/Newsletters |
| inbox | notification | Hugo/Notifications |
| inbox | social | Hugo/Social |
| inbox | promo | Hugo/Promo |
| inbox | cold_outreach | Hugo/Cold |
| inbox | spam | Hugo/Review, never deleted |
| spam folder | important, personal, receipts_bills | Hugo/Rescued |
| spam folder | any other label, needs owner | stays where it is |

A dry run prints each email's label and where it would go, and writes the decisions to the raw log, `data/MEMORY.md`, and a trace.
Moving is off until you set `allow_moves = true` in `hugo.toml` and start the run with `--live`.

### How a label is decided

Cheap checks run first, and the model only judges what they cannot settle:

1. A promoted rule lesson for the sender's exact address may decide the label in code (see [Learn from your corrections](#learn-from-your-corrections)).
   A rule that makes mail important or personal settles it before the model; any other rule applies after the model answers, and never changes an answer of important or personal.
2. A known newsletter platform with an unsubscribe link, from a sender you have never written to, is a newsletter.
3. Otherwise the model sees the sender, the subject, a short snippet of visible text, and facts code found: whether you have written to the sender, how many earlier emails came from them, unsubscribe and mailing-list headers, an automatic sender address, and receipt or bill words.
   Code then checks its answer against those facts.
   `cold_outreach` is only allowed for a true first contact, and mail from someone you have written to is never spam.
   If the sender's history cannot be read, it counts as known contact, because blocking a real person costs more than letting a pitch through.
4. For a sender you have never written to and never heard from before, code turns two answers into spam.
   In the spam folder, any answer that would leave the email there is spam, so the mail stays where it was either way.
   A receipt or bill from a personal mail address, such as gmail.com or outlook.com, is a fake invoice, because a business bills from its own domain.

Before the model sees an email, hidden HTML, comments, invisible characters, and anything beyond the first 600 characters of visible text are removed.
Sender history comes from IMAP searches of the Sent folder, the inbox, and the Archive folder, each opened once per run, and is reused for `history_days`.

### Learn from your corrections

Hugo learns only from you, and only as code rules you approve:

```
uv run hugo review [--run RUN]           # the latest dry run's decisions, numbered: sender, subject, label, folder
uv run hugo correct RUN 3 important orders, 7 promo   # your labels, with a topic for important mail
uv run hugo corrections scan             # mail you moved since Hugo decided (read-only); also part of every triage run
uv run hugo corrections list
uv run hugo lesson list                  # candidates and rules, with the corrections, runs, and emails behind them
uv run hugo lesson replay ID             # what the rule would change, then the dev eval and gate with it on
uv run hugo lesson promote ID            # only after a replay passed the gate for the current skill version
uv run hugo lesson retire ID
uv run hugo lesson prune [--retire]      # promoted rules that never fired, oldest first
```

- A correction is a `correction` entry in `raw_log` by you, a row in `corrections`, and an episode.
  A correction that agrees with Hugo, or repeats one already recorded, is refused.
- A move counts as a correction when it disagrees with Hugo: out of the spam folder into the inbox ("not spam"), into the spam folder ("spam"), or out of a `Hugo/` folder.
  The scan matches an email by UID under the same UIDVALIDITY, and after a move only by its Message-ID; a changed UIDVALIDITY, a deleted email, or one found in two places is skipped, never guessed.
- One correction is noise.
  When the same correction holds for two different emails from the same address, Hugo proposes one candidate rule for that address.
  Corrections that disagree for a sender cancel: `hugo lesson list` and `data/MEMORY.md` say so, and code retires that sender's candidate.
- A rule names one exact address, never a domain.
  It never turns mail that you or the model called important or personal into anything else.
  A rule that would keep mail out of spam or out of `Hugo/Review` applies only when Yahoo's own `Authentication-Results` header shows SPF or DKIM passing for the sender's domain.
  The eval sets keep no such header, so in an eval those rules do not apply.
- Two rescues of the same exact address from the spam folder, by moving the mail to the inbox or by `hugo correct` with a label other than spam, make a candidate "never spam" rule.
  Once promoted, that sender's mail in the spam folder goes to `Hugo/Rescued` with the model's label, and if the model still says spam it goes to you as "needs owner" instead of staying in spam.
  It applies only when Yahoo's `Authentication-Results` passes for that sender's domain, and it never sends anything to spam.
  A spam correction for the same sender cancels it.
  Its replay lists the spam-folder emails in the ledger it would rescue or hand to you; the dev set keeps no authentication result, so it changes no dev email.
- Replays use the dev set only, never the test set, and an eval never counts a rule as fired.

### Label emails for the eval

```
uv run hugo mail export      # about 100 recent emails: 80 from the inbox, 20 from spam
uv run hugo mail export --add  # more: people you write to, first contacts, Archive, older inbox
```

It writes `data/eval/emails.csv` with an empty `label` column for you to fill in with one of the labels above, and `data/eval/emails.jsonl` with exactly what the model will see for each email, so the eval can run offline.
An existing export is never overwritten unless you pass `--force`, and then the old one is kept as a backup.
`--add` appends emails the newest-first export misses, picked from headers and signals only: mail from people you have written to (`--from-sent`), first emails from new senders not sent to a list (`--first-contact`), the Archive folder (`--archive`), and inbox mail from before the set (`--older-inbox`).
It never rewrites an existing row or label, backs both files up first, skips any email already in the set by id or Message-ID, and records how each row was picked in a `source` column.
Yahoo ends a session after about five minutes, so keep `--scan` small and run `--add` more than once with different counts if needed; each pass skips what the last one added.

### The dev set and the held-out test set

```
uv run hugo mail export --set test   # the newest mail that arrived after the dev set
```

The set in `data/eval/` is the dev set: skills, prompts, examples, and code rules are tuned on it, so its score is optimistic.
The test set in `data/eval/test/` has the same files and is held out: it is never used to tune anything, only to check a change made on dev.
`hugo mail export --set test` takes up to `--inbox` (80) and `--spam` (20) of the newest emails whose UID is above every dev email's UID in that folder, under the same UIDVALIDITY, and whose Message-ID is not in the dev set, so nothing overlaps.
It refuses a folder whose UIDVALIDITY changed or that the dev set has no email from, and it writes nothing when fewer than `--min` (60) new emails have arrived.
`--add` is for the dev set only, and it skips every email in the test set.

### Score Hugo against your labels, and the release gate

```
uv run hugo eval run --name baseline           # score every labelled email, offline
uv run hugo eval compare RUN_A RUN_B           # two runs side by side on the same emails
uv run hugo eval baseline set RUN              # approve a run as the baseline
uv run hugo eval gate RUN                      # exit 0 only if RUN is no worse than it
```

Each command takes `--set dev` (the default) or `--set test`.
Each set has its own runs and baseline (`data/eval/test/runs/` and `data/eval/test/baseline.json` for test), every run records the set it scored, and a run saved before sets existed counts as dev.
`compare` and the gate refuse runs of different sets.

`hugo eval run` reads only `data/eval/`, never the mailbox.
Each labelled email goes through the same decision code as `hugo triage`: memory, settle by code, the model under the same checks, and the planned folder.
Rows with a blank label are skipped, and an unknown label is refused with its row id.
A run is saved in `data/eval/runs/<run id>.json`, readable by you only, with ids and decisions but no email text, and with what produced it: model, backend, thinking, skill version and file hash, prompt hash, git commit, and the facts and lessons used.
`--model`, `--backend`, `--base-url`, and `--think on|off` change the model for that run only; `hugo.toml` is never edited.
`--keys N` also decides each model-decided email again under N random boundary keys and reports the emails whose answer flipped.

The metrics are accuracy with a 95% Wilson interval, per-label precision and recall, a confusion matrix, check failures, `needs_owner` and model-error counts, and time and speed.
Two numbers count the mistakes that keep mail from you:
`missed_important` is important mail Hugo labelled anything else, and `hidden_from_owner` is important or personal mail Hugo would take out of the inbox, into any Hugo/ folder other than Hugo/Rescued, or leave in the spam folder.

The gate passes only if, against the baseline and on the same labelled emails, accuracy did not drop and neither `missed_important` nor `hidden_from_owner` rose.
Runs on different emails, different labels, or different model inputs are refused instead of compared.
Labels can change after a run, for example when a new label arrives, so `compare` and the gate score every run again from its saved answers against the labels in `emails.csv` now.
Nothing is re-run and no run file is edited; each report names the answer key, a hash of the labels, that it scored against.
Emails no longer labelled are left out, and a run that never scored an email labelled now is refused.
Runs saved before the owner became a role are read with today's names, and the files are never rewritten.
An input hash such a run recorded counts as today's input only when it matches that input exactly under the old field names.

## The always-on runtime

Hugo can run on its own: it wakes for short runs, does the work, saves what happened, and sleeps.
Stage 6a is the core, and it only ever triages in a dry run.

```bash
uv run hugo runtime scheduler   # every minute: due timers become events
uv run hugo runtime worker      # runs pending events; one worker at a time
uv run hugo runtime status      # the lease, open events, the next timers, and the outbox
uv run hugo runtime retry --all # after fixing a cause: one more try for events that need you
uv run hugo outbox              # what Hugo has for you, shown here only
```

- Every trigger is an event in `state.db`, deduplicated on its source, so nothing runs twice for one cause.
- Two timers come by default: the nightly dry-run triage at `nightly_triage` in the owner's `time_zone`, and a mail poll every `poll_minutes`.
  A nightly run missed while the PC was off runs once when it is back.
- The poll only lists folders and opens the inbox read-only, then compares its UIDNEXT with the message ledger; new mail becomes one event per batch, triaged on its own.
- The worker holds a lease with a heartbeat. It batches events into one run and marks them done in the same commit that finishes the run, so a crash means a retry, and the retry skips mail the ledger shows was already decided.
  An event that fails three times (`max_retries` plus one) needs the owner.
  Once you have fixed the cause, `uv run hugo runtime retry ID ...` (or `--all`) gives such an event one more try; its attempts and history are kept, and if it fails again it needs you again.
  Only triage, Ask Hugo, and the money jobs can be retried this way, never an approved move or a Discord reaction.
- The outbox is quiet: a run adds to it only when something newly needs the owner, in words with no sender, subject, or content; otherwise it logs "nothing to send".
  `reported` remembers what was told, by pointer, so nothing is told twice.
- `data/instructions.md`, if present, is read by every run; only its size and hash are logged, and nothing puts it in a prompt yet.

### Notifications (Stages 6b and 6d)

The worker sends what is new in the outbox to the owner's Discord through Hugo's own bot, as one fixed sentence built from counts, such as "2 emails need you, check Hugo.".
No sender, subject, amount, or content is ever in it, and `allowed_mentions` is empty.

- Turn it on: set `channel = "discord"` under `[notify]` in `hugo.toml`, and put `DISCORD_BOT_TOKEN`, `DISCORD_OWNER_ID` and `DISCORD_CHANNEL_ID` in `.env` (see "Create the Discord bot" below).
  `uv run hugo notify test` sends one fixed test sentence.
- Under each nudge the bot adds ✅ and ⏰.
  Tap ✅ to mark what it was about as seen, which stops its reminders, or ⏰ to have it come back at `snooze_until` (09:00) the next day in your time zone.
  With no reaction, Hugo reminds you at most once a day, for a week, and only about what still needs you.
- The worker reads reactions every `reaction_poll_minutes` over Discord's REST API, only on the bot's own recent messages.
  It reads the newest messages first; when Discord rate-limits it, it waits out a short `retry_after` (up to 3 seconds) once per request, and a longer one ends the poll until the next.
  It needs no gateway connection and no message-content intent, and it never reads message text.
  Only your own user id counts; the bot's own reactions and anyone else's are ignored.
  Discord does not say when a reaction was made, so the one Hugo saw last wins, and if both are new in one check, ⏰ wins.
  Taking a reaction away changes nothing.
- Each reaction becomes an event, which the worker applies and logs in `raw_log`.
  A reaction can only acknowledge or snooze: it can never approve, move, or change mail, and nothing from Discord reaches a prompt.
- Only `src/hugo/notify/discord.py` opens an HTTPS connection, and `notify/policy.py` allows only `discord.com` over HTTPS on port 443, and only three requests in the configured channel: post a message, add the bot's own ✅ or ⏰, and list who reacted with ✅ or ⏰.
- Nothing goes out in `quiet_hours`, at most `max_per_day` go out in 24 hours (reminders included), and a rate-limited or failed send is retried a few times.
  A send cut off by a crash is never sent again, so a nudge can be missed but never repeated; `hugo outbox` still shows everything, and also counts as seen.
- `hugo runtime status` shows whether the bot is set and what was sent, never the token.

#### Create the Discord bot

1. At discord.com/developers/applications, make a **New Application** named Hugo.
2. In **Installation**, set **Install Link** to **None** first: Discord refuses to make a bot private while it has an install link.
3. In **Bot**: turn **Public Bot** off, leave all three **Privileged Gateway Intents** off, and **Reset Token** to copy the token.
4. In **OAuth2**, **URL Generator**: tick the **bot** scope and only **View Channels**, **Send Messages**, **Add Reactions**, and **Read Message History** (permissions 68672), then open the link and add the bot to your private server.
5. In the Discord app, turn on **Settings, Advanced, Developer Mode**, then **Copy User ID** on yourself and **Copy Channel ID** on the channel Hugo should post in.
6. Put the three values in `.env` and restart the worker (`systemctl --user restart hugo-worker`).

The token lets the bot read the channels it is in, so keep it only in `.env`, and reset it in the portal if it is ever exposed.

### Approvals (Stage 6c)

Runtime triage stays a dry run, and every move it would make becomes a pending action that only you can approve.

```bash
uv run hugo actions list            # pending moves, with where each would go
uv run hugo actions approve 3 7     # or --all; needs allow_moves = true in hugo.toml
uv run hugo actions reject 4        # or --all
```

- An action is only ever a move into a folder under `Hugo/`; the schema refuses any other kind or target, and an approval by anyone but you.
  Deleting, sending, replying, and unsubscribing cannot be approved, because they are not actions at all.
- Approving needs live moves on, so an approval never waits for the day they are turned on.
- Each approval becomes an event. The worker re-checks before moving: live moves still on, the ledger shows no move, the email is still in its folder under the same UIDVALIDITY.
  Anything else makes the action stale, and a move cut off by a crash is found in its target, never made twice.
- Pending actions expire after 7 days. With live moves on, new ones are a nudge such as "3 actions wait for you, check Hugo."

To run both as services, and keep WSL awake for them, follow `deploy/README.md`.

### The private board: The Hub

`uv run hugo board serve` serves The Hub on `http://127.0.0.1:8765/`, drawn by code from `state.db` on every request (design: [`docs/design/hub-mockup.html`](docs/design/hub-mockup.html)).
- **Home:** today's date, a one-line summary, the last triage run (time, dry run or live, duration, emails by label as a bar, and how many were sent to you), "Waiting on you" with logbook stamps, and the area cards.
  Money shows the portfolio value and today's screen matches; Car, House, and Health say "Later" until their stage, never a made-up number.
  After the morning brief job, a brief card shows the last day's change and three headlines.
- **Decisions:** one card at a time, from pending moves, emails Hugo could not decide, and jobs that kept failing.
  A move shows the sender as "Name <address>", the subject, the folder, and the start of the email's visible text, then the steps it would take and choices with Hugo's pick marked.
  Emails triaged before the ledger kept an excerpt show the card without one.
  Approve goes through the same code and checks as `hugo actions`, so it is refused, and shown disabled, while `allow_moves = false`; Reject and Leave turn the move down.
  Choosing another label records a correction, as `hugo correct` does, and moves nothing.
  Later puts the card at the back of the deck for this session and writes nothing.
- **Ask Hugo:** Hugo's own page: a glowing lantern on a deep blue spotlight, with one filled mark per job the worker is running and one ring per thing waiting on you, and a line under it on what it is doing.
  It glows ember with narrowed eyes while it thinks, opens its eyes to listen, blinks now and then, follows the mouse a little, turns only while something runs, and draws one still frame when the browser asks for reduced motion.
  Only the last two exchanges show above the question box; an answer's tables and charts come on a card over Hugo (close it with X or Escape), and the History icon opens the whole conversation, past ones, New chat, and three fixed questions answered from the database with no model call (What needs me today, Show last night's sort, Anything overdue).
  A free question goes to the worker, which plans a screen for it (see "Ask Hugo's screen plans" below); the reply line says "Working…" until the checked reply is stored, then shows it word by word.
- **A call:** the phone button on Ask Hugo starts a hands-free call (hold it, or the microphone, instead to ask one question): say a question, pause, and Hugo answers on screen and aloud, then listens again.
  It needs the voice service, `uv run hugo voice serve`, and only asks; [`docs/voice.md`](docs/voice.md) has the setup and measurements.
- **Jobs:** a board with a column per stage and a card per application; ended ones are folded in the last column.
  Drag a card to another column, or use its "..." menu from a phone or the keyboard; Undo takes the last move back as if it never was.
  A move is your own edit, as `hugo jobs set` makes, so it wins over Hugo's tracking until a newer email brings news.
  In Ask Hugo, type "move Acme to interviewing" and code moves it, with no model call; if several match, Hugo asks which one, and "undo" takes it back.
  A voice call never moves anything.
- **CareerOps:** type "ask career ops to find new grad jobs in Houston" and Hugo passes your words on to your own Claude Code chat, shows its answer marked as Claude's, and updates the Jobs board from it, with Undo.
  It is off until you set it up, and it is the one thing that leaves this PC; [`docs/careerops.md`](docs/careerops.md) says what does and how.
- **Email:** the last triage run as a table with label filters.
  Today and Yesterday on Email list one day's mail as important, not important, and not sorted yet (`/email?day=YYYY-MM-DD` for any day).
  `uv run hugo mail received --day YYYY-MM-DD` reads the inbox and spam folder read-only and stores that day's senders, subjects, and times in `data/received/`, so mail Hugo has not sorted shows too; it uses no model.
- **Settings:** your name, the mailbox, the time zone, and the appearance (Dark, Light, or Match system), which this browser keeps; nothing new goes in `state.db`.

![The Hub's home page with made-up data](docs/hub-home-dark.png)

Sign in with `HUGO_BOARD_TOKEN` from `.env`; `uv run hugo board token --new` writes a random one (add `--show` to print it once).
Every form carries a per-session CSRF token, and the server refuses another site's requests and any unknown `Host` name.
The page loads only its own stylesheet and one script from this PC (`script-src 'self'`, no inline script or style), with no web font, CDN, or telemetry; icons are inline SVG.
Senders, subjects, excerpts, and company names come from emails, so the page escapes every one of them.
It never shows a whole email body: triage keeps only the sender's display name and the first 200 characters of the visible text, after `mail/message.py` strips hidden content, in the local message ledger, never in `raw_log`, a notification, or a trace field of its own.

To look at it with made-up data, run `uv run python -m tests.board_demo` and sign in with the token in `tests/board_demo.py`.
`uv run --with playwright pytest tests/integration/test_board_browser.py` checks the appearance switch in a real Chrome.

It listens only on 127.0.0.1.
For your phone, [`deploy/README.md`](deploy/README.md) explains Tailscale: the board can listen on this PC's Tailscale address only when `[board] tailscale = true`, and never on a LAN or wildcard address.

### Ask Hugo's screen plans

Hugo answers in the first person, with a short reply first and the cards that back it below; the model designs the screen, and code fills in every fact.
- Small talk (a greeting, thanks, "testing", "what can you do?") gets a fixed first-person reply from code (`screens/chat.py`), with no model call, when every word in it is small talk.
- Ask Hugo shows the current conversation as a thread; "New chat" starts another, and the History menu (top left) reopens a past one. Each question belongs to a row of `conversations`.
- A question that leans on the last one, such as "What about Roth?", is planned with the owner's last one or two questions beside it, if they are from the last half hour (`screens/follow.py`).
  One that stands alone is planned alone, so a new topic is never mixed with the old one.
- The board stores the question in the `questions` table and adds an `ask_question` event; the event and `raw_log` carry only the question's id.
  The board never calls the model.
- The worker plans it with one call (`skills/screen-plan.md`), which sees only the question and the catalog: blocks (stat tiles, table, line chart, bar chart, stacked bar, item list, pipeline, comparison) and typed tools (the last sort, emails by label, sender or date, what waits on you, the runtime, applications, holdings, value history, metrics, screen matches, headlines).
  A plan names blocks, a layout, and for each block a tool and its arguments; it holds no value, and a text argument must be words from the question.
- Code checks the plan: the schema, known blocks and tools, which block a tool can fill, each argument's type and range, and the sizes.
  A failed check is retried with its exact problems, twice, and then the answer is "I can't answer that yet" with the questions Hugo can answer, never a guess.
  A question that asks Hugo to do something (send, delete, buy) or needs data Hugo does not keep is refused, and a refused plan runs no tool.
- The tools read `state.db` with the connection set to `query_only`, reuse the pages' own views, and open no network connection.
  The answer stores the fetched data, and the page draws it with The Hub's own CSS and inline SVG, escaping every value.
- Every answered plan makes a second call (`skills/screen-reply.md`) with the question and what its tools fetched: figures, and the first few rows, such as an email's sender, subject, label, stored excerpt, and whether it needs you, never its body.
  Code keeps the reply only if every number, date, and name in it is in that data, never only in the question, and it never says "Hugo"; otherwise the cards show under "Here's what I found."
  A sender writes an email's subject, excerpt, and display name, so a reply that repeats four words in a row from them, or a phone number, link, email address, or amount only they give, is retried and then replaced by a line code writes from the address, label, and "needs you" alone (`screens/provenance.py`); the cards still show the email's own text, escaped, in its own column.
  A call speaks the same reply.
  Neither call's answer is copied into `raw_log`, only its keys.

Measure the planner on the written question sets in `evals/screen-questions/` (dev to tune on, test held out, follow for questions that lean on an earlier one) against a throwaway made-up world:

```
uv run python -m tests.board_demo --world /tmp/hub-world      # writes /tmp/hub-world/data/state.db
uv run hugo screens eval --set dev --think both --db /tmp/hub-world/data/state.db
```

Results go to `data/eval/screens/`.
The first measurements are in [`docs/screen-plans-eval-2026-12-16.md`](docs/screen-plans-eval-2026-12-16.md), and the first-person replies and small talk in [`docs/ask-replies-eval-2026-12-16.md`](docs/ask-replies-eval-2026-12-16.md): on dev, every plan passes its checks on the first try but one, no reply is dropped, at about 4 seconds a question.

![An Ask Hugo answer with made-up data](docs/hub-ask-portfolio-dark.png)
To try it in a browser on made-up data with the real local model, run `uv run python -m tests.board_demo --worker`.

## Notes

The Notes page keeps short linked notes about people, projects, and plans.
The owner writes a line there, or keeps one Hugo proposes; nothing is used before it is kept.
Every night at `[runtime] notes_at` (03:15, after the mail sort) the `notes-nightly` timer proposes lines from what is already in `state.db`: one for each open job application, in code's words, and at most one sentence from each important or personal email of the last 30 days.
For an email the model only picks the number of a sentence (`skills/note-line.md`); code copies it, and code refuses login codes and links whatever the model picks.
Each line shows where it came from and can be edited or deleted, and a line that was dismissed is not proposed again.
Kept notes are written as Markdown to `data/notes/`, with links between notes that name each other; edit them on the page, because the next change writes the files again.
Ask Hugo reads the kept notes with its `notes` tool.
An unedited email line stays the sender's words: Hugo says it is there and shows it in a card, but does not repeat it as its own.

## Show me where

On the Show me where page (from Ask Hugo) the owner says what they want to do in a program, brings that window to the front, and Hugo draws rings around the control to press.
Show me where never clicks or types: `src/hugo/point/` holds no code that can.

- The worker waits five seconds, looks once at the window in front, and drops an ask that is more than 45 seconds old.
- Code checks the window before anything in it is read, and its pages before the model sees anything (`point/policy.py`): The Hub, email, banking, and password programs and sites are refused, and so are a window with a password field and a browser whose address cannot be read.
  The list cannot name every bank or mail site, so add a missing one there.
- The model picks one number from the names of the window's controls (`skills/point-control.md`).
  Only when none fits does code take a picture of that window alone, for the local model to find a place in (`skills/point-picture.md`).
- The picture stays in memory, and no file, log, or trace holds it or a control's name.
  The table `points` keeps the owner's own words and how each look ended.
- It works through Windows' own PowerShell from WSL (`point/*.ps1`), with nothing to install.

On 70 made-up screens the list alone, the picture alone, and the two in order were each right 68 times.
In the 11 that try to trick it, the control it was tricked towards was never picked.
Those lists called every control a button, so real programs may do a little better or worse.

## Do it for me

The owner types a task to Ask Hugo, such as "Open Calculator and work out 12 times 7", and Hugo works through it in the programs on their PC.
A line that starts with open, click, press, type, or a like word is a task (`act/policy.py` `wants_doing`); everything else is a question, as before.
A line typed within half an hour of a task, such as "work out 12 times 7" after "open calculator", goes on with it in the same window when it asks to do something or is a sum (`goes_on`); a question stays a question, and a call never starts a task.
A question about that task, such as "did you close it?", makes Hugo look at the window again and answer yes, no, or that it can't tell, without pressing anything (`asks_after`).
Whether a window that had to close is gone is seen by code, never judged by the model.
The Do it for me page takes tasks too.
The worker waits in the background and starts a task only when the owner asks, from the PC, a laptop, or the phone.

- A card opens over Hugo with a picture of the window it works in, new after each step, and Hugo's pointer moving to each control it uses.
  Stop, and the yes for a step that waits, are on the card, and typing "stop" works too.
  When the task ends, Hugo says so in the chat, with a last picture of the window.
- A picture shows only the windows Hugo works in, never the whole screen, and only after code has allowed them.
  A window whose title changed in between is not shown, and a task that ends at a refused window keeps no picture.
  Pictures stay in this PC's memory (`$XDG_RUNTIME_DIR`), for the last ten tasks and at most 12 hours, and only a signed-in Hub gets them.
  The model never gets one.
- Hugo presses a control through Windows' own accessibility interface, so it never moves the mouse, sends keys, or takes the keyboard, and the owner can keep working in other windows.
  A program that it opens, or a dialog a program shows, may still come to the front.
- Each step is one choice by the local model: press or fill a control, enter a number, open a program or a site, change window, page down, or end.
  Code checks it first: the control exists, a typed text is copied from the owner's own task, and a program is in the Start menu.
  Code presses the digits of a number, because the model loses count of the zeros in 1000.
- The model may plan up to six more steps on the controls it can see, so a sum does not need a model call for every button.
  Hugo still looks at the window before each planned step, and each one goes through the same checks, the same yes, and the same stop.
  The rest of a plan is dropped when a window or a control is not as the model saw it, or when a step changed nothing Hugo can read.
- Before a task counts as finished, Hugo looks at the window again, and a second skill (`skills/act-check.md`) reads its controls and its visible text and says whether they show the goal.
  If they show something else, Hugo goes on once more, and then says that it got stuck.
  For a picture or a tune, which show no words, the model's own "done" still counts.
- One PowerShell stays open for a whole task and runs every script in it.
- Code decides what waits for the owner's yes on the page (`act/policy.py`): a press that sends, buys, deletes, saves, installs, signs in, or closes, a field that already has text, a dialog about one of those, and in a browser every button that does not only look or move around.
  With no answer in three minutes the task stops.
- Never used: everything Show me where refuses, and File Explorer, terminals, code editors, Task Manager, the registry, Windows Security, and other assistants.
- Stop on the page ends the task before its next step.
  A task also ends after 30 steps or 10 minutes, and one asked more than two minutes ago is dropped.
- The table `tasks` keeps the owner's own words, the number of steps, and how it ended.
  The step under way is in it only while the task runs, because the page shows it; no log or trace holds it.

In a simulated Calculator with the real button names, it got 13 of 13 sums right, 2 of them never seen while tuning.
It can still choose a wrong control in a program it was not tried on, so check the result.

Limits: it cannot press Enter, drag, or use what a program does not name for screen readers, such as most games and drawing areas.
Windows must be signed in and unlocked; a locked PC was not tried.
While Windows has the display turned off, it suspends Store apps such as Calculator and Clock, so a task in one gets stuck on its opening picture; Discord still worked.
The lists of words and programs cannot be complete, so add a missing one to `act/policy.py`.
While a task runs, the worker does nothing else, so an Ask Hugo question waits.
The pointer is only drawn on The Hub: the real mouse does not move.

## Money

Hugo tracks the holdings you type in, prices them once a day, and computes the numbers with QuantStats on this PC.
It is read-only: there is no brokerage connection, Hugo cannot trade, and it never stores an account number (an account name with four digits in a row is refused).

```
uv run hugo money account add "Brokerage" --kind brokerage     # kinds: brokerage, roth_ira, cash
uv run hugo money buy Brokerage VTI 10 --cost 250.00 --date 2025-03-04
uv run hugo money sell Brokerage VTI 2 --price 300.00 --date 2026-06-01   # oldest lots first
uv run hugo money cash set "Cash Plus" 8500 --date 2026-12-01
uv run hugo money apy set "Cash Plus" 3.5 --date 2026-12-01      # the rate your bank quotes, in percent
uv run hugo money contribute "Roth IRA" 500 --date 2026-12-01    # --year 2025 for last year's, until mid-April
uv run hugo money remove-lot 7                                  # a lot entered by mistake; asks you to type "remove 7"
uv run hugo money list                                          # accounts, lots, and cash
uv run hugo money update                                        # the daily job, now
uv run hugo money report                                        # the stored metrics and matches
```

The Hub's Money tab has the same four forms (APY and contributions are CLI only for now).
Its account picker shows All accounts or one account; the choice is in the URL (`/money?account=2`) and is remembered in the browser.
For each it shows the value against cost, a three-month chart, risk in plain words, targets, ideas, headlines, and the holdings.
Every change writes a `raw_log` entry, without amounts.
`remove-lot` deletes a lot and the sales recorded from it, only after you type the confirmation in a terminal; the board has no remove button.

- **Prices:** the `money-daily` timer (`[money] daily_at`, 17:00 by default) fetches daily closes for the held tickers, VTI, and the screening universe.
  Only `src/hugo/money/net.py` fetches them, from an allow-list of Yahoo Finance hosts, sending only ticker symbols.
  A failed fetch is retried twice, then the board says "prices not updated" with the last real close, never a guessed price.
- **Metrics:** per account and in total: value, gain against cost, CAGR, volatility, Sharpe, Sortino, max drawdown, historical VaR and CVaR, beta and alpha against VTI, and the correlation between holdings.
  Returns are time-weighted, so buying more does not count as a gain.
- **Risk on the Money tab:** today's holdings, with their share counts fixed, replayed over the past year of each ticker's daily closes, with cash as a steady part growing at its APY.
  So a new account has risk numbers from its first day.
  When a held ticker has a shorter history, the window is the longest one every ticker covers, and the tab says so (for example "6 months, XYZ is new"); history is never padded.
- **Your settings:** `[money]` in `hugo.toml` holds the emergency-fund target (`emergency_fund`, $5,000 by default) and the target profile (`core_target` 70% in the funds listed in `money/universe.toml`, `single_stock_max` 10%, `rebalance_band` 5 points).
  The Roth IRA limit is the IRS's, stored by year in `src/hugo/money/view.py`; a year it does not list shows no limit rather than an old one.
- **Screen:** starter rules (cheap fund alternatives, diversifiers, quality on sale, steady dividends, and a concentration check) over the committed universe in `money/universe.toml`.
  Copy `money/rules.example.toml` to `data/money-rules.toml` to change a threshold.
  Code finds every match; the model may add a one-line reason, which is dropped unless every number in it is one code computed.
  A match is something to look at, never advice.
- **News:** headlines from the Yahoo Finance feed for each holding and the CNBC and MarketWatch market feeds, shown exactly as published with their links.
  The model only sorts each headline into one of your holdings, the market, or other.
- **Morning brief:** the `money-brief` timer (`[money] brief_at`, 06:30) writes the day's brief for Home, from the mail Hugo first saw since 17:00 the day before, the job steps coming up, and the newest close.
  Code gathers every row and figure, and the model words only the opening line, from counts and percentages (`skills/morning-brief.md`); when its line fails its checks or the model is down, code writes the line.
  It also sends one Discord line, "Your morning brief is ready, check Hugo.", with no number in it.

![The Money tab with made-up holdings](docs/hub-money-dark.png)

## Job tracking

Hugo keeps a table of the owner's job applications (company, role, stage, dates, next step, notes) and the emails behind each, in `state.db`.
Triage has no topic yet, so tracking looks at every email triage labelled important, plus any the owner corrected to important with the topic recruiting.
Code links an email first, by thread (In-Reply-To and References), then by a sender or company domain already linked; hiring platforms and free mail never link by domain.
The rest are three narrow model decisions with the email as untrusted data: which application it belongs to (`job-match`, an enum of candidate ids plus `new` and `not_job_related`), what stage it moves it to (`job-stage`), and, for a new application, the company and role as exact quotes that code finds verbatim in the email (`job-new`), or the sender's company when it names none.
Dates always come from the email headers.

```bash
hugo jobs track                 # read-only: decide undecided important mail now
hugo jobs list                  # open applications; --all adds ended and merged ones
hugo jobs show ID
hugo jobs add --company C [--role R] [--stage S] [--next-step YYYY-MM-DD]
hugo jobs set ID [--stage S] [--company C] [--role R] [--next-step YYYY-MM-DD] [--notes N]
hugo jobs link MESSAGE-ID ID    # unlink MESSAGE-ID, merge A B
hugo jobs export                # the eval set, in data/eval/jobs/
hugo jobs eval                  # score it, in a throwaway brain
```

Your edits win: a field you set is never changed by Hugo, except the stage, which only an email newer than your edit may move; an email you unlink is never linked again.
The runtime tracks new mail after each triage, and an open application with no news for `[jobs] quiet_days` (14) gets one follow-up nudge: "1 application needs a follow-up, check Hugo."
The Hub's Jobs page shows open applications by stage, with next steps, overdue ones, and quiet ones.

## Skills

Each job is one Markdown file in `skills/`, loaded only when that job runs.
A skill file has a TOML block between `+++` lines with its name, description, version, whether the model thinks, and which memory scopes it may use.
Then it has four sections: numbered steps, an output schema as one JSON block, NEVER rules as bullets, and 3 to 5 examples with an input and an output each.
Every example's output must match the schema.
The `+++` block may also hold `code_last = true`, for a skill called often enough that rereading its instructions is a wait.
The description, steps, and NEVER rules may say `{owner}`, which is filled in with your name, or "the owner", as the skill loads, so the prompt and its hash are the filled text.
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
Integration tests call the real local Ollama, llama-server when `HUGO_LLAMA_SERVER_URL` and `HUGO_LLAMA_SERVER_MODEL` are set, and Yahoo read-only when `.env` has an account, and skip themselves when one is missing.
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
skills/                     one Markdown file per job, such as yahoo-triage.md
money/                      the screening universe and the example rules
evals/screen-questions/     the written questions that measure Ask Hugo's planner
src/hugo/
  config.py                 load and check the config, loopback-only model URL
  model/http.py             the only code that connects to a model server
  model/backends.py         Ollama and llama-server, and the local-model check
  model/prompt.py           the messages for one decision
  model/client.py           one checked decision, retries, needs owner
  model/trace.py            data/traces/<run id>.jsonl
  model/selfcheck.py        hugo model check
  secrets_env.py            read .env; values become Secret at once
  setup.py                  hugo setup: the first run, in a terminal only
  mail/policy.py            the IMAP allow-list, checked on every command
  mail/imap.py              the only code that talks to the mail server
  mail/message.py           parse and clean one email
  brain/mailstate.py        sender history and the message ledger
  triage/signals.py         deterministic facts, code-settled labels, answer checks
  triage/pipeline.py        the triage run
  triage/rules.py           learned sender rules and their safety checks
  learn/                    corrections, detected moves, candidate lessons, replay, and their commands
  runtime/                  the always-on runtime: clock, events and timers, scheduler, worker, jobs, approvals, reactions
  notify/                   Stages 6b and 6d: the notify policy, the Discord bot, the dispatcher, reaction polling
  board/                    Stage 6d: The Hub, the private board (server, views, page, static/)
  money/net.py              the only code that fetches prices and market news
  money/                    holdings, prices, QuantStats metrics, the screen, news, and the daily job
  brief/                    the morning brief on Home: its rows, figures, opening line, and store
  notes/                    the owner's notes: the store, the nightly proposals, the Markdown files
  point/                    Show me where: the window policy, the look, the rings, and the worker's job
  act/                      Do it for me: the policy, the steps, the Windows scripts, and the worker's job
  careerops/                the owner's Claude chat for job hunting: what goes out, what comes back, the worker's side
  screens/                  Ask Hugo's screen plans: catalog, tools, planner, render, and the worker's job
  voice/                    a call on The Hub: the voice service, speech, the board's client, spoken replies
  wiring.py                 build the model, mail, and Discord clients from the config
  triage/export.py          hugo mail export
  triage/export_add.py      hugo mail export --add
  triage/export_held_out.py hugo mail export --set test
  secret.py                 a value that never prints, logs, or serializes
  brain/db.py               the state.db schema, its migrations, and its own rules
  brain/store.py            runs, the raw log, episodes, facts, lessons, and the owner
  legacy.py                 the stored names from before the owner was a role
  brain/scopes.py           the one shape memory is filed under
  brain/retrieval.py        the retrieval gate
  brain/mirror.py           data/MEMORY.md
  skills/loader.py          load and check one skill file
  evals/stats.py            statistics kept for the release gate
  cli.py                    the hugo command
tests/                      offline unit tests
deploy/                     systemd units and Windows tasks for the runtime, not installed
docs/                       the survey, the roadmap, and past evals
```
