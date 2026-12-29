# Loyal 6GB against gemma4:12b for the email sort (2026-12-27)

The question: does Loyal 6GB sort the owner's email as well as `gemma4:12b` on this PC?
This was a test only.
Nothing in Hugo was changed: no hugo.toml, skill, prompt, rule, label, or service.

## Answer

Do not use it for sorting mail.

- It hid 5 of the 40 important emails from the owner, and gemma4:12b hid 0.
  Any hidden important email means "do not use".
- It scored 138 of 168, against 158 of 168 for gemma4:12b.
- It let 5 of 51 scams through, against 1 of 51.
- It took 5.5 s per email, against 2.3 s.
- It runs correctly on this AMD card with Vulkan, so the result comes from the model and not from the card.

## Result against the bar (dev, 168 emails labelled by the owner)

| | gemma4:12b (the bar) | Loyal 6GB |
|---|---|---|
| Accuracy | 158/168 = 94.0% | 138/168 = 82.1% |
| Important mail missed | 1 of 40 | 6 of 40 |
| Hidden from the owner | 0 | 5 |
| Scams let through (spam not filed as spam) | 1 of 51 | 5 of 51 |
| Other mail sent to the owner | 7 of 128 | 2 of 128 |
| Failed checks, needs owner, model errors | 0, 0, 0 | 0, 0, 0 |
| Seconds per email, warm median | 2.28 | 5.47 |
| Slowest email | not compared | 7.0 s |
| A night of 150 emails | 5.7 min | 13.7 min |
| Run | `run-20261218-162216-6fc344` | `run-20261228-030212-d041aa` |

- The skill version (yahoo-triage v9), prompt hash (`df63a855`), answer key (`1f3aba17`), dataset hashes and memory are the same in both runs, so gemma4:12b was not rerun.
- The two models gave the same label on 139 of 168 emails.
  gemma4:12b was right where Loyal was wrong on 22 emails, and the reverse was true on 2.
- Loyal filed the 5 hidden important emails as newsletter (2), notification (1), cold outreach (1) and receipt (1).
  The sixth missed one was filed as unsure, which the owner still sees.
- It gave no failed check on any of them, so Hugo's checks cannot catch these mistakes.
- Its most common mistake was a promo filed as a newsletter (13 emails), which does no harm by itself.
- The Ask Hugo eval was not run, because the model did not meet the bar.

## Setup

- PC: Ryzen 7 9700X, 32 GB RAM (WSL gets 15 GB), Radeon RX 7800 XT 16 GB, Windows 11 with Hugo in WSL.
- Model: `LoyalAI/loyal-6gb`, file `loyal-6gb.gguf`, a 27B ternary (TQ1_0) model built on Qwen3.8-27B, Apache 2.0 by its model page.
  It is 6,163,839,520 bytes, and its SHA-256 matches `fd6c4ab8bad7bd626b70c14fe139818b2501c54ced96130672afc01aed8ec079`.
- Server: llama.cpp at commit `1f1e6cb26a478c772d8d1c1d456f62ecd1a3be6c` with the model page's `llama-cpp-explicit-post.patch`, built for Windows with Vulkan.
- The patch was read in full (352 lines) before it was applied.
  It adds NVIDIA kernels, accepts one more sign mode in the converter and loader, and applies this model's signs after the Hadamard step instead of before it.
  It has no network, file, or process code.
- Build: the GCC 14.2 already in MSYS2, and 54 MB of tools (CMake, Ninja, glslc, Vulkan headers and loader) that the owner approved.
  The tools were checked against the SHA-256 values in the MSYS2 package list and unpacked into the test folder only, with nothing installed.
  Two build settings were needed: static linking, and Windows 10 as the target version.
- Server options: `-dev Vulkan0 -ngl 99 -c 16384 -fa on -np 1 --jinja --load-mode none --cache-ram 0 -ctxcp 2` on 127.0.0.1:8094.
- The server log shows 66 of 66 layers on the card.
- Hugo's own path: `hugo --config <temporary file> eval run --set dev`, where the file differs from hugo.toml only in `[model]` backend, name and base_url, and in absolute paths.
  The timeout did not need to change.
  Temperature was 0.0 and thinking was off.
- `hugo model check` passed 5 of 5 probes, with the model verified as a local file before any request.
- Speed gate: the first 10 emails took about 6 s each with valid answers, under the 30 s limit, so the run continued to the end.

## Speed and memory

| | Loyal 6GB, Vulkan |
|---|---|
| Load time | 7 s |
| Reading prompts in the eval | about 430 to 450 tokens per second (gemma4:12b on Ollama: 1,161 on average) |
| Writing | about 24 tokens per second |
| On the card, from the server log | 5.3 GiB weights, 1.0 GiB context cache, 0.3 GiB other |
| Peak memory in use on the card, all programs | 9.2 GiB (1.8 GiB before the model loaded) |
| Server RAM, peak | 1.2 GiB |
| Lowest Windows available RAM | 5.9 GB |

- `--cache-ram 0 -ctxcp 2` kept the server's RAM low for the whole run.
- The model file is smaller than gemma4:12b, but the model does more work per token (27B weights against 12B), so it is slower.

## Is the card giving the right answers?

Nobody had checked this patched model on Vulkan, so the same build answered 4 made-up emails on the card and on the CPU only.
Both gave the same 4 answers, and the log probabilities of the two likeliest tokens differed by at most 0.14.
So the wrong answers above are the model's own.
The CPU read prompts at about 12 tokens per second, which would be about 3 minutes per email (an estimate).

## Not checked

- Thinking on, and the model page's own sampling settings (temperature 1.0, presence penalty 1.5): Hugo runs with thinking off and temperature 0.0.
- Ask Hugo on this PC, because the bar was not met.
- The held-out test set, which stays unused.
- The CPU and card comparison on the 168 real emails: it used 4 made-up emails only.
- Whether a faster Vulkan build is possible for this model.
- The origin of the model beyond its page and its hash.

## Recommendation

Do not use Loyal 6GB for the email sort, and keep `gemma4:12b`.
The model page calls this a first checkpoint that is still in training, so a later version may be worth the same test.

## Afterwards

- Every server this test started was stopped, and port 8094 is free.
- The Windows Ollama was closed at 19:01, before this test began, so Hugo had no model from then on.
  It was started again at 21:22 (now version 0.40.26, updated at 18:58 before this test), and `uv run hugo model check` with hugo.toml passed 5 of 5 on `gemma4:12b-it-q4_K_M`.
- Left on disk, for the owner to keep or delete: `D:\hugo-bench\loyal-6gb\`, with the model (6.16 GB), the source, the build and the tools (about 1 GB together).
- Logs, the temporary config and memory samples: `data/bench/loyal/` (gitignored).
