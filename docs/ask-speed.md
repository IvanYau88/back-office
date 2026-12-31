# How fast Ask Hugo answers (2026-12-30)

Times run from pressing Enter in a browser, on the made-up Hub, with `gemma4:12b-it-q4_K_M` on a Radeon RX 7800 XT.

| | Before | After |
|---|---|---|
| The figures appear | with the reply | about 1.1 s |
| The reply appears, model loaded | 2.2 to 4.3 s, usually 3.6 s | 1.8 to 3.4 s, usually 2.2 s |
| First question after sorting emails | 5.7 s | figures 3.0 s, reply 6.2 s |
| First question with the model not loaded | 12.1 s | figures 4.3 s, reply 10.6 s |

The question sets differ a little, and the last two rows are one try each.
The dev questions (`hugo screens eval --set dev`) gave the same 42 replies, word for word, before and after.

## What changed

- **The figures come first.**
  The job stores what the tools fetched (`questions.found`) before it asks for the reply, and the page shows that card while the reply line says "Working...".
  The reply still shows only once it is checked and stored.
- **The page looks every 200 ms**, not every 700 ms.
- **The next question is made ready.**
  llama.cpp can resume a gemma4 prompt only from a point it saved, and it saves one about 1,024 tokens before the prompt's end.
  So each question read about 1,000 tokens of unchanged instructions again.
  `ModelClient.warm` sends a skill's own text and then filler, which puts the saved point near the end of the instructions.
  Reading the plan's prompt fell from about 1,050 ms to about 360 ms.

The worker warms both skills between batches, only after a question that was read slowly, such as the first one after emails.
It takes about 3 seconds, and a question asked in that time waits for it.
