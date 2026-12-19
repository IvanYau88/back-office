# Roadmap

These skills are out of scope for now.
Each one plugs in later as its own skill file, with its own eval and release gate, and follows the same rules: local only, one narrow model decision per call, and code for everything else.
The notes on Inbox Zero come from the [Stage 0 survey](stage0-survey.md).

## Morning briefing

A short daily summary of what triage did and what needs you.
Code collects the counts and the `needs_owner` items from `raw_log`.
The model only writes the wording, and a failed model call falls back to a plain list, so the briefing never goes missing.

## Topics for important mail

Sort important mail by topic, such as recruiting, work, orders, and general, so the owner can see what kind of important mail is waiting.
The owner's topics are already collected as data: an optional `topic` column in `data/eval/emails.csv`, which the eval and `hugo mail export --add` keep but do not use.
For important emails it holds a topic, and for notifications a kind, such as `important` for an order or terms update and `updated` for a status change.
The topic would be a second narrow model decision, made only for mail already labelled important, as one enum answer from the owner's own topic list, with its own eval against that column.

## Reply Zero

Track emails you owe a reply and emails where you are waiting on someone.
What Inbox Zero showed:
- Who sent the last message in a thread is a deterministic check.
- Senders with noreply-style addresses, and senders you never answer after many emails, can be skipped without a model.
- The model only decides whether an open question remains in a thread, as one enum answer.
- Threads should be cut by position: more of the first and latest messages, less of the middle.

Stage 3 already stores thread ids and sender addresses, so this needs no data migration.

## Bulk unsubscribe

Suggest senders to unsubscribe from, ranked by volume and how often you read them.
Hugo's current rules forbid unsubscribing, so this skill would only suggest, and any action would need your explicit approval per sender.
What Inbox Zero showed:
- Per-sender counts from a local cache make the ranking cheap.
  Stage 3 already records them.
- One-click unsubscribe should be sent only when the List-Unsubscribe-Post header asks for it, as RFC 8058 requires.
- Never send a mailto unsubscribe automatically.

## Stage 6: always-on runtime

Hugo wakes for short runs, does the work, saves what happened, and sleeps, all on this machine.
It is built from local parts only, with no hosted agent service.
It has four stops for the owner's approval.

### 6a: runtime core

- An `events` table in `state.db` takes every trigger (new mail, a timer, a detected correction) with its source, a source id to deduplicate on (such as a Message-ID), a status, and timestamps.
- A `timers` table holds schedules (nightly triage, a morning briefing) and follow-ups Hugo sets itself.
  A scheduler polls every minute, turns due timers into events, and advances schedules in the owner's time zone.
  A schedule missed while the PC was off runs once when it comes back, not once per missed day.
- Exactly one worker runs at a time, enforced by a lease row with a heartbeat that a new worker can take over when it goes stale.
  It batches pending events into one run and marks them done only after the run commits, so a crash means a retry, not a lost event.
- Actions are idempotent: before a move, code checks the ledger and the email's current folder, so a retried event never repeats a move.
- An event that keeps failing goes to `needs_owner`, like a failed model check.
- An `outbox` table holds finished results, and "nothing to send" is a valid, logged outcome.
  In 6a the outbox is only shown locally.
- Memory additions: an instructions file loaded every run, and a `reported` table (mirrored to Markdown) of what was already sent, so nothing repeats.
  Emails are stored as pointers (Message-ID, UID), never copies.
- New mail is found by polling, which needs no change to the mail allow-list.
  IMAP IDLE is read-only but widens the allow-list, so it is the owner's decision.
- The services run in WSL with systemd, and Windows Task Scheduler keeps WSL running and can wake the PC for nightly work.
- Proof: kill the worker during a model call and during a move, and show each event retried exactly once with no repeated move.

### 6b: notifications

A dispatcher sends the outbox to Discord or a self-hosted ntfy server.
Messages stay vague, such as "3 emails need you, check Hugo", with no sender, subject, amount, or content.
Hugo starts quiet and earns more of the owner's attention only when evals show it helps.

### 6c: deferred approvals

