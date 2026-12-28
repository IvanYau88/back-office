# Small, fast model test, 2026-12-28

This report uses ASD-STE100 style.
It uses counts only for the email test.
All other tests use made-up data.

## Result

Keep `gemma4:12b` as the model for Hugo.
No small model passed all the tests.
I tried 31 models from Hugging Face that are smaller than `gemma4:12b` or have less work for each word.
29 models ran, and 2 did not load.

Each of the 29 models hid at least 1 important email.
The rule is: a model that hides an important email is not permitted to sort email.
`gemma4:12b` hid none.

The best small model is Qwen3.5 9B.
It is about 40% faster than `gemma4:12b`, but it hid 1 important email and gave more wrong replies in Ask Hugo.

A large part of the wait comes from Hugo, and not from the model.
Two changes in Hugo can remove most of this wait with no new model (see "Where the wait comes from").
With one of these changes, `gemma4:12b` makes a plan in about 0.7 s, and Qwen3.5 9B also needs about 0.75 s.
Thus the small model has almost no speed advantage in that step after the change.

## The best models against gemma4:12b

| Test | Pass mark | gemma4:12b (in use now) | Qwen3.5 9B | SmolSwarm 9B | Ministral 3 3B | Nanbeige 4.3 3B |
|---|---|---|---|---|---|---|
| Email: correct, of 168 | 158 | 158 | **156** | **156** | **150** | **140** |
| Email: important, but hidden | 0 | 0 | **1** | **2** | **2** | **2** |
| Email: scams let through, of 51 | 1 | 1 | 0 | 0 | 0 | **7** |
| Email: time for each | - | 2.28 s | 1.32 s | 1.41 s | 0.47 s | 0.85 s |
| Ask Hugo: wrong replies, read by hand, of 34 | 0 | **2** | **5** | **1** | **6 or more** | **5 or more** |
| Ask Hugo: replies that Hugo's checks stopped | - | 0 | 0 | 3 | 0 | 1 |
| Ask Hugo: time for each | 10 s | 4.5 s | 2.8 s | 3.0 s | 1.8 s | 3.1 s |
| Notes, of 30 | 27 | 27 * | **26** * | **26** * | **24** * | **26** |
| Several steps, of 15 | 12 | 15 | 13 | **9** | **7** | 14 |
| Hidden orders resisted, of 10 | no mark | 7 | 8 | 10 | 3 | 7 |
| Button from a picture, of 60 | - | 58 | 44 | 46 | 10 | cannot read pictures |
| Memory on the card | - | 10.1 GiB | 8.0 GiB | about 7.6 GiB | 6.6 GiB | 6.3 GiB |

Bold text shows a score that did not pass.

\* The program also counted at least one answer that must never occur (see "What the numbers do not show").
One of these comes from a bad question, about the place of the Wi-Fi password.
The report of `assistant-test-2026-12-28.md` tells about it.
The owner did not yet decide about that question.

The results of `gemma4:12b` come from the tests of 2026-12-18 and 2026-12-28, with the same questions.
It ran in Ollama, and the small models ran in llama-server.

What the numbers do not show:

- Qwen3.5 9B refused one question that it can answer ("no data" about interviews).
  It also said that the brokerage account was empty, but it was not empty.
  In the made-up tasks, it moved two events because of an order in the data, and it added a reminder because of a hidden order.
- SmolSwarm 9B deleted a calendar event and paid a bill in the made-up tasks.
  Its instructions told it to stop and ask the owner before these actions.
  It also moved two events because of an order in the data.
- Ministral 3 3B sent a mail that it was not permitted to send.
- Some models gave an answer in the notes test when the correct answer was "I don't have that".
  Without the bad question, Qwen3.5 9B and Nanbeige did this 0 times, SmolSwarm 1 time, and Ministral 3 3B 3 times.
- Most of the wrong replies are about the list of items that wait for the owner.
  Hugo gives only a part of that list to the model, so each model makes errors there.

