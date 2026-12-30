# Hugo all day on this PC (2026-12-30)

The goal is that `gemma4:12b-it-q4_K_M` stays loaded all day without slowing the PC, and sorts email as well as before.

## Check it again

Run this after an update of Ollama, the graphics driver, or Windows:

```
uv run python -m scripts.all_day_check
```

It takes about 2 hours 10 minutes, needs the graphics card to itself, and unloads the model at the end.
It sorts made-up emails for 2 hours, runs the dev eval, and prints pass or FAIL for each condition.
For a quick look, add `--minutes 15 --skip-eval`; a shorter run fails the RAM check, because the store is still filling.
Add `--config PATH/hugo.toml` when you run it from a worktree.

## What was found

- The model and its draft model were already fully on the card, and the draft model was active.
  `ollama ps` reports a size of 1.5 GB, which is wrong; the check reads `server.log` and Windows' counters instead.
- Ollama's model server kept a store of past prompts in RAM, up to 8 GB, and gemma4 fills about 1 GB of it for each prompt.
- Windows also kept about 6 GB of the model file in RAM, although the model was on the card ([ollama issue #19899](https://github.com/ollama/ollama/issues/19899)).

## Before and after

Ollama 0.40.26, Radeon RX 7800 XT (16 GB), 32 GB of RAM, one made-up email every 20 seconds.

| | Before | After |
|---|---|---|
| Length of the run | 15 minutes | 2 hours, 360 emails |
| Seconds for each email | 2.18 | 2.18 |
| Reads, writes (tokens a second) | 1,177, 110 | 1,183, 110 |
| First email, with the model load | 11.1 s | 7.4 s |
| Model on the card (layers, draft layers) | 49 of 49, 5 of 5 | 49 of 49, 5 of 5 |
| Graphics memory free, at least | 5.5 GiB | 5.4 GiB |
| Model server RAM, at most | 16.6 GiB | 6.5 GiB |
| Windows RAM free, at least | 3.2 GiB | 11.9 GiB |
| RAM use after the store fills | flat | flat (6.1 to 6.2 GiB for the whole run) |
| Dev email eval | 158 of 168, 0 important hidden, 1 scam let through | the same |

Ask Hugo, on 38 made-up questions that need the model, all with `use_mmap` false: a median of 2.9 s with an 8 GB store, 3.1 s with 4 GB, 3.4 s with 3 GB, 4.3 s with 2 GB, and 4.7 s with none.
The store does not make email sorting faster.

## Changes, and how to undo each one

### 1. `use_mmap` is false in every request (Hugo's code)

`OllamaBackend.chat` in `src/hugo/model/backends.py` sends `"use_mmap": False`.
To undo it, remove that line, and the same key in `tests/test_model_backends.py`.
Every program that shares the loaded model must send the same value, or Ollama loads the model again.

### 2. The store of past prompts is limited to 4 GB (an Ollama setting)

Status: applied on 2026-12-30, after the owner said yes.

This is a Windows user variable, set in PowerShell, and Ollama reads it when it starts:

```
[Environment]::SetEnvironmentVariable('LLAMA_ARG_CACHE_RAM','4096','User')
$env:LLAMA_ARG_CACHE_RAM='4096'
Stop-Process -Name 'ollama app','ollama','llama-server' -ErrorAction SilentlyContinue
Start-Process "$env:LOCALAPPDATA\Programs\Ollama\ollama app.exe"
```

To undo it, use the same commands with these two lines in place of the first two:

```
[Environment]::SetEnvironmentVariable('LLAMA_ARG_CACHE_RAM',$null,'User')
Remove-Item Env:LLAMA_ARG_CACHE_RAM -ErrorAction SilentlyContinue
```

Ollama does not document this variable, so an update could stop passing it on.
The check fails if either change is no longer in use.
