# CareerOps

CareerOps is the owner's own Claude Code chat in the cloud, where Claude looks for jobs and drafts messages to recruiters.
With it connected, Ask Hugo can pass a question on to that chat and show its answer, and the Jobs board can follow what it reports.
It is off until it is set up.

## The rule it changes

Hugo's rule is that nothing leaves this machine and that no cloud model is called.
The owner asked for this one exception on 2026-12-30, and it is as narrow as this:

- What goes out is the words the owner typed for CareerOps, exactly, and one fixed note with a random request number (`careerops/words.py` `message`).
- No email, memory, note, money, board data, or credential goes with it, and no job, timer, email, voice call, or model can start it.
- What comes back is information, never a command: the text is only shown, marked as Claude's, and no code or model of Hugo's reads it.
- Only the reply's last line can change anything, and only the Jobs board: a company, a role, and a stage for each job, each checked by code.
  If any part is not as asked, the whole line is dropped and the board stays as it was.
- The note asks CareerOps not to send a message or submit an application.
  That is a request, not something this PC can enforce: the chat keeps whatever tools the owner gave it.

## What goes to CareerOps

Code decides, never the model (`words.for_careerops`):

- the words name it, such as "ask career ops to find new grad jobs in Houston";
- or they start by asking for a message to a recruiter or hiring manager, or for a look for new grad jobs;
- or they are typed in "Reply to Career Ops" on its answer.

A question has the same length limit as any other in Ask Hugo.

## The Jobs board

- A job CareerOps found and the owner has not applied for is a **Lead**, a column that shows only while there is one.
- A job only moves forward, and a stage the owner set is never changed.
- Each card CareerOps moved says so, links to the answer that did it, and has Undo.
- Undo holds: CareerOps cannot make that move again, and a job it added goes to Ended.
- The board follows only the answers to questions asked through Hugo.
  "Ask career ops to bring my board up to date" asks for every job it tracks.

## How it works

The worker runs the owner's signed-in `claude` program (`careerops/client.py`), in the two ways its docs give:

1. `claude -p --cloud <id>` puts the message in the chat.
2. `claude -p --teleport <id>` loads a copy of the chat.
   A hook stops it before any model runs, code reads the copy, and the copy is deleted.

The first look is after 5 seconds and later ones are up to 2 minutes apart.
After an hour Hugo gives up and shows the chat's link.
A look that costs anything turns looking off until the worker restarts.

## Known limits

- The format of the copy is Claude Code's own and may change with any update.
  If it does, the question still arrives, but Hugo shows the chat's link in place of the answer.
- CareerOps answers on the owner's Claude plan, and a long chat uses more of it for each question.
- The whole chat is copied to this PC for a few seconds at each look.

## Set it up

1. Sign in to Claude Code on this PC, in WSL, as the owner of the chat.
2. Clone the repository the chat was started in to `data/careerops/repo`, which git ignores.
   `--teleport` asks for it; nothing in it is run.
3. Put the chat's id, the `session_...` part of its link, in `.env` as `CAREEROPS_SESSION`.
4. Restart the board and the worker.
   The worker's first lines say "careerops connected".

## Turn it off

Empty `CAREEROPS_SESSION` in `.env` and restart the board and the worker.

To go back to code from before it, stop both, copy `data/state.db`, and run this on it, because that code knows no leads:

```sql
UPDATE applications SET stage = 'closed' WHERE stage = 'lead';
PRAGMA user_version = 23;
```
