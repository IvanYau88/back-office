# Model test: Qwen4-35B-A3B at 4 bits against gemma4:12b (2026-12-18)

The 2026-12-15 shoot-out rejected Qwen4-35B-A3B, but only at about 2 bits per weight (IQ2_S), which may have hurt it.
This test gives it a fair chance at 4 bits, with its experts split between the GPU and system RAM.
Nothing in Hugo was changed: no hugo.toml, skill, prompt, rule, or service.

## Answer

Neither.
Keep gemma4:12b for both Ask Hugo and the email sort.

- Email sort: the same accuracy (158/168 for both), but Qwen4 missed 5 important emails against gemma's 1, and hid 4 of them from the owner against gemma's 0.
  With thinking on it still missed 4 and hid 4.
  That fails the condition for the held-out test set, so the test set was not run.
- Ask Hugo: Qwen4 is about as good (42/42 plans valid on the first try against 41/42, the same 34/34 tool choices, the same 30/34 replies valid on the first try) and quoted no sender's words (0 against 2), but it takes 7.3 s a question against 4.4 s, and one of its replies was wrong where gemma's was right.
- Speed: Qwen4 at its best setting matches gemma on reading a prompt but writes at 34 tokens per second against gemma's 90, and it needs the whole 16 GB card plus about 10 GB of system RAM.

## Setup

- PC: Ryzen 7 9700X, 32 GB RAM (WSL gets 15 GB), Radeon RX 7800 XT 16 GB, Windows 11 with Hugo in WSL (mirrored networking).
- Qwen4: `unsloth/Qwen4-35B-A3B-GGUF` at commit `3260a77d`, quant `UD-Q4_K_XL`, licence Apache-2.0.
  - `Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf`, 24,719,106,144 bytes, SHA-256 `df7f699db92f4950ec820c89925eb40d912ea6a4c3f0388610b37ffe8a9421e6`: the model weights, with the MTP draft layer built in.
  - `Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf`, 11,520,258,240 bytes, SHA-256 `419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4`: the IQ4_NL n-gram table ("engram"), read from disk as needed.
  - Both hashes match Hugging Face.
    The "about 20 GB" estimate was really 24.7 GB of weights plus the 11.5 GB table, 36.2 GB in all.
  - The files are on `D:\hugo-bench\qwen4-q4` (a local NTFS drive, because the shoot-out found that loading over the WSL path reads the whole file into RAM), never committed.
    Deleting them is the owner's call.
- Qwen4 server: Unsloth's ROCm llama-server for Windows, build b13146 (commit 963971fd8), the same build as the shoot-out, on `ROCm0`, with `-c 8192 -fa on -np 1 --jinja --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU` plus the MoE setting under test.
  The last three flags are Unsloth's, and keep the n-gram table on disk and off the GPU.
- Gemma baseline: `gemma4:12b-it-q4_K_M` on the Windows Ollama 0.40.23, as hugo.toml configures it, started on a side port (11435) for this test only and stopped afterwards.
  See "Found along the way" for why Hugo itself could not reach it.
- Hugo's path: temporary config files passed with `--config`, differing from hugo.toml only in `[model]` and absolute paths; temperature 0.0, thinking off unless said otherwise, Hugo's default `enable_thinking` control.
- `verify_local` accepted the Qwen4 file through Hugo's llama-server backend: `hugo model check` reported "local yes, verified before any request", 24.7 GB on disk, 8192 tokens of context, and 5/5 schema-valid probes.

## Speed

One fixed Hugo-sized prompt: the triage skill as the system prompt and a made-up 40-line bill email, 4,225 to 4,309 tokens depending on the tokenizer.
Each row is the median of 3 runs after one untimed warm-up, with a unique first line in the system prompt so no run reuses a cached prefix, thinking off, 128 tokens out.
VRAM is the 7800 XT's dedicated memory; spill is shared GPU memory, which means the driver moved model data into system RAM.
RAM is the lowest Windows available RAM seen during the runs.

