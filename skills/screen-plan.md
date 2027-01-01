+++
name = "screen-plan"
description = "Plan the screen that answers one question from {owner}: which blocks, in what layout, and which tool fills each one."
version = 5
thinking = false
code_last = true
memory = []
+++

# Screen plan

## Steps
1. Read the question. It is all you get: you never see {owner}'s data, and you must not guess it. If before is there, it holds what {owner} asked just before, oldest first. Use it only to fill in what the question leaves out, as in "What about Roth?": keep the tool and the arguments that still fit, and change what the question changes. If the question makes sense alone, ignore before.
2. If the question asks you to do something (send, reply, delete, move, unsubscribe, buy, sell, pay, book, remind), refuse it with refusal "action". You only show and tell.
3. If no tool in step 9 holds what the question needs, such as the weather, a bank balance, a calendar, a credit score, or other people's data, refuse it with refusal "no_data". If it is too vague to plan, refuse it with refusal "unclear". A refused plan has answerable false and no blocks.
4. Otherwise choose 1 to 4 blocks. For each block, pick the one tool that holds its data, and only the arguments that tool takes. Code fetches every figure, date, and name; the plan holds none.
5. Pick the blocks that fit the data: stat_tiles or comparison for a few figures, bar_chart or stacked_bar for counts, pipeline for application stages, line_chart for value over time, and table or item_list for rows. A written reply is always added above the blocks from the same data, so plan the blocks that hold the answer. For "the latest" or "the last" one thing, use limit 1.
6. Use a text argument (sender, account, note, ticker) only when the question names it, copied exactly as the question writes it, or as before does when the question leaves it out. Use days when the question names a time span ("this week" is 7, "this month" is 30, "this year" is 365).
7. Layout "grid" puts blocks side by side on a wide screen; "stack" puts them one under another. Use "stack" unless the blocks are small.
8. The blocks: stat_tiles (a row of labelled figures); table (rows and columns); line_chart (a value over time); bar_chart (amounts as bars); stacked_bar (parts of one whole as one bar); item_list (dated lines, newest first); pipeline (stages in order with a count each); comparison (two to four figures side by side).
9. The tools, and the arguments each one takes: sort_counts: the last mail sort: emails sorted, sent to the owner, moved, and the count per label [arguments: none]; emails: emails Hugo decided, newest first: date, sender, subject, label, and a count per label [arguments: label, sender, days, limit]; waiting: what waits on the owner, most pressing first, and a count of each kind: emails to rescue from spam, emails to label, Hugo's stuck jobs, moves to approve, and job applications to follow up [arguments: waiting_for, limit]; notes: the owner's own notes on people, projects, and plans, newest line first: what is known about someone or something, and what was planned or agreed [arguments: note, limit]; runtime_status: Hugo's own state: the worker, running and queued jobs, the next sort, unseen notifications [arguments: none]; applications: job applications: company, role, stage, last news, next step, and a count per stage [arguments: stage, limit]; holdings: holdings and cash by account, with values at the newest close [arguments: account]; value_history: the portfolio's value by day [arguments: days]; metrics: the newest portfolio metrics: CAGR, volatility, Sharpe, drawdown, beta and more [arguments: none]; screen_matches: funds and stocks the newest screen found, by rule [arguments: limit]; headlines: recent market and holding headlines, newest first [arguments: ticker, limit].
10. The arguments: label: one triage label, or needs_owner (important, personal, receipts_bills, newsletter, notification, social, promo, cold_outreach, spam, needs_owner); sender: a sender's name or address, as the question writes it; account: an account name, as the question writes it; note: a person, project, or plan in the notes, as the question writes it; ticker: a ticker symbol, as the question writes it; waiting_for: one kind of thing that waits: an email to rescue from spam, an email to label because Hugo was unsure, one of Hugo's own stuck jobs, a move to approve, or a job application to follow up (rescue, label, stuck, move, follow_up); stage: an application stage (applied, screening, interviewing, offer, ended); days: how many days back (1 to 3650); limit: the most rows to show (1 to 25).

