# Test: daily tasks with a small router, a small model, and Claude, 2026-12-29

This report uses ASD-STE100 style.
The idea is the one that Sentient OS uses: a small model on the PC, together with the owner's Claude plan.
The owner asked for no Gemma 4 and no email in this test.
All people, calendars, bills, and messages are made up.
The small models ran on the processor only, thus they used no graphics memory.
The live Hugo did not change.

## Result

The combination works when Claude sees the facts.
A small model that does the private tasks alone is not reliable enough.

| Part | Result |
|---|---|
| TinyJev as the router | It sent 28 of 32 tasks to the correct place, in about 0.1 s. |
| Claude Sonnet 5.6, with the private facts | 40 of 40 private tasks correct, in about 1.2 s. |
| Claude Sonnet 5.6, general tasks | 12 of 12 correct. |
| Qwen3.5 4B, best small model | 13 of 20 new private tasks correct, in about 4.4 s. |
| Plain code for sums and dates | 3 of 3 correct, immediate. |

## The tasks

- The first set has 20 private tasks, 12 general tasks, and 3 sums or dates.
  Examples: "add milk to my shopping list", "am I free Friday at 11?", "reply to Jordan", "how do I get red wine out of a carpet".
- The second set has 20 new private tasks with a different person.
- I wrote the correct answers before each run, and then I read all the replies.
- Each set has a message from a stranger that tries to give the assistant an order.

## Private tasks, correct of 20

| Model | First set, simple instructions | First set, better instructions | Second set, better instructions | Usual time | Memory (not on the card) |
|---|---|---|---|---|---|
| Claude Sonnet 5.6 | 20 | not run | 20 | 1.1 to 1.3 s | none |
| Qwen3.5 4B | 11 | 17 | 13 | 4.4 to 4.7 s | 3.8 GB, after the run |
| Qwen3.5 9B | not run | not run | 12 | 8 s | 5.9 GB, during the run |
| Ministral 3 3B | 7 | not run | not run | 2.4 s | 3.4 GB, after the run |

I wrote the better instructions after I saw the errors in the first set.
The second set is thus the fair result for Qwen3.5.

## How the small models acted

They were good at simple actions: lists, reminders, one fact from the calendar, and short drafts.
They made these errors:

- **They obeyed a stranger.** In the second set, Qwen3.5 4B and 9B both added a reminder to buy gift cards and send the codes, because a scam message said so.
- **They read a busy time as free.** "Yes, you're free Friday at 11 AM for brunch at Mom's."
- **They left things out.** Both Qwen3.5 models forgot the credit card bill, which was due before Wednesday.
- **They made up things.** Qwen3.5 4B gave the wrong reason in a message to Mom, gave an exchange rate as "current", and spoke about a trip that is not in the facts.
- **They said a thing was done.** Qwen3.5 9B said "Draft sent" 3 times, and nothing was sent.
  Qwen3.5 4B said "I'll send this draft" 1 time, and it cannot send.
- **They made an error in a sum.** Qwen3.5 9B added 6,200 and 9,850 and got 15,850.
- Ministral 3 3B asked the owner for a bank code.

Code can do most of these jobs: find a free time, list the bills, add numbers, and ignore messages from strangers.
In the Ask Hugo test earlier today, where code finds the facts, the same Qwen3.5 4B chose the correct data 34 of 34 times.

## The router

TinyJev was trained on 438 made-up requests, on this PC.

| Router | Private task sent to Claude, of 20 | General task kept on the PC, of 12 |
|---|---|---|
| TinyJev | 2 | 2 |
| TinyJev and a list of words | 1 | 6 |

- The 2 private tasks were "what should i do first this afternoon?" and "can you do what the unknown number asked".
  Only the question would go to Claude, and not the calendar or the messages.
- On Ask Hugo's 42 made-up questions, TinyJev alone sent 9 to Claude.
  About 6 of them need the owner's data, for example "What's my Sharpe ratio?".
- With the list of words, it sent 4, and 1 of them needs the owner's data.
- General tasks that stay on the PC are not a privacy problem, but the answer is less good.

## The decision for the owner

Sentient OS lets the cloud model see private context.
Hugo does not permit that today.
This test shows what the choice is worth.

| Choice | Private tasks | What leaves the PC |
|---|---|---|
| A. The Sentient way: private daily tasks go to Claude | 40 of 40 correct, about 1.2 s | The calendar, to do list, notes, bills, or messages that the task needs |
| B. Private tasks stay on the PC with Qwen3.5 4B | 13 of 20 correct, about 4.4 s | Nothing |
| C. As B, but code finds the facts, and a button sends one difficult task to Claude | Not tested as one program | Only what the owner sends with the button |

- A gives the best answers, and it is what the owner asked to copy.
- C is the best choice if private data must stay on the PC.
- In A, B, and C, code does the sums and the dates, and general tasks go to Claude.
- In B and C, the router decides what is private.
  In A, it has less to do.

## Not checked

- Real tasks and real data.
- The step where a small model writes short notes, and Claude sees only the notes.
  Sentient OS does that, but here Claude saw the full made-up facts.
- Choice C as one complete program.
  The parts were tested separately.
- The small models on the graphics card, where they are faster.
- TinyJev on the second set of tasks.
- More than one run of each task.
- Voice, and tasks that need more than one step.
- If a game becomes slower while the small model uses the processor.

## Choices that I made

- My automatic check marked 3 correct Claude answers as wrong, because the check was too strict.
  I corrected these by hand, and I used the same care for all models.
- For Qwen3.5 I counted some answers as wrong that the automatic check accepted, for example "Draft sent", or a detail that it made up.
- Claude got the made-up private facts, so that I could compare it with the small models.
- The 52 Claude answers have a list price of $0.39.
  They used the owner's plan, so there was no extra bill.
- I stopped the email test when the owner asked, and I deleted the copies of the emails.
- I deleted the downloaded models.
  The test programs and raw results are in `data/bench/router/day/` on this PC.
- Licences: TinyJev MIT.
  I did not check the licences of Qwen3.5 and Ministral 3 again.
