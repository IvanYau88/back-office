# Muse Glimmer 1.5 30B, Qwen3.8 27B and Gemma 4 31B against gemma4:12b (2026-12-27)

The question: does any of these three models sort the owner's email as well as `gemma4:12b` on this PC?
The method, limits and bar are the same as in `docs/loyal-test-2026-12-27.md` and `docs/muse-glimmer-test-2026-12-27.md`.
This was a test only.
Nothing in Hugo was changed: no hugo.toml, skill, prompt, rule, label, or service.

## Answer

None of them meets the bar, so keep `gemma4:12b`.

- Each model hid exactly 1 of the 40 important emails, and the bar is 0.
- Apart from that one email, all three did at least as well as gemma4:12b: 159 to 162 of 168 correct against 158, and 0 or 1 of 51 scams let through against 1.
- For Muse Glimmer and Qwen3.8, the hidden email is the only important email they missed.
  gemma4:12b also gets that email wrong, but it files it as personal, which the owner still sees.
- The accuracy differences are too small to say that any model is more accurate on 168 emails.
- All three are about 2 to 3 times slower than gemma4:12b.

## Result against the bar (dev, 168 emails labelled by the owner)

| | gemma4:12b (the bar) | Muse Glimmer 1.5 30B | Qwen3.8 27B | Gemma 4 31B |
|---|---|---|---|---|
| Accuracy | 158/168 = 94.0% | 162/168 = 96.4% | 159/168 = 94.6% | 160/168 = 95.2% |
| Important mail missed | 1 of 40 | 1 of 40 | 1 of 40 | 3 of 40 |
| Hidden from the owner | 0 | 1 | 1 | 1 |
| Scams let through (spam not filed as spam) | 1 of 51 | 1 of 51 | 0 of 51 | 0 of 51 |
| Other mail sent to the owner | 7 of 128 | 3 of 128 | 5 of 128 | 4 of 128 |
| Failed checks, needs owner, model errors | 0, 0, 0 | 0, 0, 0 | 0, 0, 0 | 0, 0, 0 |
| Right where gemma4:12b was wrong, and the reverse | - | 4 and 0 | 2 and 1 | 5 and 3 |
| Same label as gemma4:12b | - | 161 of 168 | 163 of 168 | 159 of 168 |
| Seconds per email, warm median | 2.28 | 5.49 | 4.37 | 5.98 |
| A night of 150 emails | 5.7 min | 13.7 min | 10.9 min | 14.9 min |
| Run | `run-20261218-162216-6fc344` | `run-20261228-050305-eabd58` | `run-20261228-052022-adfdc8` | `run-20261228-053330-8d3ea0` |

- The skill version (yahoo-triage v9), prompt hash (`df63a855`), answer key (`1f3aba17`), dataset hashes and memory match the gemma4:12b run, so gemma4:12b was not rerun.
- Muse Glimmer and Qwen3.8 filed the hidden email as a promo.
  Gemma 4 31B filed that email as personal, and hid a different one as a receipt.
- There was no failed check on the hidden emails, so Hugo's checks cannot catch these mistakes.
- The standard Muse Glimmer hid a different email from the "uncensored" version, which kept this one visible.
- The Ask Hugo eval was not run for any of them, because none met the bar.

## Setup

- PC: Ryzen 7 9700X, 32 GB RAM, Radeon RX 7800 XT 16 GB, Windows 11 with Hugo in WSL.
- All three files match the SHA-256 that Hugging Face lists, and all are Apache 2.0 by their model pages:

| model | source and commit | file | bytes | SHA-256 |
|---|---|---|---|---|
| Muse Glimmer 1.5 30B | `AtomicChat/Muse-Glimmer-1.5-30B-GGUF` at `be525b36` | `Muse-Glimmer-1.5-30B-IQ3_S.gguf` | 12,524,101,920 | `5431a57d341ec16fa2a53b8388a45ff741292be770d4913e3ddbbf3b93b227e3` |
| Qwen3.8 27B | `ISTA-DASLab/Qwen3.8-27B-GSQ-RCO-GGUF` at `b00a7708` | `Qwen3.8-27B-GSQ-RCO-IQ3_S.gguf` | 11,771,546,784 | `64b53b64c7aa39f20a7e54bd80582fe595b1d745624ee8a72e92508c0326d810` |
| Gemma 4 31B | `unsloth/gemma-4-31B-it-GGUF` at `c1ac76e9` | `gemma-4-31B-it-UD-IQ3_XXS.gguf` | 11,837,782,976 | `beb8b6e69da5d3778d781664d376f94962528c84982e1bf5aa7453d9b2d739b8` |

