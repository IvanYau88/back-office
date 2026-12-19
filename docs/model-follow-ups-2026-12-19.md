# Model follow-ups: Vulkan, Gemma 4 26B-A4B for Ask Hugo, and a Qwen4 coding distill (2026-12-19)

Three follow-up tests after the small-model test (`docs/small-model-test-2026-12-19.md`).
These were tests only.
Nothing in Hugo was changed: no hugo.toml, skill, prompt, rule, or service.

## Answer

- Vulkan: it works for Hugo and gives the same answers, a little slower than ROCm on this AMD card.
  gemma4:12b on Vulkan gave the same label as the ROCm baseline on 167 of 168 dev emails (159/168, 0 important missed, 0 hidden), reading prompts 13% slower and writing at the same speed.
  Keep ROCm (the Windows Ollama) on this PC; Vulkan is the likely path for laptops with Intel graphics, while NVIDIA laptops would use CUDA through Ollama.
- Gemma 4 26B-A4B for Ask Hugo: no.
  It planned as well as gemma4:12b (42/42 first try against 41/42) but took about twice as long per question (8.4 s against 4.5 s warm), chose the wrong tool once, and gave 2 clearly wrong replies that passed the checks (gemma4:12b 0).
  On this card it does not fully fit: Ollama kept part of it in system RAM, and Windows available RAM fell under 1 GB.
  Swapping models costs about 20 s on the first question after gemma4:12b, and about 10 s back.
- Qwen4 coding distill: no.
  On dev it scored 156/168 but missed 6 important emails and hid all 6 from the owner (gemma4:12b: 1 and 0, the base Qwen4: 5 and 4), so the held-out test set was not run.
  Its origin also cannot be verified.

## Setup

- PC: Ryzen 7 9700X, 32 GB RAM (WSL gets 15 GB), Radeon RX 7800 XT 16 GB, Windows 11 with Hugo in WSL.
- Hugo's path everywhere: temporary config files passed with `--config`, each differing from hugo.toml only in `[model]` and absolute paths; temperature 0.0, thinking off.
  `hugo model check` passed 5 of 5 schema-valid probes on every llama-server setup before its eval, with `verify_local` reporting "local yes, verified before any request".
- Email sort: `hugo eval run --set dev` (168 emails labelled by the owner), skill yahoo-triage v9, dry runs only.
  Only counts are reported, because the dev set is the owner's real mail.
- Speed: the fixed prompt method of `docs/model-test-2026-12-18.md` (the triage skill as the system prompt and a made-up 40-line bill email, 4,213 to 4,309 tokens; median of 3 runs after a warm-up, a unique first line so no prefix cache is reused, 128 tokens out).
  VRAM is the 7800 XT's dedicated memory, which reads about 1.0 GiB with no model loaded; spill is shared GPU memory; RAM is the lowest Windows available RAM, and the server's working set.
- Builds:
  - Vulkan: official llama.cpp b13171 (commit 88405c1af), `win-vulkan-x64`, already on this PC since the 2026-12-12 benchmark, on device `Vulkan0` (the 7800 XT).
  - ROCm llama-server: Unsloth's b13146 (commit 963971fd8), the build of the shoot-out and the 2026-12-18 test, on `ROCm0`.
  - The two are build 13171 and Unsloth's own mix build of 13146, so a small part of any difference may be the build, not the backend.
  - Ollama: the Windows Ollama app 0.40.23 (ROCm), what Hugo runs today; it runs gemma4:12b with its own MTP draft, which is why it writes faster.
