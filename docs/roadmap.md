# Roadmap

These skills are out of scope for now.
Each one plugs in later as its own skill file, with its own eval and release gate, and follows the same rules: local only, one narrow model decision per call, and code for everything else.
The notes on Inbox Zero come from the [Stage 0 survey](stage0-survey.md).

## Morning briefing

A short daily summary of what triage did and what needs you.
Code collects the counts and the `needs_owner` items from `raw_log`.
The model only writes the wording, and a failed model call falls back to a plain list, so the briefing never goes missing.

## Topics for important mail

Sort important mail by topic, such as recruiting, work, orders, and general, so the owner can see what kind of important mail is waiting.
The owner's topics are already collected as data: an optional `topic` column in `data/eval/emails.csv`, which the eval and `hugo mail export --add` keep but do not use.
For important emails it holds a topic, and for notifications a kind, such as `important` for an order or terms update and `updated` for a status change.
The topic would be a second narrow model decision, made only for mail already labelled important, as one enum answer from the owner's own topic list, with its own eval against that column.

## Reply Zero

Track emails you owe a reply and emails where you are waiting on someone.
What Inbox Zero showed:
- Who sent the last message in a thread is a deterministic check.
- Senders with noreply-style addresses, and senders you never answer after many emails, can be skipped without a model.
- The model only decides whether an open question remains in a thread, as one enum answer.
- Threads should be cut by position: more of the first and latest messages, less of the middle.

Stage 3 already stores thread ids and sender addresses, so this needs no data migration.

## Bulk unsubscribe

Suggest senders to unsubscribe from, ranked by volume and how often you read them.
Hugo's current rules forbid unsubscribing, so this skill would only suggest, and any action would need your explicit approval per sender.
What Inbox Zero showed:
- Per-sender counts from a local cache make the ranking cheap.
  Stage 3 already records them.
- One-click unsubscribe should be sent only when the List-Unsubscribe-Post header asks for it, as RFC 8058 requires.
- Never send a mailto unsubscribe automatically.

## Discord

Notifications that stay vague, such as "3 emails need you, check Hugo", with no sender, subject, or content.

## Stocks

Portfolio metrics computed by code on a schedule, with the model only explaining the numbers.

## Browsing

Fetching web pages for a skill.
Page text is untrusted data, handled like email text.

## Known triage misses

yahoo-triage v9 labels a store's own order confirmation, such as "Ordered 1 item", important, while the owner labels it `receipts_bills`.
It is left on purpose.
A v10 that told the two apart passed the dev gate but hid important alerts on the held-out test set (65 of 70 right and 3 of 16 important emails missed, against 69 and 1 for v9), so v9 stays.
Its runs are kept in `data/eval/runs/` and `data/eval/test/runs/` as `v10-confirmations*` and `test-v10`.
A fix needs a way to separate order confirmations that does not move other automatic mail, checked on both sets.