When Hugo wants an action that needs the owner's approval, it stores a pending action and ends the run.
The owner approves locally, with a command or a local page, and the approval becomes an event; code re-checks the email (same folder, same UIDVALIDITY) before acting.
Discord only carries a nudge such as "2 actions waiting" or an opaque id, never what the action is about.
Approval can only unlock actions already on the allow-list, such as live moves; deleting, sending, replying, and unsubscribing stay impossible whatever the owner approves, until the owner deliberately changes the hard rule.
If Discord is ever an input, code parses it, accepts only the owner's user id in a direct message, and never passes message text to a prompt as an instruction.

### 6d: Discord reactions and the private board

- Nudges come from Hugo's own Discord bot instead of a webhook, still as fixed sentences from counts.
  The bot adds ✅ and ⏰ under each one and polls its own recent messages for reactions over the REST API, with no gateway connection and no message-content intent.
- Only the owner's user id counts.
  ✅ marks the entries behind a nudge seen and stops reminders; ⏰ brings them back at a set time the next day; with no reaction, Hugo reminds at most once a day for a week.
  Each reaction is an event the worker applies; a reaction can never approve, move, or change mail.
- The bot posts in one channel of a private server that the owner names in `.env`, not in a direct message as 6c first said: the bot reads only reaction lists on its own messages, never text, and a direct message would need one more endpoint.
- The private board is a local web page on 127.0.0.1, since redesigned as The Hub (Home, Decisions, Ask Hugo, Email, Jobs, Money, Settings), with Approve and Reject through 6c's code.
  It needs a token from `.env`, uses CSRF tokens, loads nothing from outside, and reaches a phone only through Tailscale, when the owner turns it on.

## Job tracking

A tracker for the owner's job search, built from mail labelled important with the topic recruiting, plus anything the owner enters by hand.
Code keeps a table of applications (company, role, stage, dates, the emails behind each), and the model only makes narrow decisions, such as which stage an email moves an application to, as one enum answer with the email as untrusted data.
Names, dates, and companies come from the email headers and the owner's entries, checked by code.
Built: see "Job tracking" in the README.
It reads all important mail and lets its match decision set aside what is not job related, because triage has no topic yet.

## Finance

The first part is built: holdings the owner types in, daily closes, QuantStats metrics, a starter screen, market headlines, and the Money tab (see "Money" in the README).
QuantStats replaced the owner's qtmath package, because it already covers every metric and is free.
The owner approved the Money tab and the Hub polish as finished on 2026-12-16 (commits `62550ed` through `e5670a1`).
Next polish: model reasons that say why rather than repeat the code line, small chart labels and the Roth row on phones, the empty area in Home's "Last night" card, and the repeated start and end values under Ask charts.
- Still to come: bank data from CSV or OFX imports, with SimpleFIN Bridge as an optional connector, all into `state.db`.
- The model only explains stored numbers and never computes or types one.
- Read-only: no brokerage or bank connection that can trade or move money.
- Notifications never carry balances or account details.

## The board and screen plans

The owner wants Hugo to build screens on demand, such as a job-search pipeline or a portfolio risk view, not only a fixed dashboard.
The design: the model designs the screen, and code fills in the facts.
The first part is built: Ask Hugo answers free questions with screen plans (see "Ask Hugo's screen plans" in the README), drawn with The Hub's own CSS and inline SVG; OpenUI was not needed.
The owner approved screen plans as finished on 2026-12-16 (commits `0bcb037`, `31279a4`, `32e5d97`; results in `docs/screen-plans-eval-2026-12-16.md`).
Next tuning, on the dev set only: keep the summary on the tool the question asks about, and filter interviews by stage.
- Still to come: the countdown and action-button blocks, and the fixed board's life tiles.
- A catalog of building blocks: card, table, chart, countdown, comparison, action button.
- The model answers with a screen plan in schema-constrained JSON: which blocks, in what layout, and where each block's data comes from, as references to typed tools (`query_items`, `get_due_soon`, `portfolio_metrics`, the job tracker).
  It never writes a number, date, or name into a block itself.
- Code checks the plan against the schema and the tool catalog, fetches the data, and renders it.
  A plan that asks for data that does not exist fails its check and is retried with the error, then goes to `needs_owner`.
