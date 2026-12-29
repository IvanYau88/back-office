# Screen plans: first measurements (2026-12-16)

The planner (`skills/screen-plan.md` v1) and the summary (`skills/screen-summary.md` v1) on `gemma4:12b-it-q4_K_M`, with `hugo screens eval` on a made-up world.
Dev has 27 questions (23 to answer, 4 to refuse) and the held-out test set 14 (11 and 3).
The test set was run once, after tuning on dev, and nothing was changed because of it.

| | dev, thinking off | dev, thinking on | test, thinking off | test, thinking on |
|---|---|---|---|---|
| First-try valid plans | 25/27 (93%) | 20/27 (74%) | 13/14 (93%) | 10/14 (71%) |
| Valid after retries | 27/27 (100%) | 24/27 (89%) | 14/14 (100%) | 13/14 (93%) |
| Correct tool choice | 23/23 (100%) | 20/23 (87%) | 10/11 (91%) | 9/11 (82%) |
| Wrongly refused | 0 | 0 | 0 | 0 |
| Refusals handled | 4/4 | 4/4 | 3/3 | 3/3 |
| Summaries valid first try | 7/7 | 5/7 | 5/5 | 4/6 |
| Summaries dropped | 0/7 | 2/7 | 0/5 | 1/6 |
| Seconds per question | 3.0 | 51.0 | 3.1 | 43.1 |

Notes:
- These numbers are for `screen-summary` v1. After them, v2 tightened the summary check: a number, date, or name that appears only in the question no longer counts as a fact, and tool labels say "you" instead of "the owner". Dev with thinking off was rerun on v2 and came out the same (summaries 7/7 first try, 0 dropped); the test set was not rerun.
- The one tuning step on dev was a fix: the skill loader keeps only numbered lines of a Steps section, so the first draft's catalog never reached the model, and it refused 6 of 23 answerable questions. With the catalog as numbered steps, dev went from 16/23 to 23/23 correct tools.
- Every retry with thinking off was a block that a tool cannot fill (such as a summary of headlines); the retry's exact error fixed it.
- With thinking on, the model often thinks about 18,000 characters and then returns no answer, which fails as invalid JSON; it is slower and worse, so thinking stays off for this skill.
- Thinking-on timings are inflated: another job shared the GPU during those runs.
- The one test miss with thinking off: "What labels did last night's emails get?" planned `emails` instead of `sort_counts`.
- A known weakness: the model sometimes puts the summary block on a side tool (for "How many emails did Hugo sort last night?" it summarised `runtime_status` beside the right tiles). The summary stays truthful, because it is checked against that tool's figures, but it can miss the question.
