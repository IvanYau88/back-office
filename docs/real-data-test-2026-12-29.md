# Test: real personal data with Claude and a small model, 2026-12-29

This report uses ASD-STE100 style.
On 2026-12-29 the owner agreed that Claude can see personal information for this test.
The report has counts only: no names, amounts, or email text.
The live Hugo did not change, and the test used a copy of its database.

## What went where

| Data | Claude | Small model on the PC |
|---|---|---|
| Job applications (company, role, stage, date) | Yes | Yes |
| Notes | Not in the tasks: 9 of the 11 lines repeat the job applications, and 2 come from email | No |
| Money and email | No | Yes, and the answers were not displayed |
| Calendar and to do list | Hugo has none | Hugo has none |

The question to the owner named calendar, to-dos, notes, and messages.
It did not name money or email, thus those stayed on the PC, with one exception.
When I looked for data to use, I read all 11 note lines and 2 saved facts, and I am also Claude.
Two of the lines were short text from GitHub notification emails, and one fact names a contact.

## Result 1: 15 tasks about the owner's real job applications

| Model | Correct, of 15 | Usual time |
|---|---|---|
| Claude Sonnet 5.6 | 15 | 1.5 s |
| Qwen3.5 4B, processor only | 11 | 4.9 s |

- Code calculated the correct answers from the database, where a task had one correct answer.
  I read the replies to the open tasks.
- Qwen3.5 counted a rejected application as open, and listed 2 companies with news in the last week as silent for more than a week.
  It said that no interview is in the calendar, but no calendar is connected.
  Its plan for the job search told the owner to contact a company that had rejected them.
- Claude did not invent a background for the owner.
  It asked for the facts.
- Claude signed one draft with the name of the owner's account, which the test did not give to it.
  The Claude program probably adds the name from the account.

## Result 2: the router on real questions

Ten of the owner's 17 stored Ask Hugo questions are about money or email.
The other 7 are greetings and microphone tests.

- TinyJev sent 3 of these 10 private questions to Claude, all about money.
  Six of the 10 are about money, thus it failed on half of those.
  It was almost fully certain each time, and wrong.
- It also sent 4 of the 15 job tasks to Claude.
- With the made-up tasks, it sent 2 of 20.
- TinyJev is thus not safe as the only guard for private data.
  The made-up training requests are not sufficiently like the owner's own words.

## Result 3: the 17 real questions, with the small model in Hugo's own Ask path

Here code gets the facts, and the small model only selects the data and writes the sentence.

- For 6 of the 10 private questions it selected the correct data.
- For 2 it selected data for all accounts, and not only for the account in the question.
- For 2 it selected the notes, which was wrong.
  One of these, "What about Roth", is not clear without the question before it.
- No reply had a number that was not in the facts.
- The usual time was about 13 s for each question on the processor.

## Recommendation

Do not use a router model as the guard.
Let a fixed list in code decide which data can leave the PC, because it is simpler and no text can deceive it.
Then there are two choices for Ask Hugo:

| Choice | Jobs, notes, general questions | Money and email questions | Small model |
|---|---|---|---|
| A | Claude | Claude | Not necessary |
| B | Claude | Qwen3.5 4B on the PC, about 13 s, correct data for 6 of 10 | Necessary |

In both, code gets the facts, and the graphics card stays free for Ask Hugo.
A is simpler and probably better, but the owner must agree that Claude sees money and email.
The nightly email sort is a separate job, and this test does not change it.
Both choices change Hugo's rule that no data goes to a cloud model, thus the owner must decide before it is built.

## Not checked

- Claude with the owner's money or email.
- A calendar, a to do list, and messages, because Hugo has none.
- Claude inside Hugo's Ask path.
- More than one run of each task.
- How long Anthropic keeps the text.
  That depends on the settings of the owner's Claude account.