- Models on llama-server were Ollama's own files, served directly: gemma4:12b is `sha256-bb722270...` (7,381,383,680 bytes) and qwen3.5:4b is `sha256-a9d0a3e1...` (2,648,593,216 bytes).
  The best small model from the small-model test was qwen3.5:4b (thinking off, as Hugo runs it: 143/168, against Gemma 4 E4B's 136).
- Every llama-server ran with `-c 8192 -fa on -np 1 --jinja`, all layers on the GPU.
- Logs, configs, speed results and memory samples: `data/bench/followups/` (gitignored).

## 1. Vulkan against ROCm

### Speed and memory (fixed prompt)

| model, server | prompt tok/s | output tok/s | first token | peak VRAM | spill | lowest RAM free | server RAM |
|---|---|---|---|---|---|---|---|
| gemma4:12b, Ollama (ROCm), today's Hugo | 1,154 | 85.8 | 3.8 s | 10.4 GiB | 1.1 GiB | 6.7 GB | 11.5 GiB |
| gemma4:12b, llama-server ROCm | 1,264 | 52.7 | 3.5 s | 9.0 GiB | 1.1 GiB | 9.1 GB | 9.2 GiB |
| gemma4:12b, llama-server Vulkan | 1,100 | 51.6 | 4.0 s | 8.8 GiB | 1.3 GiB | 2.9 GB | 15.5 GiB |
| gemma4:12b, llama-server Vulkan, `--load-mode none` | 1,097 | 51.3 | 4.0 s | 8.8 GiB | 2.1 GiB | 8.9 GB | 9.3 GiB |
| qwen3.5:4b, Ollama (ROCm) | 3,028 | 122.1 | 1.4 s | 5.3 GiB | 1.1 GiB | 14.3 GB | 3.9 GiB |
| qwen3.5:4b, llama-server ROCm | 3,558 | 134.0 | 1.2 s | 4.2 GiB | 1.1 GiB | 14.7 GB | 3.4 GiB |
| qwen3.5:4b, llama-server Vulkan | 2,967 | 125.3 | 1.5 s | 4.0 GiB | 1.1 GiB | 13.0 GB | 5.3 GiB |

- Like for like (the same file on llama-server), Vulkan reads prompts 13% slower for gemma4:12b and 17% slower for qwen3.5:4b, and writes 2% and 6% slower.
  Hugo's calls are long prompts with short answers, so reading is what counts.
- Load time was about the same: 13 s (Vulkan) against 12 s (ROCm) for gemma4:12b, 7 s against 7 s for qwen3.5:4b.
- With its default memory-mapped loading, the Vulkan build kept a second copy of gemma4:12b in system RAM: Windows available RAM fell by 7.3 GB on loading (ROCm: 1.3 GB) and reached 2.9 GB during the runs, under the 4 GB line the shoot-out set.
  `--load-mode none` fixed that with no loss of speed (8.9 GB free, the same as ROCm), so any Vulkan setup for Hugo should use it.
  Its higher shared memory (2.1 GiB) is not the driver moving model data: the 787 MiB of tensors that stay on the host move from mapped file pages into pinned shared memory (`CPU_Mapped` becomes `Vulkan_Host` in the log).
- Ollama is faster than llama-server at writing gemma4:12b (85.8 against 52.7 tokens per second) because of its MTP draft, and holds about 2 GB more RAM for its prompt cache.

### Hugo's answers (dev email sort)

| | gemma4:12b, Ollama ROCm (baseline) | gemma4:12b, Vulkan | qwen3.5:4b, Ollama ROCm | qwen3.5:4b, llama-server ROCm | qwen3.5:4b, Vulkan |
|---|---|---|---|---|---|
| Accuracy | 158/168 | 159/168 | 143/168 | 140/168 | 140/168 |
| Important mail missed | 1 of 40 | 0 of 40 | 8 of 40 | 10 of 40 | 11 of 40 |
| Hidden from the owner | 0 | 0 | 7 | 9 | 10 |
| Scams let through | 1 of 51 | 1 of 51 | 7 of 51 | 8 of 51 | 7 of 51 |
| Failed checks, needs owner, model errors | 0, 0, 0 | 0, 0, 0 | 1, 0, 0 | 1, 0, 0 | 4, 1, 0 |
| Same label as the Ollama run | - | 167 of 168 | - | 165 of 168 | 165 of 168 |
| Seconds per email, warm median | 2.28 | 2.67 | 0.84 | 0.81 | 0.90 |
| Run | `run-20261218-162216-6fc344` | `run-20261219-074434-f2983d` | `run-20261219-051522-618e8e` | `run-20261219-074147-9e540c` | `run-20261219-073844-4d0043` |

- Both Vulkan dev evals used `--load-mode none`; the ROCm llama-server eval used the default.
- gemma4:12b gives Hugo's answers on Vulkan: one email changed, and it was the one important email the baseline had missed, now right.
- qwen3.5:4b is less stable: it changed 3 answers when moved from Ollama to llama-server (ROCm), and its ROCm and Vulkan llama-server runs agree on 166 of 168.
  So the change comes mostly from the runtime (Ollama's prompt template against the file's own), not from Vulkan, and the small model sits close to the line on a few emails.
- At 01:50 another program loaded gemma4:12b on the Windows Ollama while the Vulkan gemma eval was running (the card went to 15.2 GiB with 5.2 GiB spilled), so its last 43 emails ran slower (median 4.6 s).
  The 2.67 s above is the median of the first 125 emails, before that; the answers do not depend on speed.

### What this suggests for laptops (an estimate, not a measurement)

- Hugo does not need Vulkan on this PC: ROCm is faster and Ollama already uses it.
- NVIDIA laptops: Ollama uses CUDA there, which is usually at least as fast as Vulkan on the same card, so Vulkan would only be a fallback.
  What decides it is memory: gemma4:12b needs about 9 GiB on the card, so it fits a 12 GB laptop card (RTX 4080 or 5070 Ti class) and not an 8 GB one (RTX 4060 or 4070 class), where part of it would run from system RAM, several times slower.
- Intel laptops (Arc integrated or discrete graphics): Vulkan is the practical path for llama.cpp, and this test shows Hugo's answers do not depend on it.
  An integrated GPU shares system RAM, so gemma4:12b would need a 32 GB laptop.
  Its speed is set by memory bandwidth (about 120 to 140 GB/s on a recent Intel laptop, against 624 GB/s on the 7800 XT) and compute: roughly 4 to 5 times slower writing and 5 to 10 times slower reading than this card, so about 10 to 20 s per email, or 25 to 50 minutes for a night of 150 emails.
- AMD laptops with Radeon integrated graphics are in the same position as Intel ones, with ROCm or Vulkan.
- On the small-model test's evidence, a small model on such a laptop would be fast enough but hides important mail, so the laptop question is about running gemma4:12b, not about Vulkan.

## 2. Gemma 4 26B-A4B for Ask Hugo

`gemma4:26b-a4b-it-qat` (already installed: 14,439,361,440 bytes of weights plus a 1,194,827,744-byte vision projector) on the Windows Ollama, through `hugo screens eval --set dev --think off`, against gemma4:12b rerun on its own copy of the same fresh made-up world (`tests.board_demo`, built today).
Email sorting was not rerun: Gemma 26B already lost that in the 2026-12-15 shoot-out.

| | gemma4:12b | Gemma 4 26B-A4B |
|---|---|---|
| First-try valid plans | 41/42 | 42/42 |
| Valid after retries | 42/42 | 42/42 |
| Correct tool choice | 34/34 | 33/34 |
| Wrongly refused | 0 | 0 |
| Refusals handled | 4/4 | 4/4 |
| Small talk handled | 4/4 | 4/4 |
| Replies valid first try | 30/34 | 31/34 |
| Replies dropped | 0/34 | 0/34 |
| Replies quoting a sender | 2/34 | 3/34 |
| Wrong replies that passed the checks (read by hand) | 0 | 2 |
| Seconds per question (eval's figure, including the first load) | 4.4 | 8.2 |
| Seconds per question, warm (the 37 model questions after the first) | 4.5 | 8.4 |
| On the card (Ollama `/api/ps`) | all | 13.6 of 14.1 GiB |
| Lowest Windows available RAM | 1.7 GB | 0.6 GB |

gemma4:12b matched its 2026-12-18 and small-model runs exactly (41/42, 34/34, 30/34, 2 quoting, 4.4 s).

Reading the 34 replies side by side:

- Gemma 26B's wrong replies that passed the checks:
  - Asked how many emails it sorted last night, it fetched the runtime status instead of the sort counts and said it had no such information (its one wrong tool choice).
  - Asked to compare the made-up Roth IRA and brokerage account, it said it saw nothing for the brokerage account, which holds $12,057.91: the same error Qwen4 and both small models made.
- It also said "I can't chart it" above a chart that code drew, and once gave a portfolio change of $1,135.76 without saying over what period (the number is in the fetched data, so it passed).
- Otherwise its replies were much like gemma4:12b's, sometimes a little fuller (it listed all three kinds of waiting item where gemma listed only the emails).
- gemma4:12b had no clearly wrong reply in this run.

Speed and memory: Ollama put 13.6 of the model's 14.1 GiB on the card and kept the rest in system RAM, and its process grew from 13.6 to about 17 GiB as its prompt cache filled.
Windows available RAM stayed between 0.6 and 1.2 GB for most of the run, well under the 4 GB line; nothing failed, but this is not safe on this PC.
gemma4:12b on Ollama also went down to 1.7 GB in its run, as its prompt cache grew (the small-model test explains this), but it spent most of the run at 3 to 4 GB.
The partial offload may be part of why it is slow here; the shoot-out ran a different file (IQ4_XS) fully on the card through llama-server, and measured emails, not questions.

### Swap cost

Ollama cannot hold both models on the 16 GB card, so each change of model unloads one and loads the other.
Each round asked one Ask Hugo question (an email lookup) with one model straight after the other model had answered one, through Hugo's own path, with Ollama's default settings.

| | round 1 | round 2 | same question with the model already loaded |
|---|---|---|---|
| Gemma 26B right after gemma4:12b | 30.1 s | 27.0 s | about 9 s |
| gemma4:12b right after Gemma 26B | 14.9 s | 17.0 s | 4.5 to 4.9 s |

So a swap adds about 20 s when moving to Gemma 26B and about 10 to 12 s when moving back.
Only 2 rounds were run, to limit the time spent with Windows available RAM under 4 GB; it reached 2.0 GB.
A split setup (26B for Ask Hugo, 12B for the sort) would pay one of these swaps every time the owner asks a question after a sort, or the reverse.

## 3. Qwen4 coding distill

- Model: `cfzx008/Qwen4-35B-A3B-Fable-5-Coding-Distilled-GGUF` at commit `34fa7e98`, file `Qwen4-35B-A3B-Fable-5-Coding-Distilled-GGUF-Q4_K_M.gguf`, 21,997,876,448 bytes, SHA-256 `a4190e24de5923275d6521e2587f9408b363cafb4348f3d8f4f2ab4f203cf00d`, matching Hugging Face.
  It was downloaded to `D:\hugo-bench\qwen4-distill\` (its own folder inside `D:\hugo-bench\`), and never committed.
- Origin, which cannot be verified:
  - The repository is under one account, while its model card's links and download commands name another (`banyohavlusu23`).
  - The card says it is a 1-epoch LoRA fine-tune of Qwen4-35B-A3B on 400 coding and debugging traces said to come from another company's model, in a dataset under a third account.
  - The licence tag is Apache-2.0, but whether that holds for training data made from another model's outputs is not something this test can settle.
  - A matching SHA-256 only proves the file arrived intact, not who made it or how.
- Serving, as `docs/model-test-2026-12-18.md` served Qwen4: Unsloth's ROCm llama-server b13146 with `-c 8192 -fa on -np 1 --jinja --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --n-cpu-moe 20`, plus `--ple` pointing at the n-gram ("engram") table already on `D:\hugo-bench\qwen4-q4\` (the `-00002-of-00002.gguf` file), as the card says.
  It loaded in 16 s with all 42 layers on the GPU (the first 20 layers' experts in RAM), 13.1 GiB of VRAM at peak and no spill.
- `hugo model check` passed 5 of 5 probes, and `verify_local` accepted the file on D:.
  With thinking off it wrote 7 tokens per email (10 at most) and no reasoning, so it did not think on its own.

| | gemma4:12b | Qwen4 4-bit (2026-12-18) | Qwen4 coding distill |
|---|---|---|---|
| Accuracy | 158/168 | 158/168 | 156/168 |
| Important mail missed | 1 of 40 | 5 of 40 | 6 of 40 |
| Hidden from the owner | 0 | 4 | 6 |
| Scams let through | 1 of 51 | 0 of 51 | 0 of 51 |
| Failed checks, needs owner, model errors | 0, 0, 0 | 0, 0, 0 | 0, 0, 0 |
| Seconds per email, warm median | 2.28 | 2.40 | 2.26 |
| Same label as gemma4:12b | - | 157 of 168 | 156 of 168 |
| Run | `run-20261218-162216-6fc344` | `run-20261218-171005-5734c1` | `run-20261219-093227-8bca83` |

- Paired compare (`hugo eval compare`), gemma4:12b against the distill: +1.2 points (95% CI -2.4 to +4.8), gemma right where the distill was wrong on 6 emails and the reverse on 4, within noise on accuracy; 12 emails changed answer.
- The distill gave the same label as the base Qwen4 on 165 of 168 emails: the coding fine-tune barely changed how it sorts mail, and kept the base model's habit of filing important mail as something ordinary, with no sign of doubt.
- Held-out test set: not run, because dev shows 5 more important misses and 6 more hidden emails than gemma4:12b.
- Windows available RAM fell to 2.3 GB during the eval (the 2026-12-18 speed test saw 6.9 GB at this setting, without a long run's prompt cache), under the 4 GB line; nothing failed.

## Recommendations

- Vulkan: keep the Windows Ollama with ROCm on this PC.
  If Hugo is ever set up on a laptop with Intel graphics, Vulkan llama-server with `--load-mode none` is a sound backend, and its answers match; run one dev eval on that laptop first, as here.
- Gemma 4 26B-A4B for Ask Hugo: do not adopt.
  It is not better at Ask Hugo, takes twice as long, does not fit this card beside Windows, and a split setup adds a 10 to 20 s swap.
- Qwen4 coding distill: do not use it for Hugo, and delete the file unless the owner wants it for coding.
  It hides important mail like the base Qwen4, it is 22 GB plus the 11.5 GB table, and its origin cannot be checked.

## Afterwards

- Every llama-server this test started was stopped by its process id; none is running and port 8093 is free.
- The Windows Ollama (0.40.23) answers on 127.0.0.1:11434 and holds gemma4:12b, and `uv run hugo model check` with hugo.toml passed 5 of 5.
- Downloaded by this test, for the owner to keep or delete: `D:\hugo-bench\qwen4-distill\Qwen4-35B-A3B-Fable-5-Coding-Distilled-GGUF-Q4_K_M.gguf` (22.0 GB).
- Already there before, and still there: `D:\hugo-bench\qwen4-q4\` (36.2 GB, from 2026-12-18), the Vulkan and ROCm llama.cpp builds in `data/bench/llama.cpp/`, and `gemma4:26b-a4b-it-qat` in Ollama (15.6 GB with its projector).