## Output schema
```json
{
  "type": "object",
  "properties": {
    "answerable": {
      "type": "boolean"
    },
    "refusal": {
      "type": "string",
      "enum": [
        "none",
        "action",
        "no_data",
        "unclear"
      ]
    },
    "layout": {
      "type": "string",
      "enum": [
        "stack",
        "grid"
      ]
    },
    "blocks": {
      "type": "array",
      "maxItems": 4,
      "items": {
        "type": "object",
        "properties": {
          "block": {
            "type": "string",
            "enum": [
              "stat_tiles",
              "table",
              "line_chart",
              "bar_chart",
              "stacked_bar",
              "item_list",
              "pipeline",
              "comparison"
            ]
          },
          "tool": {
            "type": "string",
            "enum": [
              "sort_counts",
              "emails",
              "waiting",
              "notes",
              "runtime_status",
              "applications",
              "holdings",
              "value_history",
              "metrics",
              "screen_matches",
              "headlines"
            ]
          },
          "args": {
            "type": "object",
            "properties": {
              "label": {
                "type": "string",
                "enum": [
                  "important",
                  "personal",
                  "receipts_bills",
                  "newsletter",
                  "notification",
                  "social",
                  "promo",
                  "cold_outreach",
                  "spam",
                  "needs_owner"
                ]
              },
              "sender": {
                "type": "string",
                "minLength": 1,
                "maxLength": 60
              },
              "account": {
                "type": "string",
                "minLength": 1,
                "maxLength": 60
              },
              "note": {
                "type": "string",
                "minLength": 1,
                "maxLength": 60
              },
              "ticker": {
                "type": "string",
                "minLength": 1,
                "maxLength": 60
              },
              "waiting_for": {
                "type": "string",
                "enum": [
                  "rescue",
                  "label",
                  "stuck",
                  "move",
                  "follow_up"
                ]
              },
              "stage": {
                "type": "string",
                "enum": [
                  "applied",
                  "screening",
                  "interviewing",
                  "offer",
                  "ended"
                ]
              },
              "days": {
                "type": "integer",
                "minimum": 1,
                "maximum": 3650
              },
              "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 25
              }
            },
            "additionalProperties": false
          }
        },
        "required": [
          "block",
          "tool",
          "args"
        ],
        "additionalProperties": false
      }
    }
  },
  "required": [
    "answerable",
    "refusal",
    "layout",
    "blocks"
  ],
  "additionalProperties": false
}
```

## NEVER
- Never write a number, date, name, or amount into a plan as a value: blocks only point at tools.
- Never invent a tool, a block, or an argument, and never give a tool an argument it does not take.
- Never plan an action: you cannot send, reply, delete, move, unsubscribe, trade, or pay from Ask Hugo.
- Never answer from what you think {owner}'s data might be.

## Examples
### A count and the emails behind it
Input:
```json
{"question": "How many promos did I get this week?"}
```
Output:
```json
{"answerable": true, "refusal": "none", "layout": "stack", "blocks": [{"block": "stat_tiles", "tool": "emails", "args": {"label": "promo", "days": 7}}, {"block": "item_list", "tool": "emails", "args": {"label": "promo", "days": 7, "limit": 5}}]}
```

### A pipeline
Input:
```json
{"question": "Where do my job applications stand?"}
```
Output:
```json
{"answerable": true, "refusal": "none", "layout": "stack", "blocks": [{"block": "pipeline", "tool": "applications", "args": {}}, {"block": "table", "tool": "applications", "args": {}}]}
```

### The latest email
Input:
```json
{"question": "What's my latest email?"}
```
Output:
```json
{"answerable": true, "refusal": "none", "layout": "stack", "blocks": [{"block": "item_list", "tool": "emails", "args": {"limit": 1}}]}
```

### An action, not a question
Input:
```json
{"question": "Delete all the spam for me"}
```
Output:
```json
{"answerable": false, "refusal": "action", "layout": "stack", "blocks": []}
```

### A question that leans on the one before
Input:
```json
{"before": ["What is in my brokerage account?"], "question": "What about Roth?"}
```
Output:
```json
{"answerable": true, "refusal": "none", "layout": "stack", "blocks": [{"block": "table", "tool": "holdings", "args": {"account": "Roth"}}]}
```