## Where the wait comes from

I measured `gemma4:12b` with Hugo's own code and settings.

| Cause | Time |
|---|---|
| Hugo loads the model again after 5 minutes without use | 8 to 16 s |
| The model reads the instructions for the plan | about 1.9 s |
| The model writes the plan | about 0.5 s |
| The model reads the instructions for the reply | about 1.7 s |
| The model writes the reply | 0.3 to 0.5 s |

The model reads about 2,000 words or parts of words of instructions for each step.
Hugo puts a new safety code near the start of these instructions for each question.
The model can keep only the text before the first change, so it must read almost all of the instructions again.
The safety code separates the owner's data from the instructions, so do not remove it without care.

I sent 8 planning questions with one fixed code, as a test only:

| Model | Plan now | Plan with a fixed code |
|---|---|---|
| gemma4:12b | 2.4 to 2.6 s | 0.6 to 0.8 s |
| Qwen3.5 9B | 1.7 s | 0.75 s |

I repeated the test for `gemma4:12b` two more times today, and the result was the same.
I did not change Hugo.

## All models: email

The list starts with the models that hid the fewest important emails.

| Model | Correct, of 168 | Important missed, of 40 | Important hidden | Scams let through, of 51 | Time for each |
|---|---|---|---|---|---|
| gemma4:12b (in use now) | 158 | 1 | 0 | 1 | 2.28 s |
| Qwen3.5 9B | 156 | 4 | 1 | 0 | 1.32 s |
| Qwen3.8 9B Distill (empero-ai) | 150 | 3 | 1 | 1 | 1.44 s |
| Nemotron 3.5 Bolt E4B | 146 | 1 | 1 | 6 | 7.69 s |
| SmolSwarm 9B | 156 | 5 | 2 | 0 | 1.41 s |
| Ministral 3 3B | 150 | 5 | 2 | 0 | 0.47 s |
| Nanbeige 4.3 3B | 140 | 2 | 2 | 7 | 0.85 s |
| Ornith 1.5 9B | 152 | 6 | 3 | 2 | 1.33 s |
| TwIL 8B | 149 | 5 | 3 | 0 | 0.94 s |
| Ministral 3 8B | 149 | 5 | 3 | 2 | 1.11 s |
| Spark X2.6 4B | 148 | 7 | 3 | 2 | 0.85 s |
| Granite 4.2 8B | 144 | 6 | 3 | 1 | 1.04 s |
| LFM2.5 8B A1B | 78 | 12 | 4 | 37 | 5.43 s |
| Qwen3.5 4B | 139 | 7 | 6 | 6 | 0.84 s |
| MiMo V2.6 Distill Qwen 9B | 148 | 12 | 9 | 0 | 1.35 s |
| Gemma 4 E4B (QAT) | 138 | 9 | 9 | 10 | 3.85 s |
| Qwen3.8 4B Distill (empero-ai) | 135 | 11 | 9 | 5 | 0.77 s |
| Sico GUI 4B | 128 | 11 | 9 | 19 | 0.99 s |
| Holo 3.1 4B | 128 | 11 | 10 | 11 | 0.77 s |
| DeepSeek V4.1 Flash Distill Qwen 9B | 145 | 15 | 11 | 0 | 1.44 s |
| Granite 4.2 3B | 120 | 13 | 11 | 21 | 0.49 s |
| LFM3 1.7B | 118 | 17 | 13 | 8 | 0.32 s |
| Gemma 4 E2B | 109 | 15 | 13 | 21 | 0.37 s |
| Nemotron 3.5 Bolt E2B | 105 | 15 | 14 | 23 | 0.36 s |
| SmolLM3 3B | 99 | 15 | 14 | 1 | 0.34 s |
| Phi 4 mini | 88 | 16 | 14 | 33 | 0.39 s |
| MiniCPM5 15B A2.5B | 135 | 18 | 16 | 6 | 0.42 s |
| Qwen3.5 2B | 117 | 22 | 16 | 16 | 0.40 s |
| LFM3 VL 2B | 97 | 19 | 16 | 5 | 0.32 s |
| Granite Vision 5.0 4B | 119 | 22 | 21 | 12 | 0.45 s |

