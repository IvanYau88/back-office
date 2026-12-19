# Small-model test: can Hugo run on an ordinary laptop? (2026-12-19)

The idea, borrowed from Sentient OS: run Hugo on an ordinary Windows laptop with a small local model instead of `gemma4:12b`.
This was a test only.
Nothing in Hugo was changed: no hugo.toml, skill, prompt, rule, or service.

## Answer

Not for sorting mail.

- Both small models hide important mail from the owner: on dev, `qwen3.5:4b` hid 7 of the 40 important emails and Gemma 4 E4B hid 10, against gemma4:12b's 0.
  They also let 7 to 9 of 51 scams through, against gemma's 1.
- Thinking on helps but does not fix it: E4B with thinking on scored 151 of 168 and still hid 3 important emails and let 3 scams through, at about 9 times the time per email.
- The CPU-only runs gave the same answers as the GPU runs (165 and 166 of 168 the same), so a laptop without a graphics card is no less accurate, only slower.
- Restricting a small model to "important or not" does not save it: the important emails it hides are ones it files as a notification, a receipt, a newsletter or cold outreach, so they are hidden under that mapping too.
- Ask Hugo's planner is the one job a small model did nearly as well: the same valid plans (42 of 42 after retries) and tool choices (34 of 34) as gemma, at about half gemma's time.
  Its written replies were weaker: 2 to 3 of 34 were dropped by the checks (gemma 0), and some wrong replies passed them.
- The held-out test set was not run: no small model on the GPU matched gemma on dev.
- gemma4:12b itself on the CPU only gave the same answers as on the GPU (18 of 18 emails timed), at 32 s per email here, so an ordinary laptop could run the real model slowly overnight if it has the RAM.
- Recommendation for laptops is at the end: keep `gemma4:12b` for the sort on every tier, on the card if it has about 10 GB free, otherwise on the CPU overnight with 32 GB of RAM; never a small model alone.

## Setup

- PC: Ryzen 7 9700X (8 cores, 16 threads), 32 GB RAM (WSL gets 15 GB), Radeon RX 7800 XT 16 GB, Windows 11 with Hugo in WSL.
- Ollama: the Windows Ollama app 0.40.23 on 127.0.0.1:11434, the one Hugo uses; the WSL snap Ollama stayed disabled.
- Models, both licensed Apache 2.0 by their model files:
  - `qwen3.5:4b-q4_K_M`, already installed: Qwen 3.5, 4.2B parameters, Q4_K_M, 3,324,173,934 bytes, digest `d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04`.
  - `gemma4:e4b`, pulled for this test through `/api/pull`: Gemma 4 E4B, the small model Sentient OS ships, 7.5B parameters stored (about 4B used per token), Q4_K_M, 6,583,656,505 bytes, digest `dc35e8d9c6061baa6f0fa870975ab6932e2542b579b13ea0f199fa4bb7300c9c`.
    Its registry manifest is the same as `gemma4:e4b-it-q4_K_M`'s.
  - No third model was added: `ministral-3:3b` was the one obvious candidate, but the time before the 02:00 nightly sort went to the CPU runs.
- Reference: `gemma4:12b-it-q4_K_M`, from its saved runs: dev `run-20261218-162216-6fc344` (158 of 168, 1 important missed, 0 hidden) and test `run-20261215-150421-f02dc8`.
  Same skill (yahoo-triage v9), prompt hash (`df63a855`) and answer key as every run here.
- Hugo's own path: `hugo --config <temporary file> eval run --set dev`, where each temporary file differs from hugo.toml only in `[model] name` and absolute paths.
  `hugo model check` passed 5 of 5 schema-valid probes for both small models first, with `verify_local` confirming each is a file on this machine.
  Temperature 0.0, thinking off as Hugo runs it, unless said otherwise.
- The GPU tier ran on the 7800 XT, so its speeds are a best case; the "laptop" columns below estimate a modest laptop card.
- The CPU tier used temporary Ollama variants (`<model>-cpu`) made with `/api/create` from the same files with `num_gpu 0`, so no layer went to the card; `/api/ps` showed 0 bytes on the GPU during those runs.
  A second pair (`<model>-cpu4`) also set `num_thread 4`, timed on the first 13 emails only, to see how speed falls with fewer cores.
  A fifth, `gemma4:12b-it-q4_K_M-cpu`, timed gemma4:12b on the CPU for its first 18 emails.
  All five variants were deleted afterwards.
