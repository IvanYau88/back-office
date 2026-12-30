# Hugo all day on this PC (2026-12-30)

The goal is that `gemma4:12b-it-q4_K_M` stays loaded all day without slowing the PC, and sorts email as well as before.

## Check it again

Run this after an update of Ollama, the graphics driver, or Windows:

```
uv run python -m scripts.all_day_check
```

It takes about 2 hours 10 minutes, needs the graphics card to itself, and leaves the model loaded.
It sorts made-up emails for 2 hours, runs the dev eval, and prints pass or FAIL for each condition.
For a quick look, add `--minutes 5 --skip-eval`.
Add `--config PATH/hugo.toml` when you run it from a worktree.

## What was found

- The model and its draft model were already fully on the card, and the draft model was active.
  `ollama ps` reports a size of 1.5 GB, which is wrong; the check reads `server.log` and Windows' counters instead.
- Ollama's model server kept a store of past prompts in RAM, up to 8 GB, and gemma4 fills about 1 GB of it for each prompt.
- Windows also kept about 6 GB of the model file in RAM, although the model was on the card ([ollama issue #19899](https://github.com/ollama/ollama/issues/19899)).

## Changes, and how to undo each one

### 1. `use_mmap` is false in every request (Hugo's code)

`OllamaBackend.chat` in `src/hugo/model/backends.py` sends `"use_mmap": False`.
To undo it, remove that line, and the same key in `tests/test_model_backends.py`.
Every program that shares the loaded model must send the same value, or Ollama loads the model again.

### 2. The store of past prompts is limited to 4 GB (an Ollama setting)

Status on 2026-12-30: proposed to the owner, not applied yet.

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
The check prints the limit that is really in use.
