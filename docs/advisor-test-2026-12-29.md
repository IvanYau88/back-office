# Test: a small daily driver with Claude as the advisor, 2026-12-29

This report uses ASD-STE100 style.
The owner's idea: the small model does the daily work, and Claude only gives advice.
All people and data are made up.
No Gemma 4 ran in this test, and the live Hugo did not change.

## Result

Claude was called for only 1 of 36 new daily tasks.
But that does not show that the small model is good enough.
It was wrong on 9 of 30 private tasks, and the checks in code did not see those errors.

| Setup | Private tasks correct, of 30 | General tasks correct, of 6 | Usual time |
|---|---|---|---|
| Qwen3.5 4B drives, code gets facts and checks, Claude advises | 21 | 4 | 4.4 s |
| Qwen3.5 4B alone, all facts in one prompt | 22 | 6 | 4.2 s |
| Claude does the task | 30 | 6 | 1.5 s |

If Claude gave advice each time that the small model was wrong, it would be necessary for about 1 in 3 private tasks.
That is not an advisor.

## How the test program worked

1. Qwen3.5 4B, on the processor, chose 1 of 15 tools.
2. Code got the facts, and wrote the answer itself for lists, reminders, bills, sums, and free times.
3. For the other tasks, the small model wrote the reply.
4. Code checked the reply: numbers that are not in the facts, things left out, "I sent it", and orders from strangers.
5. After 3 bad replies, Claude got the request, the facts, and the reason, and gave a short hint.
6. The small model wrote the last answer.

I improved the program on 40 tasks from the earlier tests.
After that, all 40 passed the automatic check for key words, but I found at least 3 wrong when I read them.
Then I ran 36 new tasks for a new person one time.
I wrote those tasks and their answers before the improvements.
On the new tasks, 26 of 30 private tasks passed the same automatic check, and 21 were correct when I read them.
The improvements thus helped the first tasks more than new ones.

## The errors

| Error | Number | Example |
|---|---|---|
| The small model chose the wrong tool | 2 | "who fixes the heating" got general advice, and not the name in the notes |
| Code gave the wrong facts | 2 | It gave running miles for a question about coffee, and did not search the messages for the soccer field |
| The words were wrong or made up | 5 | "I can't borrow your blue jacket", when the friend asked to borrow the owner's |

- Code did not see any of these 9 errors.
- The 1 call to Claude started because code did not accept a numbered list, thus it was a false alarm.
  After the advice, the reply still said that a person must bring the sheets, when that person asked the owner to bring them.
- The errors of the small model alone were different: 2 wrong free times, a hotel in the list of bills, and a suggestion to make the transfer that a scam message asked for.
- The program with code did what the scam message asked 0 times.
  Its free times and bills were all correct.

## The "Get advice" button on hard tasks

I used 4 planning tasks, such as "plan the rest of my week".
I read each plan and compared it with points that I wrote before the run.

| Task | Plan with advice | Plan without advice |
|---|---|---|
| Plan today | Has all the points | Only a list of the meetings |
| "What can wait and what can't" | Clear, but leaves out 2 bills and the passport photo | Confusing |
| Plan tomorrow | Good order, but leaves out the gas bill | No result |
| Plan the rest of the week | Wrong times, and a bill is paid after its due date | No result |

- "No result" means that a check called Claude also in the run without the button.
  That check was wrong: it wanted the word "Biscuit's", and the model wrote "Biscuit".
- Because of the same bad check, the last two plans had the status "needs the owner".
  In the real Hugo, the owner would not see them as a finished answer.
- Each plan with advice took 11 to 29 s.

Advice made the plans better, but the small model still dropped items from it.

## Recommendation

Keep the advisor idea as a button for hard tasks, and not as an automatic repair.
The daily driver must be better than Qwen3.5 4B is today.
There are two ways:

| Way | Evidence | Cost |
|---|---|---|
| A. gemma4:12b drives, and loads only when necessary | In Hugo's own Ask test it chose the correct data 34 of 34 times, and no reply was refused (report of 2026-12-19). It has not done these 36 tasks. | It uses about 9.6 GB of the card while it is loaded |
| B. Train Qwen3.5 4B on about 1,000 examples | None yet | Work to make the examples, and it is not known if the AMD card can do the training |

The smallest next step is to run the same 36 tasks on gemma4.
I did not do that, because the owner asked for no Gemma 4.

## Not checked

- gemma4:12b on these tasks.
- Real data.
- More than one run of each task.
- A small model that is trained on examples.
- If the owner sees the errors in drafts before they send them.

## Choices that I made

- I read all the replies.
  I counted a reply as wrong if it had a detail that was not true, also when the main point was correct.
  The automatic check, which looks only for key words, gives 26 of 30 private tasks for the program and 25 of 30 for the small model alone.
- Claude Sonnet 5.6 was the advisor.
  The list price of all its advice in the new tasks was $0.06, on the owner's plan.
- The programs and raw results are in `data/bench/router/advisor/` on this PC.
- I deleted the downloaded model.