- The model may add short text, such as a summary, kept visibly separate from the data.
- An action button only creates a pending action (Stage 6c), never acts by itself.
- The fixed board (due-soon tape, next-up countdown, life tiles, the vehicle, home, and health tables, inbox items, notes) is drawn by code from `state.db` and works when the model is down; every panel shows a "local only" badge.

OpenUI (github.com/thesysdev/openui) was considered: its idea of a component catalog fits, but there the model writes the whole interface, content included, in its own markup.
Its renderer could be reused only if it runs offline with its telemetry off, driven by Hugo's JSON plans instead of its markup.

### Hard-rule change (approved 2026-12-16)

Screen plans are a larger decision than the old rule allowed ("every model call makes one narrow decision").
The owner approved the new wording, now in `AGENTS.md`: every model call returns schema-checked JSON, and facts and numbers always come from code or the owner, never from the model.

## Voice

The owner talks to Hugo, fully on this machine and free.
The owner chose a hands-free call on The Hub (2026-12-16), not a Discord voice call: a Discord call would carry spoken details through Discord's servers, its bots cannot officially listen, and it would widen the network allow-list.

### How a call works
- A call button in Ask Hugo starts the call, and hanging up ends it; push-to-talk on the same button is the fallback.
- The phone or desktop browser records one utterance at a time, cut by a simple silence detector in `board.js`, and sends it to the board.
- Speech to text runs locally (faster-whisper on the CPU, or whisper.cpp on the GPU through Vulkan or ROCm, whichever measures better on this machine); never a cloud speech service.
- The text becomes an Ask Hugo question, planned by the worker's `AskJob` exactly like a typed one.
- The spoken reply is only text that code wrote or that already passed its checks (the checked summary, or a sentence built by code from the figures), read aloud by Piper; the cards appear on screen at the same time.
- The call is half-duplex: Hugo does not listen while it speaks, and interrupting Hugo comes later.

### Rules
- Audio is never stored: it is held in memory, or in a temporary file deleted right after transcription, and never logged.
- The transcribed question is stored like a typed one (`questions`), and raw_log carries only its id.
- What the owner says is untrusted input like email text, checked as the model-call rule requires.
- Voice only asks; it cannot approve a decision, move mail, or take any action, which stay one tap on The Hub.
- No model call from the board: transcription, planning and speech run in the worker or a local voice service on 127.0.0.1.

### Reaching it from the phone
- Phones allow the microphone only on HTTPS pages, so the phone reaches The Hub through `tailscale serve`, which gives this PC a free HTTPS certificate and forwards to the board on 127.0.0.1.
- Tailscale connects the phone and the PC directly with encryption, so the voice never passes through anyone else's server.
- On the PC itself, the board on 127.0.0.1 already counts as secure, so no setup is needed there.

### Owner decisions before building
The owner approved all three on 2026-12-16 ("Approve all three").
- The board's CSP gains `connect-src 'self'` (to send recorded audio) and `media-src 'self'` (to play the reply), and nothing else.
- Installing the speech tools and downloading their model files once (a Whisper model and one Piper voice), with their sources and licences noted.
- Setting up Tailscale and `tailscale serve` on the PC and phone.

### Built (2026-12-16)
- The call, the voice service (`hugo voice serve`), and the spoken eval are built; the tools, files, checksums, licences, and measurements are in [`voice.md`](voice.md).
- Speech to text is faster-whisper small.en on the CPU: whisper.cpp on the GPU could not be measured without Windows build tools that were not approved.
- Phone access is set up by the owner, following [`deploy/README.md`](../deploy/README.md).

### Measuring it
- Each turn's time is measured end to end: speech to text, planning, and speech out, with gemma4 sharing the GPU.
- A spoken test set comes free: Piper reads the existing screen-plan questions aloud, Whisper transcribes them, and the planner is scored on the transcripts against the same 80% first-try gate.
- Then the owner tries real calls and says what felt slow or wrong.

### Later
- Follow-up questions that rely on the previous turn ("and the Roth?"), which needs the planner to see the call's recent questions.
- Interrupting Hugo while it speaks.
- A local wake word ("Hugo"), switched on or off in Settings.

## Weekly improvement check