| setting | on GPU | load | prompt tok/s | output tok/s | first token | peak VRAM | spill | lowest RAM free |
|---|---|---|---|---|---|---|---|---|
| gemma4:12b, Ollama | all | - | 1,183 | 89.6 | 3.7 s | 10.1 GiB | 0.7 GiB | 1.6 GB |
| Qwen4, no MoE setting | 22.2 GiB asked | 56 s | 451 | 21.4 | 9.4 s | 15.8 GiB | 9.1 GiB | 8.0 GB |
| Qwen4, `--n-cpu-moe 14` | 15.8 GiB | 41 s | 299 | 28.9 | 14.2 s | 15.7 GiB | 2.3 GiB | 7.1 GB |
| Qwen4, `--n-cpu-moe 18` | 14.0 GiB | 25 s | 363 | 34.0 | 11.7 s | 15.7 GiB | 1.0 GiB | 6.0 GB |
| **Qwen4, `--n-cpu-moe 20`** | 13.0 GiB | 16 s | **1,125** | **34.0** | **3.8 s** | 15.2 GiB | 0.7 GiB | 6.9 GB |
| Qwen4, `--n-cpu-moe 24` | 11.1 GiB | 20 s | 1,014 | 29.9 | 4.2 s | 13.2 GiB | 0.7 GiB | 4.4 GB |
| Qwen4, `--n-cpu-moe 30` | 7.8 GiB | 17 s | 877 | 26.9 | 4.9 s | 10.0 GiB | 0.7 GiB | 3.0 GB |
| Qwen4, `--cpu-moe` (all experts in RAM) | 2.3 GiB | 9 s | 594 | 20.0 | 7.2 s | 4.5 GiB | 0.7 GiB | 0.1 GB |
| Qwen4, `--n-cpu-moe 20` + MTP draft (n-max 2) | 13.5 GiB | 14 s | 825 | 56.8 | 5.2 s | 15.8 GiB | 1.0 GiB | 9.1 GB |

Notes:

- `--n-cpu-moe 20` is the fastest setting that does not spill: it keeps the experts of the first 20 of 40 layers in system RAM and everything else on the GPU.
  With more on the GPU (14 or 18), the card runs out of room and reading a prompt slows by two thirds; with less (24 and up), writing slows.
- llama-server's automatic fit gave up because the n-gram override is set, so the "no MoE setting" row put the whole model on the card and the driver spilled 9 GiB into system RAM.
- Ollama runs gemma4 with its own MTP draft (shoot-out note), so gemma's 89.6 is best compared with Qwen4's MTP row (56.8), not its plain row (34.0).
- The MTP draft writes 1.7 times faster, but it reads prompts 27% slower.
  Hugo's calls are long prompts with short answers (an email decision is under 15 tokens), so the evals used plain `--n-cpu-moe 20`.
  The 128-token speed prompt was forced past its end, which may flatter the draft's acceptance rate.
- In Hugo's real calls the two models took about the same time per email (2.30 s against 2.40 s), because an email's prompt is short enough that reading dominates; Ask Hugo replies are longer, and there Qwen4 took 7.3 s a question against 4.4 s.
- `--n-cpu-moe 30` and `--cpu-moe` took Windows available RAM under the 4 GB limit the shoot-out set, to 3.0 and 0.06 GB.
  Nothing watched RAM during those runs: each finished its timed runs and was then stopped by the script.
  Both settings are unsafe on this PC.
  Gemma on Ollama also went down to 1.6 GB once, which matches the shoot-out's note that Ollama's runner holds about 12 GB of system RAM beside the copy on the card.
- Unsloth's `--moe-cache-mib` (an expert cache on the GPU) was not tried: at `--n-cpu-moe 20` there is no VRAM left for it, and its natural pairing, `--cpu-moe`, already left almost no RAM free on this PC.

## Ask Hugo (`hugo screens eval`, dev, thinking off)

Both ran on the same copy of the made-up world (`tests.board_demo`), built today, through `screens.answer`, the same path as the worker.

| | gemma4:12b | Qwen4 4-bit |
|---|---|---|
| First-try valid plans | 41/42 | 42/42 |
| Valid after retries | 42/42 | 42/42 |
| Correct tool choice | 34/34 | 34/34 |
| Wrongly refused | 0 | 0 |
| Refusals handled | 4/4 | 4/4 |
| Small talk handled | 4/4 | 4/4 |
| Replies valid first try | 30/34 | 30/34 |
| Replies dropped | 0/34 | 0/34 |
| Replies quoting a sender | 2/34 | 0/34 |
| Seconds per question | 4.4 | 7.3 |

Qwen4's replies are usually a little fuller and more direct.
It also fixed two of gemma's weaker answers, and made one wrong one that passed every check.
The checks only catch numbers and names that are not in the fetched data, so a reply that wrongly says something is missing can still get through.
Four examples from the made-up world:

