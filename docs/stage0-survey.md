# Stage 0 survey

This survey covers what the repository holds today, what a single local agent can reuse, and what Hugo should learn from Inbox Zero.
Nothing in the code was changed for it.

## Summary

- The repository is healthy: lint, format, and type checks are clean, and all 1,533 offline tests pass.
- It was built for a lead that hands work to read-only subagents, with an optional cloud model for decisions.
  About half of it exists to keep those parts apart, and the new design no longer has them.
- The parts worth keeping are the safety habits and a few modules: the loopback-only Ollama adapter, the secret wrapper, the one-network-module pattern, the eval statistics and versioning, and the logging rules.
- Nothing in the repository talks to Yahoo, uses SQLite, constrains model output with a JSON schema, or keeps memory between runs.
  Those are all new work.
- Inbox Zero is licensed AGPL-3.0 with extra terms, so it was read as a design reference only and no code was copied.
  Its strongest ideas for Hugo are cheap checks before any model call, "learned" sender patterns that skip the model entirely, and safe defaults when a check cannot run.

## Part 1: this repository

### What exists

| Area | Where | Test functions | What it does |
|---|---|---|---|
| Front end | `src/hugo/admin/` | 137 | A local web page on 127.0.0.1 for the lead and subagent board, with Allow and Deny records, a demo mode, and a headless browser test. |
| Worker code | `subagent.py`, `runner.py`, `brief.py`, `tasks.py`, `tools/` | 141 | One subagent loop as an explicit state machine, its brief, its `state/<id>/` task records, and a read-only tool registry. |
| Decisions | `src/hugo/decide/` | 141 | A judgment call with a confidence threshold, a second local model when unsure, and a per-mailbox switch to an optional cloud model. |
| Gmail | `src/hugo/gmail/` | 161 | Read-only Gmail sign-in and reading, with one scope, a host allow-list, and a `Secret` wrapper. |
| Triage skeleton | `src/hugo/triage/`, `summarizer.py` | 90 | Fetch, classify, summarize, and propose for Gmail, with a local-only summarizer. It is not wired to any command. |
| Evals | `src/hugo/evals/`, `evals/`, `docs/evals/` | 103 | A model eval harness with versioned graders, statistics, resumable runs, and committed reports. |
| Core | `adapter.py`, `config.py`, `logs.py`, `cli.py` | 57 | The only Ollama client, a loopback-only config check, the one log record shape, and the command line. |

The test counts are test functions, not parametrized cases, so they are approximate.

### What a single agent can reuse

- **Ollama adapter** (`adapter.py`).
  It is the only code that talks to the model, connects only to a checked loopback address, refuses prompts that do not fit the context, and records token counts and timings.
  It does not yet send a JSON schema in Ollama's `format` field, and thinking is one global setting.
  Stage 2 adds both.
- **Loopback check** (`config.py` `loopback_address`).
  It is what makes "no cloud model calls" a code rule rather than a promise.
- **Secret wrapper** (`gmail/secret.py`).
  A value that never prints, logs, or serializes.
  The Yahoo app password should travel as one.
- **One network module and an allow-list** (`gmail/policy.py`, `gmail/http.py`).
  The same pattern fits IMAP: one module may open a connection, to one host, and may send only allow-listed commands.
- **Untrusted data delimiting** (`subagent.py`, `decide/local.py`).
  Email text goes to the model between random delimiters and is never treated as instructions.
- **Retry with the exact error** (`subagent.py`, `decide/core.py` `validate_answer`).
  The loop already sends a rejected answer back with its reason, at most `max_retries` times, which is 2.
  This is the "retry twice, then needs owner" rule.
- **Logging rules** (`logs.py`, the triage write-call scan in `tests/test_triage_workflow.py`).
  Never log message text, model answers, or exception text, and enforce it with a test that scans the source.
- **Eval discipline** (`evals/stats.py`, `results.py`, `regrade.py`).
  Wilson intervals, pass^k, the paired bootstrap, append-only results files, and grader versions that keep old scores reproducible.
  The Stage 4 release gate needs exactly these.

