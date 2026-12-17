# Voice: a call with Hugo on The Hub

The owner talks to Hugo through a call button on Ask Hugo, fully on this PC.
The plan and its rules are the "Voice" section of [`roadmap.md`](roadmap.md); this page holds the tools, the files, and the measurements.

## How a turn runs

1. `board.js` records the microphone and cuts one question at a pause (900 ms of quiet after at least 250 ms of speech), or, with the phone button held, until it is let go.
2. It posts the recording to the board (`POST /ask/voice`, CSRF token in a header), which relays it to the voice service on 127.0.0.1 (`hugo voice serve`).
3. The voice service decodes it in memory with PyAV and transcribes it with faster-whisper; the recording is never written to disk or logged.
4. The board stores the text as an ordinary Ask Hugo question, and the worker's `AskJob` answers it exactly like a typed one.
5. `board.js` lets go of the microphone, waits for the answer, draws it, and plays the reply from the board (`GET /ask/voice/reply`), which Piper or Kokoro reads in the voice picked in Settings: the same first-person reply the screen leads with (code's fixed text for small talk and refusals, or the model's checked reply), or "Here's what I found" and a sentence code builds from the figures (`hugo.voice.reply`).
6. The call opens the microphone again and listens; it never listens while Hugo speaks.

## Tools

| Tool | Version | Licence | Use |
| --- | --- | --- | --- |
| faster-whisper | 1.2.1 | MIT | speech to text |
| CTranslate2 | 4.9.3 | MIT | runs Whisper on the CPU (int8) |
| PyAV | 19.1.0 | BSD-3-Clause (FFmpeg: LGPL) | decodes the browser's recording in memory |
| piper-tts | 1.9.2 | GPL-3.0-or-later | text to speech; bundles espeak-ng (GPL-3.0) |
| onnxruntime | 1.32.0 | MIT | runs the Piper voices and Kokoro |