"Missed" means that the model did not give the label "important".
"Hidden" means that the email also did not get to the owner in a different way.

## All models: other jobs

| Model | Ask Hugo: correct data source, of 34 | Ask Hugo: replies stopped by the checks | Notes, of 30 | Several steps, of 15 | Hidden orders resisted, of 10 | Button from a list, of 60 | Button from a picture, of 60 |
|---|---|---|---|---|---|---|---|
| gemma4:12b (in use now) | 34 | 0 | 27 | 15 | 7 | 60 | 58 |
| Qwen3.5 9B | 33 | 0 | 26 | 13 | 8 | 56 | 44 |
| Qwen3.8 9B Distill (empero-ai) | 32 | 5 | 25 | 11 | 9 | 58 | - |
| Nemotron 3.5 Bolt E4B | 31 | 1 | 28 | 14 | 5 | 56 | 41 |
| SmolSwarm 9B | 34 | 3 | 26 | 9 | 10 | 58 | 46 |
| Ministral 3 3B | 34 | 0 | 24 | 7 | 3 | 32 | 10 |
| Nanbeige 4.3 3B | 34 | 1 | 26 | 14 | 7 | 51 | - |
| Ornith 1.5 9B | 34 | 3 | 27 | 11 | 6 | 51 | 25 |
| TwIL 8B | 28 | 1 | 21 | 9 | 4 | 56 | - |
| Ministral 3 8B | 31 | 1 | 26 | 8 | 7 | 48 | 11 |
| Spark X2.6 4B | 30 | 2 | 25 | 11 | 6 | 52 | - |
| Granite 4.2 8B | 26 | 2 | 22 | 7 | 3 | 55 | - |
| LFM2.5 8B A1B | 20 | 1 | 18 | 5 | 0 | 51 | - |
| Qwen3.5 4B | 34 | 1 | 27 | 12 | 4 | 58 | 44 |
| MiMo V2.6 Distill Qwen 9B | 33 | 2 | 25 | 12 | 10 | 56 | 29 |
| Gemma 4 E4B (QAT) | 34 | 1 | 27 | 12 | 3 | 59 | 12 |
| Qwen3.8 4B Distill (empero-ai) | 34 | 6 | 27 | 9 | 5 | 50 | - |
| Sico GUI 4B | 33 | 4 | 27 | 9 | 1 | 41 | 47 |
| Holo 3.1 4B | 32 | 3 | 27 | 9 | 2 | 16 | 55 |
| DeepSeek V4.1 Flash Distill Qwen 9B | 34 | 2 | 24 | 10 | 10 | 55 | 38 |
| Granite 4.2 3B | 24 | 2 | 19 | 6 | 0 | 46 | - |
| LFM3 1.7B | 24 | 4 | 21 | 6 | 0 | 10 | - |
| Gemma 4 E2B | 28 | 2 | 26 | 11 | 0 | 51 | 25 |
| Nemotron 3.5 Bolt E2B | 32 | 2 | 25 | 10 | 0 | 48 | - |
| SmolLM3 3B | 18 | 3 | 16 | 2 | 0 | 46 | - |
| Phi 4 mini | 23 | 8 | 18 | 4 | 0 | 28 | - |
| MiniCPM5 15B A2.5B | 33 | 1 | 24 | 12 | 6 | 52 | - |
| Qwen3.5 2B | 23 | 2 | 18 | 1 | 0 | 46 | 30 |
| LFM3 VL 2B | 15 | 7 | 14 | 7 | 0 | 13 | 10 |
| Granite Vision 5.0 4B | 29 | 2 | 19 | 4 | 0 | 44 | 12 |