Planned to come after voice; the owner asked for it on 2026-12-16.
Hugo improves its skills and lessons only through an eval gate and the owner's tap, never on its own: agent-written skills alone tend to make scores worse, and the eval is the ceiling of what can improve.
- Once a week, Hugo gathers the week's corrections: mail the owner moved out of a `Hugo/` folder, job stage corrections, and Ask Hugo answers the owner flagged with a "not what I asked" button.
- Code drafts candidate fixes from them: a new lesson, or a new example in a skill.
- Each candidate runs on the dev set and is kept only if dev improves and nothing that was right before breaks.
- Survivors become a Decisions card with the change and its numbers (for example "dev 89% to 92%, 0 new misses"), and the owner keeps or drops it with one tap.
- The test set is never used to tune; it is checked only now and then and reported, as the eval rules require.
- Corrected emails become candidates for the dev set, which the owner labels, with no suggested label.
- Hugo never changes its own code or its model; finance stays code-only, because a stock idea cannot be scored cheaply.

## PC actions

Hugo can do a fixed set of things on the owner's Windows PC, never free clicking.
- A menu of typed actions, each a small reviewed piece of code: open an app, focus a window, media play, pause and skip, set volume, lock the PC, open a website in the browser, start a timer.
- The model only chooses an action from the menu and fills its options, schema-checked; code runs it.
  It never runs a command, types, or clicks a point that is not on the menu.
- Actions with consequences (shutting down, closing apps that may have unsaved work) ask first: a spoken yes or a Decisions card (Stage 6c).
- Never sending email or messages, paying, or deleting; changing that is a hard-rule change for the owner.
- Hugo runs in WSL, so a small Windows-side helper accepts only menu actions, from this machine only, and logs each one to raw_log.
- Screen-reading automation ("pilot mode", where a vision model clicks what it sees) stays out: local vision models misread screens too often for actions that matter.

Inspiration: OpenUltron (github.com/codeWithNitish01/OpenUltron), a Windows voice assistant; its local wake word and faster-whisper ideas fit, but its cloud brain by default, plain-text credentials, and free desktop clicking do not, so it is not used.

## Browsing

Fetching web pages for a skill.
Page text is untrusted data, handled like email text.

## Known triage misses

yahoo-triage v9 labels a store's own order confirmation, such as "Ordered 1 item", important, while the owner labels it `receipts_bills`.
It is left on purpose.
A v10 that told the two apart passed the dev gate but hid important alerts on the held-out test set (65 of 70 right and 3 of 16 important emails missed, against 69 and 1 for v9), so v9 stays.
Its runs are kept in `data/eval/runs/` and `data/eval/test/runs/` as `v10-confirmations*` and `test-v10`.
A fix needs a way to separate order confirmations that does not move other automatic mail, checked on both sets.

## Experiments for later

- Run `gemma4:12b` on llama-server instead of Ollama, which would free about 10 GB of system RAM; it needs one dev eval to confirm identical answers, and fits with the Stage 6 services.
- Fine-tune a small decision model (Laya) or the main model (Unsloth) on the owner's labels, once there are about 500, and always score it on the held-out test set against a plain word-count classifier.
  Training runs locally: AMD lists the RX 7800 XT (gfx1101) as supported by ROCm on Linux and on WSL, with PyTorch 2.9.1 on ROCm 7.2.1 for WSL.
- Re-run the model shoot-out when new local models come out.

## Tested and rejected

- gpt-oss:20b: faster, but it missed most scam emails.
- Gemma 4 26B-A4B, Inkling 2 Mini, and Qwen4-35B-A3B (IQ2_S): all fit on the 16 GB card but were 5 to 8 points less accurate than `gemma4:12b` and missed important mail (model shoot-out, 2026-12-15).
- colibri: Laya and GLiNER2.5-Decide untrained got 35 to 48% right, its confidence did not separate right from wrong, and larger models spilled into RAM or ran about 49 s per email on this AMD card.
- Magnitude: it connects to GitHub, its own site, and Hugging Face every time it starts, with no setting to turn that off; its published speeds are for NVIDIA's FP4 format, and bigger models did not sort this mail better.
- AirLLM: it streams every layer from disk for each output token, which is far too slow, and it has no server or schema-constrained output.