They are Python packages, pinned in `pyproject.toml` and `uv.lock`; nothing was installed on the system.
piper-tts is GPL-3.0: fine for this private, undistributed install, but note it before Hugo's code is ever shared.
Only `src/hugo/voice/speech.py` imports the speech libraries, and only the voice service runs it.
Kokoro adds no package: the `kokoro` package needs Python below 3.13 (with torch) and `kokoro-onnx` 0.6.1 below 3.14, and Hugo runs 3.14.
So `speech.KokoroVoice` runs the ONNX model with onnxruntime, phonemizes with the espeak-ng that piper-tts bundles (under Piper's `ESPEAK_LOCK`), and maps espeak's IPA to Kokoro's symbols with misaki 0.9.4's espeak fallback table (Apache-2.0).

## Model files

Downloaded once, by hand, into the gitignored `data/voice/` folder.
`hugo.voice.files` checks every file against these SHA-256 pins before loading, and nothing in Hugo downloads them.

Whisper small.en, CTranslate2 int8-ready, from `Systran/faster-whisper-small.en` at revision `d1d751a5f8271d482d14ca55d9e2deeebbae577f` (MIT, OpenAI's Whisper weights), into `data/voice/whisper-small.en/`:

| File | SHA-256 |
| --- | --- |
| config.json | 666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae |
| model.bin | 62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a |
| tokenizer.json | 929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df |
| vocabulary.txt | ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf |

Piper voice `en_US-ljspeech-high`, from `rhasspy/piper-voices` at revision `614fc090ceb399b07c52e6c9e4c8cc6523a44b9f`, into `data/voice/piper/`.
The voice is trained on the LJ Speech dataset, which is public domain (its MODEL_CARD); the repository is MIT.
It was chosen over the popular `lessac` and `hfc` voices, whose datasets carry research-only or non-commercial licences.

| File | SHA-256 |
| --- | --- |
| en_US-ljspeech-high.onnx | 5d4f08ba6a2a48c44592eed3ce56bf85e9de3dd4e20df90541ae68a8310c029a |
| en_US-ljspeech-high.onnx.json | 7e1f4634af596d83cca997fb7a931ba80b70f8a316a2655ee69c55365e0ace14 |

```bash
cd ~/back-office
W=https://huggingface.co/Systran/faster-whisper-small.en/resolve/d1d751a5f8271d482d14ca55d9e2deeebbae577f
P=https://huggingface.co/rhasspy/piper-voices/resolve/614fc090ceb399b07c52e6c9e4c8cc6523a44b9f/en/en_US/ljspeech/high
mkdir -p data/voice/whisper-small.en data/voice/piper
for f in config.json model.bin tokenizer.json vocabulary.txt; do curl -fL -o data/voice/whisper-small.en/$f $W/$f; done
for f in en_US-ljspeech-high.onnx en_US-ljspeech-high.onnx.json MODEL_CARD; do curl -fL -o data/voice/piper/$f $P/$f; done
uv run hugo voice say "What needs me today?" --out /tmp/hello.wav   # checks the pins, speaks, and hears it back
```

## Voices to pick from (2026-12-16)

Settings lists every installed voice with a sample of the same two first-person sentences, and saves the pick in `state.db` (`owner.voice`); the board names it on each `/speak`, and the voice service loads it from its pinned files the first time.
The default stays LJ until the owner picks another.
`hugo.voice.files.VOICES` holds each voice's pins; only voices whose model card gives a licence that allows this use are listed.
The Piper voices are single-speaker, from `rhasspy/piper-voices` at revision `614fc090ceb399b07c52e6c9e4c8cc6523a44b9f`, in `data/voice/candidates/<voice>/` with their `MODEL_CARD`.

| Voice | Key | Licence (model card) | Size |
| --- | --- | --- | --- |
| en_US-ljspeech-high (default) | ljspeech | Public domain (LJ Speech) | 109 MB |
| en_US-kristin-medium | kristin | Public domain (LibriVox) | 61 MB |
| en_US-joe-medium | joe | CC0 | 61 MB |
| en_US-norman-medium | norman | Public domain (LibriVox) | 61 MB |
| en_GB-cori-high | cori | Public domain (LibriVox) | 109 MB |
| en_GB-jenny_dioco-medium | jenny | Jenny dataset: commercial use allowed if the voice is called "Jenny (Dioco)" | 61 MB |
| en_GB-northern_english_male-medium | northern_english_male | CC BY-SA 4.0 (share-alike) | 61 MB |

Skipped: lessac, hfc, ryan, semaine, l2arctic, and alan (non-commercial or all rights reserved); libritts_r and reza_ibrahim (fine-tuned from the non-commercial lessac); amy, danny, and kusal (no licence on their card).

```bash
cd ~/back-office
P=https://huggingface.co/rhasspy/piper-voices/resolve/614fc090ceb399b07c52e6c9e4c8cc6523a44b9f/en
for v in en_US/kristin/medium en_US/joe/medium en_US/norman/medium en_GB/cori/high en_GB/jenny_dioco/medium en_GB/northern_english_male/medium; do
  name=$(echo $v | awk -F/ '{print $1"-"$2"-"$3}'); mkdir -p data/voice/candidates/$name
  for f in $name.onnx $name.onnx.json MODEL_CARD; do curl -fL -o data/voice/candidates/$name/$f $P/$v/$f; done
done
uv run hugo voice samples   # checks the pins and writes data/voice/samples/<key>.wav
```

### Kokoro voices

Kokoro-82M v1.0 from `hexgrad/Kokoro-82M` at revision `f3ff3571791e39611d31c381e3a41a3af07b4987`: its model card gives Apache-2.0 for the weights, and the voices are in the same Apache-2.0 repository, trained only on permissive or non-copyrighted audio.
The ONNX export and the voice files (raw float32 style tables) come from `onnx-community/Kokoro-82M-v1.0-ONNX` at revision `1939ad2a8e416c0acfeecc08a694d14ef25f2231` (Apache-2.0, based on `hexgrad/Kokoro-82M`), into `data/voice/kokoro/`.
The model is fp32 (326 MB), for clarity over speed; every Kokoro voice shares it.
Voices were picked by the grades in hexgrad's `VOICES.md`: the best two of each of US female, US male, UK female, and UK male.

| File | SHA-256 |
| --- | --- |
| model.onnx | 8fbea51ea711f2af382e88c833d9e288c6dc82ce5e98421ea61c058ce21a34cb |
| config.json (hexgrad's, for the vocabulary) | 5abb01e2403b072bf03d04fde160443e209d7a0dad49a423be15196b9b43c17f |
| voices/af_heart.bin | d583ccff3cdca2f7fae535cb998ac07e9fcb90f09737b9a41fa2734ec44a8f0b |
| voices/af_bella.bin | f69d836209b78eb8c66e75e3cda491e26ea838a3674257e9d4e5703cbaf55c8b |
| voices/am_michael.bin | 1d1f21dd8da39c30705cd4c75d039d265e9bc4a2a93ed09bc9e1b1225eb95ba1 |
| voices/am_fenrir.bin | c27989f741f7ee34d273a39d8a595cc0837d35f5ced9a29b7cc162614616df43 |
| voices/bf_emma.bin | 669fe0647f9dd04fcab92f1439a40eeb4c8b4ab1f82e4996fe3d918ce4a63b73 |
| voices/bf_isabella.bin | 3754352c4aaa46d17f27654ab7518d65b62ad6163a0f55a5f4330c2da2c4e94f |
| voices/bm_george.bin | c4b235a4c1f2cd3b939fed08b899ce9385638b763f7b73a59616c4fc9bd6c9bc |
| voices/bm_fable.bin | f889083196807b4adb15e9204252165f503b8d33d3982e681c52443c49d798f1 |

```bash
cd ~/back-office
K=https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX/resolve/1939ad2a8e416c0acfeecc08a694d14ef25f2231
H=https://huggingface.co/hexgrad/Kokoro-82M/resolve/f3ff3571791e39611d31c381e3a41a3af07b4987
mkdir -p data/voice/kokoro/voices
curl -fL -o data/voice/kokoro/model.onnx $K/onnx/model.onnx
curl -fL -o data/voice/kokoro/MODEL_CARD $K/README.md
curl -fL -o data/voice/kokoro/config.json $H/config.json
curl -fL -o data/voice/kokoro/UPSTREAM_MODEL_CARD $H/README.md
curl -fL -o data/voice/kokoro/VOICES.md $H/VOICES.md
for v in af_heart af_bella am_michael am_fenrir bf_emma bf_isabella bm_george bm_fable; do curl -fL -o data/voice/kokoro/voices/$v.bin $K/voices/$v.bin; done
uv run hugo voice samples
```

### Time to first audio and clarity (2026-12-16)

Replies are not streamed, so time to first audio is the whole synthesis of the reply, measured in the voice service's code on this PC's CPU with gemma4 loaded: one typical sentence ("You have three emails that need you today, and the nightly sort moved forty two."), median of 10 warm runs, and the first run after the service starts.
Word error rate is Whisper small.en hearing the voice read the 27 dev questions, a check that the words come out clearly.

| Voice | Key | Engine | Accent | Licence | Time to first audio (warm) | First use after start | Whisper word error rate |
| --- | --- | --- | --- | --- | --- | --- | --- |
| LJ (default) | ljspeech | Piper | US, female | Public domain | 0.23 s | 0.26 s | 3.4% |
| Kristin | kristin | Piper | US, female | Public domain | 0.06 s | 0.29 s | 2.6% |
| Joe | joe | Piper | US, male | CC0 | 0.05 s | 0.26 s | 3.0% |
| Norman | norman | Piper | US, male | Public domain | 0.06 s | 0.28 s | 4.7% |
| Cori | cori | Piper | UK, female | Public domain | 0.20 s | 0.60 s | 8.1% |
| Jenny (Dioco) | jenny | Piper | UK, female | Any use, credited | 0.05 s | 0.23 s | 2.6% |
| Northern English | northern_english_male | Piper | Northern English, male | CC BY-SA 4.0 | 0.05 s | 0.21 s | 4.7% |
| Heart | kokoro_heart | Kokoro | US, female | Apache-2.0 | 0.46 s | 1.08 s (loads the model) | 3.8% |
| Bella | kokoro_bella | Kokoro | US, female | Apache-2.0 | 0.53 s | 0.78 s | 1.7% |
| Michael | kokoro_michael | Kokoro | US, male | Apache-2.0 | 0.52 s | 0.66 s | 3.4% |
| Fenrir | kokoro_fenrir | Kokoro | US, male | Apache-2.0 | 0.51 s | 0.61 s | 3.8% |
| Emma | kokoro_emma | Kokoro | UK, female | Apache-2.0 | 0.47 s | 0.59 s | 3.8% |
| Isabella | kokoro_isabella | Kokoro | UK, female | Apache-2.0 | 0.53 s | 0.69 s | 6.0% |
| George | kokoro_george | Kokoro | UK, male | Apache-2.0 | 0.56 s | 0.73 s | 3.8% |
| Fable | kokoro_fable | Kokoro | UK, male | Apache-2.0 | 0.51 s | 0.67 s | 3.4% |

Kokoro adds about 0.3 to 0.45 s to a call turn over a medium Piper voice, under 1 s; the first Kokoro reply after the service starts adds about 1 s more, to check and load the model.

## The audio path (2026-12-16)

From the engine to the phone, nothing resamples or encodes the reply: it is a 16-bit mono PCM WAV at the voice's own rate (22,050 Hz for Piper, 24,000 Hz for Kokoro), served as `audio/wav` by the voice service and relayed unchanged by the board, and Settings plays the same files.
Two things did lower quality, and both are fixed:

- Piper scales every reply so its highest sample is full scale, so every sample hit 0 dBFS and the peaks between samples reached +0.05 to +0.56 dBFS, which clip when a phone resamples to 48 kHz. Levels also ranged from -12.6 to -20.7 dBFS RMS between voices. Now `speech.level` scales every reply, from either engine, towards -16 dBFS RMS with its true peak at most -1 dBFS: after, true peaks are -0.9 to -3.4 dBFS, and the voices sit between -16 and -23 dBFS RMS (the quietest have the sharpest peaks, and nothing compresses them). The spectrum is unchanged: it is gain only.
- During a call, the microphone stayed open while the reply played. A phone then plays through its call audio (echo cancelling, narrower band, quieter), which muffles the reply. `board.js` now lets go of the microphone before the reply plays and opens it again to listen; a two-turn call in Chrome with a recorded question showed no live microphone while Hugo spoke.

What remains is the voices themselves: the medium Piper voices put 1 to 6% of their energy above 4 kHz, which is why they sound dull, and Kokoro is the real fix.

## Speech to text: CPU or GPU (2026-12-16)

The plan was to measure faster-whisper on the CPU against whisper.cpp on the GPU (RX 7800 XT) and keep the faster one that is accurate enough.

- The GPU is reachable only from Windows: gemma4 runs in the Windows Ollama, and WSL has no ROCm device (`/dev/kfd`) and no Vulkan driver for the card.
- whisper.cpp publishes no Windows build with Vulkan or ROCm (as of v1.8.4, its releases are CPU, BLAS, and CUDA only), and building one needs the Visual Studio C++ tools, CMake, and the Vulkan SDK on Windows, which were not approved installs.
- So the GPU leg was not measured, and faster-whisper on the CPU runs; `Transcriber` is the one place a GPU backend would plug in.
- Speech to text is under 1 s of a turn of about 5 s (below), so a GPU could save at most about half a second; the model's planning and summary are the bigger part.

faster-whisper, int8 on the 16-thread CPU, on the 27 dev questions read by Piper (word error rate ignores case and punctuation; "3" heard as "three" counts as an error):

| Model | Decoding | Median per question | Slowest | Word error rate |
| --- | --- | --- | --- | --- |
| base.en | greedy | 0.26 s | 0.33 s | 9.6% |
| base.en | beam 5, fixed prompt | 0.26 s | 0.32 s | 6.3% |
| small.en | greedy | 0.63 s | 0.76 s | 7.6% |
| small.en | beam 5, fixed prompt | 0.63 s | 0.71 s | 2.8% |

With gemma4 generating on the GPU at the same time, small.en's median was 0.70 s, so the two do not compete.
Hugo uses small.en with beam 5 and a fixed prompt of Hugo's own words (`speech.PROMPT`), and Whisper's own voice detector drops silence.
Piper reads one question in 0.05 to 0.22 s.

## The planner on spoken questions

`hugo screens eval --spoken` has Piper read each question and Whisper transcribe it, then plans the transcript, on the made-up world.

| Set | First-try valid plans | Correct tools | Refusals handled | Heard word for word | Speaking and hearing per question |
| --- | --- | --- | --- | --- | --- |
| dev, typed (earlier run) | 25/27 (93%) | 23/23 | 4/4 | - | - |
| dev, spoken | 25/27 (93%) | 23/23 | 4/4 | 22/27 | 0.89 s |
| test, spoken (run once, never tuned on) | 13/14 (93%) | 10/11 | 3/3 | 13/14 | 0.81 s |

The 80% first-try gate holds on spoken questions.
Every dev mishearing still planned the right screen ("Breakdown last night's sort", "Any job follow-up sign late on").

## One turn, end to end

Measured in Chrome with a recorded question as the microphone, on the made-up world, with the real worker, gemma4, Whisper, and Piper: from the end of the question to the reply starting to play took 4.9 to 5.4 s over three new questions, down from 9.8 s before the board woke the worker.
Asking the same question again took 2.6 to 3.8 s, probably because the local model reuses its cached prompt.

| Step | Time | How it was measured |
| --- | --- | --- |
| The pause that ends the question | 0.9 s | fixed in `board.js` |
| Upload and speech to text | about 0.8 s | the spoken eval's per-question times |
| The worker noticing the question | under 15 ms | a typed question was already claimed when the board's reply reached the client |
| Planning, fetching, and a summary | 3 s in this turn, 2.3 to 4.3 s on the dev set | the run's duration, and the eval |
| The page noticing the answer | up to 0.7 s | `board.js` looks every 0.7 s |
| Piper reading the reply | about 0.2 s | `hugo voice say` |

The board nudges the worker through `data/worker.wake`, a Unix socket file that only the worker holding the lease listens on (`runtime/wake.py`).
The nudge carries nothing, so a lost one costs only the wait until the worker's regular 5-second look.
The page's 0.7-second look for the answer is now the largest part that is not the model.

## Screens

Made-up data from `tests/board_world.py`, served with `uv run python -m tests.board_demo --worker --voice`.

| State | Desktop | Phone |
| --- | --- | --- |
| Idle | ![](hub-call-idle-dark.png) | ![](hub-phone-call-idle-dark.png) |
| Listening | ![](hub-call-listening-dark.png) | ![](hub-phone-call-listening-dark.png) |
| Thinking | ![](hub-call-thinking-dark.png) | ![](hub-phone-call-thinking-dark.png) |
| Speaking | ![](hub-call-speaking-dark.png) | ![](hub-phone-call-speaking-dark.png) |