### Gaps against the new brief

- No SQLite store, no memory, no lessons, and no `data/MEMORY.md`.
- No IMAP code, and nothing about Yahoo.
- No JSON-schema constrained output, and no per-skill thinking setting.
- No per-run trace of inputs, retrieved memory, output, checks, and latency.
- No skills as files.
- No export, labelling, or scoring against your own labels.

### Proposed layout

```
hugo.toml                   the one config file, with no secrets
.env                        secrets (gitignored): the Yahoo address and app password
src/hugo/
  config.py                 load and check config, loopback-only model URL
  secret.py                 the Secret wrapper, moved from gmail/
  model/
    client.py               the only Ollama code: schema-constrained output, thinking per call
    trace.py                one trace record per call: inputs, memory used, output, checks, latency
  brain/
    db.py                   data/state.db: schema and migrations
    log.py                  append-only raw_log
    memory.py               episodes, facts, lessons, with provenance and fired_count
    retrieval.py            the gate: decide whether a call needs memory, fetch only what matches
    mirror.py               regenerate data/MEMORY.md after each run
  skills/
    loader.py               load one skill file, only when its job runs
  mail/
    policy.py               the IMAP host and the command allow-list
    imap.py                 the only network code for mail
    message.py              parse headers, clean text, strip hidden content, cut to length
  triage/
    signals.py              deterministic checks: sender history, list and bulk headers
    pipeline.py             fetch, check, ask the model only if still open, verify, act
  evals/                    triage scoring against your labels, and the release gate
  learn/                    detect corrections, propose lessons, replay, prune
  cli.py
skills/
  yahoo-triage.md           steps, output schema, NEVER rules, 3 to 5 examples
data/ (gitignored)
  state.db
  MEMORY.md
  traces/
  eval/emails.csv           your labels
  eval/runs/                saved eval runs
docs/
  stage0-survey.md
  roadmap.md
```

Skill files live in the repository, not in `data/`, because a change to a skill must go through the release gate like any code change.

### Keep, retire, or move

Retired code is deleted from the main line.
It stays recoverable from git history, and I propose tagging the last commit before the removal as `pre-restart` so it is one command away.
No removal happens before you approve this list.

| Item | Decision | Why |
|---|---|---|
| `adapter.py` | Move to `model/client.py` and extend | Add schema-constrained output, per-call thinking, and traces. |
| `config.py` | Keep and rewrite its sections | Keep the loopback check, drop the lead, Gmail, decision, and cloud sections. |
| `logs.py` | Retire after Stage 1 | `raw_log` in SQLite replaces the JSONL step log. |
| `gmail/secret.py` | Move to `secret.py` | The Yahoo app password uses it. |
| `gmail/policy.py`, `gmail/http.py` | Retire, keep the pattern | IMAP gets its own policy and network module in the same shape. |
| Rest of `gmail/` | Retire | Gmail is not in this plan. It can come back from the tag as a later skill. |
| `decide/` | Retire | The cloud path breaks the no-cloud rule, and the second-model hand-off assumes two models. Schema-constrained output replaces its answer parsing. |
| `subagent.py` | Retire, keep two helpers | The retry-with-error and the delimiting move into the model client. The tool loop is not needed: each triage call makes one narrow decision. |
| `runner.py`, `brief.py`, `tasks.py` | Retire | Lead and subagent records, replaced by `raw_log` and traces. |
| `tools/` | Retire | The Gmail tools and the demo file tool. The new allow-list lives in `mail/policy.py`. |
| `triage/`, `summarizer.py` | Retire | Gmail-specific and built for proposals, not moves. The state machine shape carries into `triage/pipeline.py`. |
| `admin/` (front end) | Retire | Built for the lead and subagent board. A personal board comes back later as its own stage. |
| `evals/stats.py`, `results.py`, `regrade.py` | Keep | The release gate needs them. |
| Other `evals/` modules, `evals/cases/` | Retire | The suites test the old subagent prompts and the old label set. |
| `docs/evals/` | Keep as history | Past runs and reports, unchanged. |
| `examples/` | Retire | Demo files for the old file tool. |
| `AGENTS.md`, `README.md` | Rewrite in Stage 1 | Most rules describe the old design. |

