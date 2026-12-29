# Ask Hugo: first-person replies and small talk (2026-12-16)

Ask Hugo now answers like an assistant.
Small talk gets a fixed first-person reply from code, with no model call.
Every other answered question gets a reply from the local model (`skills/screen-reply.md` v1), written from everything the plan's tools fetched and checked by code: every number, date, and name must be in that data, and it never says "Hugo".
The planner is `skills/screen-plan.md` v2: the summary block is gone, because the reply replaces it, and it has an example for "the latest email".

Measured with `hugo screens eval` on `gemma4:12b-it-q4_K_M`, thinking off, on a made-up world, through `screens.answer.answer_question`, the same path the worker runs.
Dev grew from 27 to 37 questions: 4 small talk, 3 about the latest email, and 3 conversational ones.
The test set grew from 14 to 18 (2 small talk, 1 latest email, 1 conversational), written before it was run; it was run once and nothing was changed because of it.

| | dev, first 27 | dev, all 37 | test, all 18 (run once) |
|---|---|---|---|
| First-try valid plans | 26/27 | 36/37 (97%) | 18/18 (100%) |
| Valid after retries | 27/27 | 37/37 | 18/18 |
| Correct tool choice | 23/23 | 29/29 | 12/13 (92%) |
| Refusals handled | 4/4 | 4/4 | 3/3 |
| Small talk answered by code | - | 4/4 | 1/2 |
| Replies valid first try | 22/23 | 28/29 (97%) | 11/13 (85%) |
| Replies dropped after retries | 0/23 | 0/29 | 0/13 |
| Seconds per question | 4.2 | 3.8 | 3.8 |

Notes:
- Seconds per question include the second model call for the reply; small talk takes no time. Before, without a reply on most questions, it was 3.0 s.
- Tuning on dev: the first run missed "Thanks, that's great!" (the small-talk words lacked "that's"), and "Which interviews do I have coming up?" planned `waiting`. Adding the words, and restoring the planner's pipeline example in place of the "money over time" one, fixed both.
- Test misses, reported and not tuned on: "Is this thing on?" is not in the small-talk words, so the planner refused it as unclear; "What labels did last night's emails get?" planned `emails` instead of `sort_counts`, the same miss as the first measurement.
- Example replies on the made-up world: "Your latest email is from Prize Desk about claiming a reward. It is labeled as a promo and does not need you." and "I sorted 8 emails last night and sent 1 to you."
- A reply may now name an email's sender and subject, from what triage stored, and a call speaks it.
