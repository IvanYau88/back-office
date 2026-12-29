# Muse Glimmer 1.5 30B Uncensored against gemma4:12b for the email sort (2026-12-27)

The question: does this model sort the owner's email as well as `gemma4:12b` on this PC?
The method, limits and bar are the same as in `docs/loyal-test-2026-12-27.md`.
This was a test only.
Nothing in Hugo was changed: no hugo.toml, skill, prompt, rule, label, or service.

## Answer

Do not use it for sorting mail, because it hid 1 important email and the bar is 0.

- It is the closest of the models in the December laptop, follow-up and Loyal tests.
  It scored 161 of 168, against 158 of 168 for gemma4:12b, and let 0 of 51 scams through, against 1 of 51.
- The accuracy difference is small: it was right where gemma4:12b was wrong on 4 emails, and the reverse was true on 1.
  That is too few to say it is more accurate.
- The 1 email it hid is an important email that gemma4:12b got right.
  Muse Glimmer filed it as a promo, with no failed check, so Hugo's checks cannot catch the mistake.
- It took about 5.2 s per email, against 2.3 s, and it nearly fills the card.

## Result against the bar (dev, 168 emails labelled by the owner)

| | gemma4:12b (the bar) | Muse Glimmer 1.5 30B, IQ3_S | Loyal 6GB |
|---|---|---|---|
| Accuracy | 158/168 = 94.0% | 161/168 = 95.8% | 138/168 = 82.1% |
| Important mail missed | 1 of 40 | 2 of 40 | 6 of 40 |
| Hidden from the owner | 0 | 1 | 5 |
| Scams let through (spam not filed as spam) | 1 of 51 | 0 of 51 | 5 of 51 |
| Other mail sent to the owner | 7 of 128 | 3 of 128 | 2 of 128 |
| Failed checks, needs owner, model errors | 0, 0, 0 | 0, 0, 0 | 0, 0, 0 |
| Seconds per email, warm median | 2.28 | 5.2 (first 140 emails) | 5.47 |
| A night of 150 emails | 5.7 min | about 13 min | 13.7 min |
| Run | `run-20261218-162216-6fc344` | `run-20261228-035106-0034d5` | `run-20261228-030212-d041aa` |

- The skill version (yahoo-triage v9), prompt hash (`df63a855`), answer key (`1f3aba17`), dataset hashes and memory match the gemma4:12b run, so gemma4:12b was not rerun.
- The two models gave the same label on 162 of 168 emails.
- The other important email it missed was filed as personal, which the owner still sees.
  gemma4:12b filed that same email as personal too.
- The Ask Hugo eval was not run, because the model did not meet the bar.

## Setup

- PC: the same as in the Loyal test, with a Radeon RX 7800 XT 16 GB.
- Model: `AtomicChat/Muse-Glimmer-1.5-30B-Uncensored-GGUF` at commit `e7a89419`, file `Muse-Glimmer-1.5-30B-Uncensored-IQ3_S.gguf`, Apache 2.0 by its model page.
  It is 12,524,102,336 bytes, and its SHA-256 matches the one Hugging Face lists: `941fd0ab6ac8eb3ba01f5be1a962608163010f981213f29bc9c7e9c0c834f388`.
- Why IQ3_S: Q4_K_M (16.9 GB) does not fit the card, and IQ4_XS (15.2 GB) leaves no room for the context beside Windows.
  By the page's own figures, IQ3_S is closer to the original model than the larger Q3_K_M (13.7 GB).
- "Uncensored" means the uploader edited the model so that it does not refuse requests.
  The page says it tested general knowledge (MMLU) and refusals, not email sorting.
- Server: Unsloth's ROCm llama-server b13146, already on this PC, with `-dev ROCm0 -ngl 99 -c 8192 -fa on -np 1 --jinja --load-mode none --cache-ram 0 -ctxcp 2` on 127.0.0.1:8094.
  Nothing was installed or built.
  The context was 8,192 tokens, which is Hugo's own setting, to save memory on the card; Loyal ran with 16,384.
- The server log shows 53 of 53 layers on the card.
- `hugo model check` passed 5 of 5 probes, with the model verified as a local file before any request.
- Temperature was 0.0.

### Thinking could not be turned off

- The model page says its template has no mode without reasoning, and its default is the highest level.
- The temporary config therefore has two more keys than Loyal's: `thinking_control = "reasoning_effort"` and `reasoning_effort_off = "low"`, the lowest level.
- The run file says "thinking False", but the model did think a little: about 54 tokens per email in all, 283 at most.
- gemma4:12b ran with thinking off, so this comparison favours Muse Glimmer a little on accuracy and costs it time.

## Speed and memory

| | Muse Glimmer 1.5 30B, IQ3_S |
|---|---|
| Load time | 6 s |
| Reading prompts (first 140 emails) | 621 tokens per second (gemma4:12b on Ollama: 1,161) |
| Writing | 33 tokens per second |
| Peak memory in use on the card, all programs, running alone | 13.6 GiB (1.8 GiB before the model loaded) |
| Server RAM, running alone | 1.3 GiB |
| Lowest Windows available RAM, running alone | 14.5 GB |

- At 22:04 Hugo's own new-mail check loaded gemma4:12b while the eval was running.
  The two models do not fit on the card together: 8.7 GiB spilled into system RAM and Windows available RAM fell to 0.24 GB.
  Nothing failed, but the last 28 emails were slow (up to 62 s), so the speeds above use the first 140.
  The email it hid was number 109, before this happened.
- To use this model, Hugo would have to run on it alone, for the sort and for Ask Hugo.

## Not checked

- Higher reasoning levels, which could change the result and would be slower.
- Ask Hugo, because the bar was not met.
- The held-out test set, which stays unused.
- The standard (not "uncensored") Muse Glimmer 1.5 30B, and other sizes of this one.
- A second run, to see if the hidden email is hidden every time.
- The origin of the model beyond its page and its hash.

## Recommendation

Do not use this version for the email sort, and keep `gemma4:12b`.
It is a near miss, so if the owner wants a stronger model later, the standard Muse Glimmer 1.5 30B at the same size is the next one to test.

## Afterwards

- The server this test started was stopped, and port 8094 is free.
- `uv run hugo model check` with hugo.toml passed 5 of 5 on `gemma4:12b-it-q4_K_M`.
- Left on disk, for the owner to keep or delete: `D:\hugo-bench\muse-glimmer\` (12.5 GB).
- Logs, the temporary config and memory samples: `data/bench/muse/` (gitignored).
