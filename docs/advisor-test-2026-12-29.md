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
It got 37 of those correct.
Then I ran 36 new tasks for a new person one time.
I wrote those tasks and their answers before the improvements.
The decrease from 37 of 40 to 21 of 30 suggests that the improvements fitted the first tasks too closely.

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

- With advice, 3 of 4 plans were usable, and 1 had wrong times.
- In 2 tasks the small model worked with no advice, and both plans were poor.
  One was only a list of the meetings.
- In the other 2 tasks, a check that was too strict called Claude, thus there is no result without advice.
- Each plan with advice took 11 to 29 s.

The button is the part of the idea that worked.

## Recommendation

1. Keep the "advisor" idea, but as a button for hard tasks, and not as an automatic repair.
2. Use a stronger daily driver than Qwen3.5 4B.
   The best candidate on this PC is gemma4:12b, loaded only when necessary.
   In Hugo's own Ask test it chose the correct data 34 of 34 times, and no reply was refused (report of 2026-12-19).
3. Before a decision, run these same 36 tasks on gemma4.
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