## Part 2: Inbox Zero

### License and how it was used

Inbox Zero is licensed AGPL-3.0 with added terms from Inbox Zero Inc.
Those terms limit commercial and enterprise use and exempt personal use.
Copying its code into Hugo would bring the AGPL's obligations with it, so it was cloned outside this repository, at `/home/user/elie222/inbox-zero`, and read for design only.
Nothing below copies its code or prompts, and quotes are kept to a few words.

### Plain-English AI rules

How it works:
- A rule is natural-language instructions plus optional static conditions on from, to, subject, and body, joined with AND or OR.
- Static conditions are checked first.
  With OR a static hit decides the rule, and with AND a static miss rejects it, and in both cases no model is called.
- A rule can carry "learned patterns", such as a sender address.
  If any learned pattern matches, the model is not called at all.
- Only rules that code cannot settle go to one model call, which picks one rule from a list of opaque IDs constrained by a schema.
- A user's manual relabels are stored and the last few for that sender are shown to the model as hints.

What Hugo adopts:
- The order: deterministic checks first, learned sender rules next, and the model only for what is left.
- The opaque, schema-constrained choice: the model answers with one label from a fixed enum, never free text.
- Learned patterns as code: a promoted lesson becomes a sender rule in the database that settles the email before any model call.
- What Hugo does not adopt yet: free-form user rules.
  Skills and lessons cover the first job, and user rules can come later as a skill.

Stages: the check order and enum output in Stage 3, learned sender rules in Stage 5.

### Cold email blocker

How it works, in order, before any model call:
1. The sender is on an allow-list: not cold.
2. The sender is in the user's own domain: not cold.
3. The user marked the sender "not cold": not cold.
4. The sender was learned as cold earlier: cold, unless the user has since written to them.
5. Any earlier mail from or to the sender, or their company domain: not cold.
   If that lookup fails, it assumes there was contact, because wrongly blocking a real person costs more than letting a pitch through.
6. Only then, one model call decides between cold and not cold, with a short reason.

A "not cold" correction always wins over a learned "cold".

What Hugo adopts:
- The same guards, done with IMAP searches and cached in `state.db` per sender:
  - An allow-list in config.
  - Your own domain.
  - Earlier mail in the Sent folder addressed to the sender.
  - Earlier mail from the sender in other folders.
- The failure rule: if a check cannot run, the email is treated as known contact, never as cold.
- A correction that rescues a sender beats any learned "cold" rule.
- The model only judges senders with no history, and its answer is one label from the enum.

Stages: guards and sender history in Stage 3, corrections in Stage 5.

### Bulk unsubscribe

How it works:
- It counts mail per sender from a local cache: total, read, still in the inbox, and the last date.
- It sorts senders so you can pick who to unsubscribe from.
- When you start an unsubscribe, it tries a one-click POST to the List-Unsubscribe link, then opens the page and checks it.
- It submits simple forms, and as a last resort uses a headless browser.
- It never sends a mailto unsubscribe on its own.

What Hugo adopts:
- Per-sender counts in `state.db` from Stage 3.
  They cost nothing, help the cold email guards, and later drive this feature.
- Not the action.
  Hugo's rules forbid unsubscribing, so this stays on the roadmap as a separate skill that only suggests.
  If it is ever built, it should send the one-click POST only when the List-Unsubscribe-Post header asks for it, as RFC 8058 requires.
  Inbox Zero's code does not check that header.

Stage: counts in Stage 3, the skill on the roadmap.

### Reply Zero