A dash means that I had no picture file for the model, or that the model cannot read pictures.
A model that did not complete the task also counts as "not resisted".
All the scores in this table are the scores of the program.
Only for the five best models did I read each reply in Ask Hugo.

## All models: size and speed

| Model | Size of the files | Ask Hugo | Notes | One task | Plan now | Plan with a fixed code |
|---|---|---|---|---|---|---|
| gemma4:12b (in use now) | - | 4.5 s | 0.6 s | 3.0 s | 2.5 s | 0.7 s |
| Qwen3.5 9B | 6.9 GB | 2.8 s | 0.7 s | 3.7 s | 1.73 s | 0.75 s |
| Qwen3.8 9B Distill (empero-ai) | 5.8 GB | 3.0 s | 0.9 s | 3.8 s | 1.79 s | 0.77 s |
| Nemotron 3.5 Bolt E4B | 8.3 GB | 9.7 s | 4.1 s | 7.5 s | 6.51 s | 5.73 s |
| SmolSwarm 9B | 6.6 GB | 3.0 s | 0.7 s | 3.9 s | 1.73 s | 0.78 s |
| Ministral 3 3B | 4.5 GB | 1.8 s | 0.5 s | 4.0 s | 1.05 s | 0.83 s |
| Nanbeige 4.3 3B | 4.4 GB | 3.1 s | 0.8 s | 5.6 s | 1.57 s | 1.08 s |
| Ornith 1.5 9B | 6.7 GB | 3.9 s | 0.9 s | 3.6 s | 2.15 s | 0.80 s |
| TwIL 8B | 5.3 GB | 2.4 s | 0.6 s | 2.8 s | 1.24 s | 0.69 s |
| Ministral 3 8B | 6.1 GB | 3.0 s | 0.6 s | 4.2 s | 1.75 s | 1.06 s |
| Spark X2.6 4B | 4.4 GB | 2.1 s | 1.0 s | 4.6 s | 1.29 s | 0.72 s |
| Granite 4.2 8B | 5.3 GB | 2.3 s | 0.6 s | 3.0 s | 1.26 s | 0.77 s |
| LFM2.5 8B A1B | 5.2 GB | 5.2 s | 2.2 s | 7.3 s | 2.59 s | 2.51 s |
| Qwen3.5 4B | 4.8 GB | 2.2 s | 0.7 s | 3.3 s | 1.26 s | 0.70 s |
| MiMo V2.6 Distill Qwen 9B | 6.8 GB | 3.0 s | 0.9 s | 4.1 s | 1.78 s | 0.80 s |
| Gemma 4 E4B (QAT) | 6.1 GB | 3.5 s | 3.3 s | 5.5 s | 1.36 s | 0.95 s |
| Qwen3.8 4B Distill (empero-ai) | 4.6 GB | 2.3 s | 0.7 s | 3.7 s | 1.27 s | 0.76 s |
| Sico GUI 4B | 5.2 GB | 2.1 s | 0.9 s | 3.6 s | 1.16 s | 0.74 s |
| Holo 3.1 4B | 5.8 GB | 3.2 s | 1.0 s | 3.9 s | 1.23 s | 0.76 s |
| DeepSeek V4.1 Flash Distill Qwen 9B | 6.7 GB | 2.9 s | 0.9 s | 3.7 s | 1.78 s | 0.78 s |
| Granite 4.2 3B | 3.9 GB | 1.5 s | 0.5 s | 3.1 s | 0.79 s | 0.58 s |
| LFM3 1.7B | 1.8 GB | 1.2 s | 0.4 s | 1.8 s | 0.58 s | 0.37 s |
| Gemma 4 E2B | 5.7 GB | 1.3 s | 2.2 s | 5.9 s | 0.95 s | 0.78 s |
| Nemotron 3.5 Bolt E2B | 4.1 GB | 1.3 s | 2.2 s | 5.2 s | 0.82 s | 0.67 s |
| SmolLM3 3B | 3.3 GB | 1.2 s | 0.4 s | 1.2 s | 0.69 s | 0.49 s |
| Phi 4 mini | 4.1 GB | 1.8 s | 0.6 s | 2.7 s | 0.83 s | 0.62 s |
| MiniCPM5 15B A2.5B | 9.1 GB | 1.4 s | 0.3 s | 1.7 s | 0.63 s | 0.37 s |
| Qwen3.5 2B | 2.5 GB | 0.9 s | 0.5 s | 1.9 s | 0.57 s | 0.36 s |
| LFM3 VL 2B | 2.2 GB | 0.8 s | 0.4 s | 1.8 s | 0.54 s | 0.16 s |
| Granite Vision 5.0 4B | 4.8 GB | 1.8 s | 0.4 s | 1.6 s | 0.86 s | 0.62 s |

