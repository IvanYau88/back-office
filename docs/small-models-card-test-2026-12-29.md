# Test: small models and Claude in place of a loaded gemma4, 2026-12-29

This report uses ASD-STE100 style.
The question: can small models do the daily work, and Claude the hard work, so that the graphics card is free?
`gemma4:12b` did not run in this test.
Its numbers come from earlier reports, which are named below.
The live Hugo did not change.

## Result

| Question | Answer |
|---|---|
| Does NanoJev need training on your own data? | Yes. Training made it much better at one job, but a similar model, TinyJev, was better. |
| Can small models and Claude replace gemma4? | Not for email. The small models miss more important email, and private email must not go to Claude. |
| Can Ask Hugo work without the graphics card? | Yes, with Gemma 4 E4B, the model that Sentient OS uses. It needed 5.6 s for each question on the processor. |
| Must gemma4 stay on the graphics card all day? | No. It works for only 20 to 33 minutes a day. |

Recommendation: keep gemma4 for email, unload it after 1 minute, and let new email wait while you use the card.
The email results stay the same, because the model stays the same.

## The graphics card

The card has 16 GB.
Today gemma4 holds 9.6 GB of it, all day and all night (Windows' own counter for the gemma4 process).
I used Hugo's own records for 3 full days to find how long gemma4 works.

| Day | Time that Hugo's jobs ran | Card in use, if gemma4 unloads after 5 minutes | Card in use, if it unloads after 1 minute |
|---|---|---|---|
| 2026-12-16 | 20 min | 332 min | 86 min |
| 2026-12-19 | 19 min | 301 min | 76 min |
| 2026-12-28 | 33 min | 320 min | 93 min |

The two columns on the right are calculated, not measured.
They do not include the 8 to 16 s to load the model (report of 2026-12-28).

There are three ways to free the card:

| Way | What it needs | What it costs |
|---|---|---|
| 1. Unload after 1 minute | One setting (`keep_loaded_minutes = 1`) and a restart of the worker | gemma4 still loads about 60 times a day. A new email can thus take 9.6 GB of the card in the middle of a game. |
| 2. Way 1, and new email waits while the card is busy | A small change in Hugo, which is not built | Email is sorted later. The first question after a break takes 8 to 16 s more. |
| 3. gemma4 for email on the processor only | A change in Hugo, which is not built | About 32 s for each email. Memory is the problem: it used up to 16.7 GB, and Windows had only 1 GB free (report of 2026-12-19). It gave the same answers on the 18 emails that were compared. |

- Way 2 is the best.
- An unload after 5 minutes helps much less, because new email arrives so frequently.
- `ollama stop gemma4:12b-it-q4_K_M` frees the card immediately, but only until the next email.
  Then gemma4 loads again and stays.

## NanoJev, TinyJev, and training on your own data

NanoJev is a 0.6B model with an MIT licence.
Its makers trained it on 10,893 questions from four games, and on no text questions.
Its page does not say that you must train it on your own data, but without that training it did not work in the first test.

### Job 1: is a request private, or can it go to Claude?

I trained on 438 made-up requests that Claude Sonnet wrote.
I tested on the 47 requests from the first test that are not sums or programs.
Of these, 27 are private and 20 are general.

| Router | Correct, of 47 | Private request sent to Claude, of 27 |
|---|---|---|
| NanoJev, as released | 29 | 0 (it kept almost all requests on the PC) |
| NanoJev, trained on 438 | 42 | 2 |
| NanoJev not changed, with a small sorter trained on its output | 44 | 3 |
| TinyJev, as released | 37 | 4 |
| **TinyJev, trained on 438** | **43** | **0** |
| TinyJev not changed, with a small sorter trained on its output | 40 | 4 |
| Word counts, no model, trained on 438 | 39 | 6 |
| A list of words that I wrote, no model and no training | 42 | 3 |

TinyJev with training is the best router so far, because it sent no private request to Claude.
The differences are small: 1 to 4 requests of 47.
With only 60 training requests, the results were worse (33 and 38 correct).
"0 of 27" is not proof.
The true error can be as high as about 1 in 9.
I did not test it again with text that tries to deceive it.

### Job 2: sort email

I trained on your 168 labelled emails, only on this PC.
Each email was scored by a model that did not see it in training (5 rounds).

| Sorter | Correct, of 168 | Important email missed, of 40 | Spam not found, of 51 |
|---|---|---|---|
| gemma4:12b (report of 2026-12-19) | 158 | 1 | 1 |
| Qwen3.5 4B (report of 2026-12-19) | 143 | 8 | 7 |
| Gemma 4 E4B (report of 2026-12-19) | 136 | 11 | 9 |
| TinyJev, trained on your labels | 141 | 2 | 6 |
| Word counts, trained on your labels, no model | 137 | 2 | 6 |
| NanoJev, trained on your labels | 113 | 6 | 13 |

"Missed" means that the sorter did not call an important email important.
The same rule applies to all rows.
Of its 1 missed email, gemma4 hid none: you still saw it.
The trained sorters cannot say "unsure", thus their missed emails would be hidden.

- Training on your labels helped more than a larger small model did.
  TinyJev has 0.6B, and it missed less important email than two 4B models.
- It is still not as good as gemma4.
- Simple word counts were almost as good as TinyJev.
  A published test on one person's inbox (arXiv 2611.21393) found the same.
  I read only its summary.
- More labels can help.
  The makers of Kev, a similar model, saw no clear gain with 400 examples and a clear gain with about 1,000.
  You have 168 in this set.
- The scores can be too good, if the same sender occurs in more than one round.
  I did not check that.
- gemma4 also has an advantage: its instructions were set with these same 168 emails.

## Sentient OS and similar small models

Sentient OS runs only on a Mac.
It uses Gemma 4 E4B on the computer for the daily reading, at 3 AM or when the computer is idle.
It uses your own ChatGPT or Claude for the hard work.
That is your idea, but it sends some private content, such as reply drafts, to a cloud service.
Hugo's rules do not permit that.

I ran E4B and two similar models on Ask Hugo's 42 made-up questions, with the processor only.

| Model | Correct data shown, of 34 | Replies stopped by the checks, of 34 | Time for each question | Memory, not on the card |
|---|---|---|---|---|
| gemma4:12b on the card (report of 2026-12-19) | 34 | 0 | 4.4 s | 9.6 GB on the card |
| **Gemma 4 E4B, processor** | 33 | 1 | 5.6 s | about 7.1 GB |
| Ministral 3 3B, processor | 32 | 1 | 8.1 s | about 4.1 GB |
| Qwen3.5 4B, processor | 34 | 1 | 11.8 s | about 4.3 GB |

- The memory is one measurement, 60 s after the start.
  It can become higher: E4B used up to 14.9 GB in the email test of 2026-12-19.
- I read all the replies.
  Some wrong replies passed the checks.
  Ministral said "I don't have records of emails sorted last night", and there were 8.
  E4B said "My Sharpe ratio" about your account.
- The data under the reply comes from code, so it is correct when the model chose the correct data.
- The report of 2026-12-28 tried 31 small models on email.
  All 29 that ran hid at least 1 important email.

## Is small models and Claude more efficient?

- For private daily work, Claude cannot help, because of the privacy rule.
  Email, money, jobs, and notes are almost all of Hugo's daily work.
- For general questions and writing, Claude is better and uses no part of the card.
  In the first test it was correct on 21 of 21 questions, in about 1 s.
- The best arrangement is thus three parts:
  1. gemma4 for email, loaded only when there is work and the card is free.
  2. A small model on the processor for Ask Hugo while you use the card.
     This is optional.
  3. Claude for general questions, only when you press a button.
     You have not decided this yet.

## Not checked

- `gemma4:12b` in this test, on your instruction.
- The change that lets email wait while you use the card.
  It is not built, and the times are calculated.
- If a game becomes slower while a small model uses the processor.
- Electrical power.
- The held-out email test set.
  I did not use it.
- Training with a different random start.
  Each training ran one time.
- Training on the graphics card.
  On the processor, one email round took about 11 minutes, with two trainings at the same time.
- Kev, because its makers show training only on NVIDIA cards.
- Real requests.
  Claude wrote the training requests, and I wrote the test requests.

## Choices that I made

- The email training stayed on this PC, and I deleted the copy of the emails after the test.
- I ran the small models on the processor only, because a second model on the card can push out gemma4.
- I deleted all the models that I downloaded.
- Licences: NanoJev MIT, Kev Apache-2.0, Sentient OS AGPL-3.0 (I read about it and used no code from it).
- The training programs and raw results are in `data/bench/router/small/` on this PC, and not in the repository.
- The use of your Claude plan was small: 5 calls to write the training requests.