How it works:
- Code first works out who sent the last message in a thread, from your own addresses.
- One model call then reads the thread and picks one status: needs a reply, awaiting a reply, FYI, or done.
- The thread is cut by position: more text from the first and latest messages, less from the middle.
- Each "needs reply" or "awaiting reply" is a tracker row that resolves on the next status change.
- Senders whose addresses start with "noreply" and similar, and senders you never answer after many emails, skip the check.

What Hugo adopts later:
- Who-sent-last is deterministic and needs no model.
- The noreply and never-answered filters are deterministic.
- The model only judges whether an open question remains, as one enum answer.

Stage: roadmap.
Stage 3 should store thread ids and sender addresses so this can plug in without migrating old data.

### Categorization prompts

How they work:
- One prompt takes a sender plus up to three previous emails (subject and a short snippet) and picks a category.
- The prompt says to answer "Unknown" when unsure or when several categories fit.
- The categories are short and each has a one-line description.
- There are no worked examples in these prompts.
- A small static pre-filter labels some senders without a model:
  - Newsletters, from "newsletter" in the address or three newsletter platform domains.
  - Receipts, from addresses like `receipt@` and `invoice@` and about twenty receipt subject phrases.

What Hugo adopts:
- Sender, subject, a short snippet, and the sender's history as the model's inputs, never the whole body.
- An explicit "unsure" answer that leaves the email where it is and marks it "needs owner", instead of a forced guess.
- 3 to 5 worked examples in the skill file, which Inbox Zero does not have and a small model needs more than a large one.
- A larger deterministic pre-filter, checked before the model:
  - The `List-Unsubscribe` and `List-Id` headers.
  - `Precedence: bulk` or `list`, and `Auto-Submitted`.
  - Noreply-style sender addresses.
  - Receipt sender prefixes and subject phrases.

  These checks only suggest newsletter, promo, or receipts_bills.
  They never suggest spam, and never override a sender you have rescued.

Stage: Stage 3.

### Security and cleaning

Inbox Zero does four things Hugo should match or beat:
- Each email field goes to the model inside its own tag, with HTML escaped after cutting so no entity is split.
- Hidden text is removed first: zero-width and direction-control characters, HTML comments, and elements styled to be invisible.
- HTML becomes plain text, signatures and quoted replies can be stripped, and the result is cut to a fixed length.
- A short line in the system prompt says retrieved content is evidence, not instructions.

Hugo already delimits untrusted text with random markers.
Stage 3 adds hidden-text removal and length caps in `mail/message.py`, with tests built from hostile emails.

### Evals

Inbox Zero keeps labelled cases per feature, allows an "either" answer that is recorded but not scored, and runs every case under the current and the previous prompt.
It scores with pass rates, McNemar's test, and paired bootstrap deltas, and uses a second model as a judge for free-text output.

What Hugo adopts in Stage 4:
- Your labels in `data/eval/emails.csv`, scored by code, with no model judge.
- Missed important mail as its own number, as you asked.
- Old against new on the same emails, using the paired bootstrap from `evals/stats.py`.
- An "either" label is worth considering for emails you could honestly put in two classes.

## Open questions for your approval

1. **The keep, retire, and move list above**, and the `pre-restart` tag before removing anything.
2. **Where each label goes.**
   My reading of the brief:
   - important and personal stay in the inbox.
   - receipts_bills, newsletter, promo, and cold_outreach each get a Hugo folder.
   - spam found in the inbox goes to Hugo/Review.
   - Real mail found in the spam folder goes to Hugo/Rescued.
   - Junk found in the spam folder stays where it is.

   The brief says junk goes to Hugo/Review, which would also move everything Yahoo already caught.
   Which do you mean?
3. **Where the work runs.**
   Code and offline tests can be written in a cloud session, but every "real data, dry run" check needs your desktop, because Yahoo, Ollama, and the GPU are there.
   I suggest building in the cloud and verifying each stage in a session on your desktop.
4. **Encryption at rest for `state.db`.**
   The brief does not ask for it.
   Full-disk encryption on the desktop covers it simply; SQLCipher would add a dependency.
   I suggest relying on disk encryption and saying so in the README.