| question | gemma4:12b | Qwen4 4-bit |
|---|---|---|
| "Give me a morning overview: mail, jobs and money" | "I have 12 emails, including a statement from cityline.example and a social update from Trailhead Running Club. You have 6 open job applications, with one offer at Woodgrove Bank. Your total holdings are valued at $29,524.61 with $6,250.00 in cash." | "I sorted 8 emails this morning and sent 1 to you. You have 6 open applications, including 1 offer from Woodgrove Bank and 1 overdue next step at Fabrikam. Your portfolio is at $29,524.61, down $610.82 over the last 30 days." |
| "Are there any moves I need to approve?" | "I found moves that need your approval from Maple Street Books, The Weekly Fold, and ParcelDesk." (after a retry for a made-up "3") | "There are 9 moves waiting on you, 6 of them email-related. The rest are 2 job-related and 1 runtime." |
| "Compare my Roth IRA and my brokerage account" | "Your brokerage account is worth $12,057.91, while your Roth IRA is worth $11,216.70. The brokerage account has a higher value and a larger gain against cost." | "Your Roth IRA is worth $11,216.70 with a gain of $368.70 against cost. I don't see any holdings in your brokerage account." (wrong: the brokerage account holds $12,057.91) |
| "Anything from QuickPay?" | "I found 1 email from alerts@quickpay-secure.example, which I filed as spam. It does not need you." (after a retry for repeating the sender's display name) | "There's 1 email from QuickPay, and I filed it as spam. It doesn't need you." |

The Ask Hugo test set was not run: the question was whether the bigger model is better, and dev already shows no gain worth its cost.

## Email sort (`hugo eval`, dev set, 168 emails labelled by the owner)

Same skill (yahoo-triage v9), prompt, answer key and memory facts for every run; dry runs only.
Only counts are reported here, because the dev set is the owner's real mail.

| | gemma4:12b, think off | Qwen4 4-bit, think off | Qwen4 4-bit, think on |
|---|---|---|---|
| Accuracy | 158/168 = 94.0% (95% CI 89.4% to 96.7%) | 158/168 = 94.0% (89.4% to 96.7%) | 158/168 = 94.0% (89.4% to 96.7%) |
| Important mail missed | 1 of 40 | 5 of 40 | 4 of 40 |
| Hidden from the owner | 0 | 4 | 4 |
| Scams let through (spam not filed as spam) | 1 of 51 | 0 of 51 | 0 of 51 |
| Failed checks, needs owner, model errors | 0, 0, 0 | 0, 0, 0 | 0, 0, 0 |
| Seconds per email | 2.30 | 2.40 | 4.18 |

- Paired compare (`hugo eval compare`), gemma against Qwen4 with thinking off: +0.0 points (95% CI -3.6 to +3.6), each right where the other was wrong on 5 emails, within noise on accuracy; 11 emails changed answer.
- Where they differ is what matters: gemma's one miss was filed as personal, which still shows, while Qwen4 filed important mail as a receipt, a newsletter, a notification, or cold outreach (and, with thinking on, twice as a promo), which hides it.
- Qwen4 caught the one scam gemma let through as a newsletter.
- Gemma's accuracy today (158) is not comparable with the shoot-out's 163: the skill is now v9 (the shoot-out used v8), and the owner's labels changed too (35 important emails then, 40 now).
  Both models here used the same skill and answer key.
- As in the shoot-out, the skill was tuned on these emails with gemma, which favours gemma; but missing important mail is the one thing the email sort must not do, and Qwen4 did it 4 to 5 times.
- Held-out test set: not run.
  The plan was to run it only if Qwen4 was at least as good on dev with no extra important misses, and it had 3 to 4 more.

## Found along the way

Since the PC started on 2026-12-17 at 07:24, every worker run that needed the model has failed with a model error, including the 02:30 nightly sort on 2026-12-18; the runs logged as done in that time sorted 0 emails.
After the owner's fix at about 10:53 on 2026-12-18, the worker was restarted, and it still failed the same way at 11:20; at 11:32 port 11434 still answered as the snap Ollama with no models.
The WSL snap Ollama (0.40.21), which has no models and was inactive on 2026-12-12, now answers on 127.0.0.1:11434 ahead of the Windows Ollama that holds gemma4:12b.
`hugo model check` with hugo.toml says "model 'gemma4:12b-it-q4_K_M' not found".
This test did not touch that; the gemma baseline above is the Windows Ollama on a side port, which is what Hugo is configured to use.

## Files

Logs, configs, speed results, and the per-email eval output (gitignored): `data/bench/qwen4q4/`.
Eval runs: `run-20261218-162216-6fc344` (gemma), `run-20261218-171005-5734c1` (Qwen4, think off), `run-20261218-171732-461cbe` (Qwen4, think on).