- Every model is compressed to about 3 bits per weight, because larger versions leave too little room on the 16 GB card.
- Server: Unsloth's ROCm llama-server b13146, already on this PC, with `-dev ROCm0 -ngl 99 -c 8192 -fa on -np 1 --jinja --load-mode none --cache-ram 0 -ctxcp 2` on 127.0.0.1:8094.
  Nothing was installed.
- The server logs show every layer on the card: 53 of 53, 65 of 65, and 61 of 61.
- `hugo model check` passed 5 of 5 probes for each, with the model verified as a local file before any request.
- Speed gate: each model's first 10 emails were under the 30 s limit with valid answers.
- Temperature was 0.0.
- Thinking was off for Qwen3.8 and Gemma 4 31B.
  Muse Glimmer has no way to turn it off, so its temporary config also sets `thinking_control = "reasoning_effort"` and `reasoning_effort_off = "low"`.
  It wrote about 58 tokens per email, thinking included, against 7 for Qwen3.8.

## Speed and memory

| | Muse Glimmer 1.5 30B | Qwen3.8 27B | Gemma 4 31B |
|---|---|---|---|
| Reading prompts, tokens per second | 606 | 557 | 418 |
| Writing, tokens per second | 32 | 40 | 23 |
| Peak memory in use on the card, all programs | not measured | 12.7 GiB | 14.5 GiB |
| Server RAM, peak | 1.3 GiB | 1.4 GiB | 2.8 GiB |

- The Muse Glimmer card memory was not measured, because Windows changed the card's counter name before that run.
  The "uncensored" version, a file of the same size, used 13.6 GiB.
- The Gemma 4 31B figures are from before Hugo's own new-mail check loaded gemma4:12b beside it, near the end of the run.
  Free RAM then fell to 0.35 GB, and the last emails took up to 30 s.
  Nothing failed.
- None of these models fits on the card beside gemma4:12b.
  To use one, Hugo would have to run on it alone.

## What this says about gemma4:12b

- On this set, gemma4:12b is the safest model tested, because it is the only strong one that hid nothing.
- It is not clearly the most accurate: these three are level with it or slightly ahead.
- The skill was tuned on these 168 emails with gemma4:12b, so this set favours it.
- One email decides the result for each model, and 40 important emails are too few to measure a rate that small.

## Not checked

- The held-out test set, which stays unused.
- Ask Hugo, because the bar was not met.
- Thinking on for Qwen3.8 and Gemma 4 31B, and higher levels for Muse Glimmer.
- Repeat runs, and larger versions of these models that would need part of the model in system RAM.
- The origin of the models beyond their pages and hashes.

## Recommendation

Keep `gemma4:12b` for the email sort.
If the owner wants a larger model for other assistant work, Qwen3.8 27B is the first one to try, because it is the fastest of the three, uses the least memory, and can run with thinking off or on.
That is a suggestion from this sort test only: Ask Hugo has not been tested on it.

## Afterwards

- Every server this test started was stopped, and port 8094 is free.
- `uv run hugo model check` with hugo.toml passed 5 of 5 on `gemma4:12b-it-q4_K_M`.
- Left on disk, for the owner to keep or delete, in `D:\hugo-bench\`: `Muse-Glimmer-1.5-30B-IQ3_S\` (12.5 GB), `Qwen3.8-27B-GSQ-RCO-IQ3_S\` (11.8 GB) and `gemma-4-31B-it-UD-IQ3_XXS\` (11.8 GB).
- Logs, the temporary configs and memory samples: `data/bench/three/` (gitignored).