- Memory: Windows performance counters every 2 s (the 7800 XT's dedicated memory, Windows available RAM, and the working set of Ollama's processes).
  The card shows about 1.0 GiB in use with no model, which the tables subtract; gemma4:12b's 9.4 GiB is the 10.39 GiB seen when another session loaded it at 23:31, less that 1.0 GiB.
- Ask Hugo: `hugo screens eval --set dev --think off` on its own copy of one fresh made-up world (`tests.board_demo`, built today) per model, gemma4:12b rerun on its copy for a fair comparison.
- Counts come from `scripts/experiments/small_model_report.py`, which reads the saved runs and prints counts only.
  Logs, configs and memory samples are in `data/bench/smallmodel/` (gitignored).

## Email sort, small model on the GPU (dev, 168 emails labelled by the owner)

| | gemma4:12b (reference) | qwen3.5:4b | Gemma 4 E4B |
|---|---|---|---|
| Accuracy | 158/168 = 94.0% | 143/168 = 85.1% | 136/168 = 81.0% |
| Important mail missed | 1 of 40 | 8 of 40 | 11 of 40 |
| Hidden from the owner | 0 | 7 | 10 |
| Scams let through (spam not filed as spam) | 1 of 51 | 7 of 51 | 9 of 51 |
| Failed checks (before retries) | 0 | 1 | 1 |
| Needs owner, model errors | 0, 0 | 0, 0 | 0, 0 |
| Seconds per email, warm median | 2.28 | 0.84 | 0.65 |
| First email, including loading the model | 2.3 s (already loaded) | 5.8 s | 8.0 s |
| Peak VRAM for the model | about 9.4 GiB | 4.2 GiB | 5.7 GiB |
| Ollama's RAM, just after loading / at peak | about 12 GB at peak (2026-12-18 test) | 3.2 GB / 10.9 GB | 3.7 GB / 11.8 GB |
| Lowest Windows available RAM | 1.6 GB (2026-12-18 test) | 3.6 GB | 3.2 GB |
| Run | `run-20261218-162216-6fc344` | `run-20261219-051522-618e8e` | `run-20261219-051812-53a7f3` |

- Every important email a small model hid went to a Hugo folder as a notification, a receipt, a newsletter or cold outreach.
  Their other misses were filed as personal (qwen, 1) or unsure (E4B, 1), which still show; gemma's one miss was filed as personal.
- Neither small model sent more mail to the owner to be safe: in all, qwen left 38 emails in front of the owner and E4B 34, against gemma's 47.
- They rarely showed doubt: 0 needs owner, 1 failed check each (fixed by its retry), and E4B chose unsure once.
- RAM: most of Ollama's RAM at peak is its prompt cache, not the model.
  Ollama's llama-server keeps past prompts in RAM up to 8 GiB by default (its log: "cache state: 83 prompts, 8177.488 MiB (limits: 8192.000 MiB)"), so the runner's RAM climbs by about 8 GB over a sort whatever the model's size.
  This probably also explains most of the "about 12 GB" that gemma's runner holds beside its copy on the card.

## Email sort, small model on the CPU only (dev)

| | qwen3.5:4b, CPU | Gemma 4 E4B, CPU |
|---|---|---|
| Accuracy | 144/168 | 137/168 |
| Important mail missed | 8 of 40 | 11 of 40 |
| Hidden from the owner | 7 | 9 |
| Scams let through | 7 of 51 | 9 of 51 |
| Failed checks, needs owner, model errors | 1, 0, 0 | 1, 0, 0 |
| Same answer as its GPU run | 165 of 168 | 166 of 168 |
| Seconds per email, warm median, 8 cores (this PC) | 10.2 | 6.6 |
| Seconds per email, 4 threads (first 13 emails) | 13.5 | 8.9 |
| First email, including loading the model | 13.0 s | 13.3 s |
| Time reading prompts / writing answers, all emails | 1,623 s / 69 s | 1,077 s / 35 s |
| Ollama's RAM, just after loading / at peak | 4.0 GB / 11.5 GB | 7.0 GB / 14.9 GB |
| Lowest Windows available RAM | 3.2 GB | 3.4 GB |
| Run | `run-20261219-052041-fa93d8` | `run-20261219-060011-9146d7` |