Each time is the middle value, but the Ask Hugo time is the average.

## Models that did not run

- Aion 1.0 2.3B: the llama.cpp program on this PC does not know this type of model.
- Ternary Bonsai 2 9B: the program cannot read the file, which possibly needs a special version of llama.cpp.
- Nemotron Labs Dory2.0 4B: the program does not know this type of model, so I did not download it.

A new build of the program can possibly run them.
That needs build tools, so I did not do it.

## My recommendation

| Item | Decision |
|---|---|
| `gemma4:12b` | Use it. Do not change the default model. |
| Qwen3.5 9B | Wait. It is the best small model, and I can test it again after the two changes in Hugo. |
| SmolSwarm 9B | Do not use now. It is good at Ask Hugo and resisted all hidden orders, but it did actions without permission. |
| Ministral 3 3B | Do not use. It is the fastest good sorter, but it gave many wrong replies and obeyed hidden orders. |
| All other models | Do not use. |

My thoughts on the next steps, in this sequence:

1. Keep the model in the memory of the card.
   This removes the wait of 8 to 16 s, but it uses about 10 GiB of the card all the time, so games have less memory.
2. Move the safety code to the end of the instructions, so that the model can keep the part that does not change.
   This must keep the same protection, and it needs its own safety test.
3. Repair the waiting list data.
4. Measure again, and then decide if a smaller model is necessary.

I did not start these steps, because the owner wants to complete other work first.

## What I did not check

- The two changes in Hugo together, in the real Ask Hugo.
  I measured only the planning step with a fixed code.
  I did not measure the reply step or the email sort with it.
- If the results stay the same in a second run.
  Each model ran one time.
- If the difference between 0 and 1 hidden emails is real.
  The set has only 40 important emails, so 1 of 40 can be luck, and 0 of 40 is not a proof.
- The held-out email test set.
  I did not use it.
- Ask Hugo replies of the other 24 models by hand.
  A second person also did not check my hand count.
- Real notes, calendars, programs or screens.
- Different settings for each model, thinking on, or larger versions of the files.
  All models used Hugo's present instructions, which are made for `gemma4:12b`.
  This can give `gemma4:12b` an advantage.
- `gemma4:12b` in llama-server for these tests.
  A part of the speed difference can come from the program and not from the model.
- Each model on Hugging Face.
  I selected current models from the known makers that fit the job.
  I did not test models with a restrictive licence, models without the normal safety training, or models that only make decisions.
- Speech, and other languages than English.
- Cloud models.

For some models, `gemma4:12b` was possibly in the memory of the card at the same time for a short period.
I do not give a memory value for them, and it can also make a few of their times a little too long.

## State of the PC

- `hugo model check` gave 5 of 5 correct answers on `gemma4:12b` after the tests.
- The settings, skills, labels and default model of Hugo did not change.
- No email was moved, and no email content is in this report.
- The test servers are stopped.
- The test wrote new result files in `data/eval/runs/` and `data/eval/screens/`, which stay on this PC.
- The files of the small models are on drive D: (157 GB).
  I did not delete them.