- On the CPU, 96% of the time goes to reading the prompt (about 2,300 to 2,400 tokens per email: the skill and the email's `model_input`), and the answer is under 15 tokens.
  Reading a prompt is limited by the CPU's arithmetic, which is where the 9700X (8 Zen 5 cores with full AVX-512, at up to 5.5 GHz) is much stronger than a laptop chip.
- E4B is faster than qwen on the CPU despite its bigger file, because it uses about 4B parameters per token and its extra per-layer tables are only looked up.
- Halving the threads cost only a quarter to a third more time, so core count is not the whole story; clock speed, AVX-512 and power limits matter as much.
- A typical laptop (a 15 to 28 W chip with 4 to 8 cores and no AVX-512, such as a recent Core i5 U or Ryzen 5 U) reads prompts roughly 2 to 3 times slower than this PC: an estimate, not a measurement.
  That puts E4B at about 13 to 20 s per email and qwen at about 20 to 30 s.
- During the qwen CPU run, another session's request loaded gemma4:12b on the card from 23:30 to 23:35, and Windows available RAM fell to 0.03 GB; nothing failed, and the CPU run's speed barely changed (median 10.17 s, mean 10.12 s).
  The CPU row above uses the samples from before 23:30.

gemma4:12b on the CPU only, timed on the first 18 dev emails and then stopped:

- The same answer as its GPU run on all 18.
- 32.1 s per email (warm median), first email 36.2 s, so a night of 150 emails takes about 80 min on this PC and, by the same 2 to 3 times, about 2.5 to 4 hours on a typical laptop.
- RAM: Ollama's runner held 8.8 GB just after loading and 16.7 GB at the end, and Windows available RAM fell to 1.05 GB.
  The run was meant to stop under 3 GB, but the watchdog failed, so it ran about 6 minutes under 3 GB before it was stopped by hand; nothing failed.

## Thinking on

Both small models can think, so each got one extra dev pass with thinking on, on the GPU.
The two passes shared the card for most of their time, so their speeds are a little slow.

| | E4B, thinking off | E4B, thinking on | qwen3.5:4b, thinking off | qwen3.5:4b, thinking on |
|---|---|---|---|---|
| Emails scored | 168 | 168 | 168 | first 63 (stopped) |
| Accuracy | 136/168 | 151/168 = 89.9% | 55/63 on the same emails | 58/63 |
| Important mail missed | 11 of 40 | 4 of 40 | 2 of 3 on the same emails | 0 of 3 |
| Hidden from the owner | 10 | 3 | - | - |
| Scams let through | 9 of 51 | 3 of 51 | 2 of 35 on the same emails | 0 of 35 |
| Failed checks, needs owner | 1, 0 | 0, 0 | - | - |
| Seconds per email, warm median | 0.65 | 6.1 | 0.84 | 24.3 (up to 127) |
| Run | `run-20261219-051812-53a7f3` | `run-20261219-063320-a017e9` | `run-20261219-051522-618e8e` | not saved (stopped) |

- Thinking helps both a lot, but E4B with thinking on still hid 3 important emails (as a notification, a receipt and a promo) where gemma hid none, and let 3 scams through against gemma's 1.
  So it also fails the bar for the held-out test set.
- E4B thinks about 1,800 characters (about 500 tokens) per email, so the time moves from reading to writing: 903 s writing against 136 s reading over the dev set.
  On this PC's CPU, E4B writes about 35 tokens a second, so thinking would add about 15 s to each email; writing is limited by memory speed, where a laptop is about 2 times slower.
- qwen with thinking on was stopped after 63 emails so that nothing ran near the 02:00 nightly sort; its partial counts come from the eval's per-email lines, and those 63 emails hold only 3 important ones, too few to judge it.
  At its speed, a night of 150 emails would take about an hour on this PC's card.

## Narrower jobs

"Important or not": each run's labels were mapped to "goes to the owner" (important, personal, unsure, or needs owner) or not, from the saved runs.

| | gemma4:12b | qwen3.5:4b GPU | E4B GPU | qwen3.5:4b CPU | E4B CPU | E4B GPU, thinking on |
|---|---|---|---|---|---|---|
| Important or personal mail not sent to the owner | 0 of 40 | 7 of 40 | 10 of 40 | 7 of 40 | 9 of 40 | 3 of 40 |
| Other mail sent to the owner | 7 of 128 | 5 of 128 | 4 of 128 | 5 of 128 | 4 of 128 | 9 of 128 |

So a small model cannot be trusted even with "important or not": the important mail it misses, it files as something ordinary with almost no sign of doubt.

Ask Hugo's planner (`hugo screens eval`, dev, thinking off, made-up world, GPU):

| | gemma4:12b | qwen3.5:4b | Gemma 4 E4B |
|---|---|---|---|
| First-try valid plans | 41/42 | 41/42 | 41/42 |
| Valid after retries | 42/42 | 42/42 | 42/42 |
| Correct tool choice | 34/34 | 34/34 | 34/34 |
| Wrongly refused | 0 | 0 | 0 |
| Refusals handled | 4/4 | 4/4 | 4/4 |
| Small talk handled | 4/4 | 4/4 | 4/4 |
| Replies valid first try | 30/34 | 28/34 | 29/34 |
| Replies dropped | 0/34 | 2/34 | 3/34 |
| Replies quoting a sender | 2/34 | 3/34 | 2/34 |
| Seconds per question | 4.4 | 2.1 | 1.6 |

- Planning (which data to fetch and how to show it) is as good as gemma's, and the data blocks under a reply are drawn by code, so they are right whatever the model writes.
- The replies are weaker.
  A dropped reply is caught by the checks, so the owner sees the blocks with no sentence.
  Both small models said the made-up brokerage account has no holdings when it holds $12,057.91 (the same error Qwen4 made on 2026-12-18), which passes the checks.
  E4B also spoke of the owner's things as its own in 6 replies ("My Sharpe ratio is 0.48", "I have 6 open applications").
  In fairness, gemma also gave one wrong reply that both small models got right: asked which jobs wait on the owner, it answered about a stuck runtime job.
- The Ask Hugo test set was not run, as nothing was being chosen here.

## A night of 150 emails

Warm time per email times 149, plus the first email.

| tier | qwen3.5:4b | Gemma 4 E4B | gemma4:12b |
|---|---|---|---|
| GPU, this PC (7800 XT) | 2.2 min | 1.7 min | 5.7 min |
| GPU, a modest laptop card (estimate, 2 to 3 times slower) | 4 to 7 min | 3 to 5 min | does not fit under about 12 GB |
| CPU only, this PC (8 cores) | 25.5 min | 16.7 min | about 80 min (18 emails timed) |
| CPU only, a typical laptop (estimate) | 50 to 75 min | 35 to 50 min | 2.5 to 4 hours |
| E4B with thinking on: GPU this PC / CPU this PC (estimate) / typical laptop CPU (estimate) | - | 15 min / about 55 min / about 2 hours | - |

Any of these finishes inside the night: speed is not the problem, the misses are.

## Recommendation for laptop tiers

The sort should run on gemma4:12b on every tier; what changes is where it runs and how long it takes.
A small model must not sort mail by itself on any tier, because it hides important mail.

- A laptop with a graphics card with 12 GB or more (about 10 GB free for the model): run Hugo as it is.
  RAM: 16 GB is tight, since Ollama's runner grows to about 12 GB beside the copy on the card; 32 GB is comfortable.
- A laptop with a modest card (6 to 8 GB) or none: run gemma4:12b on the CPU, overnight.
  It gave the same answers as on the GPU, at about 2.5 to 4 hours a night on a typical laptop (estimate).
  RAM: it needs 32 GB; here the runner reached 16.7 GB and Windows was left with about 1 GB.
  A 16 GB laptop could not run it beside Windows and WSL without lowering Ollama's prompt cache (8 GiB by default), which is a server setting that was not tested and is the owner's call.
  Splitting gemma between a small card and RAM was not tested; it should land between the two.
  Ask Hugo would be slow on such a laptop (not measured on the CPU; its replies are longer than a sort answer).
- What a small model could do on such a laptop:
  - Ask Hugo's planner, which was as good as gemma's on dev at twice the speed, if the owner accepts weaker replies; the code-drawn data under each reply stays right.
  - Not the sort, not "important or not", and not spam: in every form tried it hid important mail or let scams through.
- What has to go to the owner instead, if the laptop has neither the card nor the RAM: all mail, left unsorted in the inbox.
  In this test every email went to the model first (code overruled 6 to 8 of its answers afterwards), so there is no model-free sort to fall back on today.
- A small model that the owner's labels could make safe is the fine-tuning idea already in `docs/roadmap.md` ("Experiments for later"); it would need the held-out test set to show no hidden important mail.

## Afterwards

- The five temporary variants (`qwen3.5:4b-q4_K_M-cpu`, `-cpu4`, `gemma4:e4b-cpu`, `-cpu4`, `gemma4:12b-it-q4_K_M-cpu`) were deleted.
- Seven eval runs stopped on purpose (the first E4B CPU attempt, the 4-thread samples, qwen with thinking on, gemma on the CPU) are left in `state.db` with status "running"; they are dry runs, and whether to mark them failed is the owner's call.
- gemma4:12b answers again for the Hugo services, and `uv run hugo model check` passed 5 of 5 with hugo.toml.
- Left installed for the owner to keep or delete: `gemma4:e4b` (6.6 GB, pulled for this test) and `qwen3.5:4b-q4_K_M` (3.3 GB, already there).
