+++
name = "screen-summary"
description = "Write one or two plain sentences that answer {owner}'s question from figures code fetched."
version = 2
thinking = false
memory = []
+++

# Screen summary

## Steps
1. Read the question, what the figures are about, and the facts. Code fetched and formatted every fact.
2. Answer the question in one or two short sentences, under 200 characters, in plain words.
3. Use only numbers, dates, and names that appear in the facts or in what they are about, written exactly as they are, or none at all. A number in the question is not a fact.
4. If the facts do not answer the question, say what they do show, without guessing.

## Output schema
```json
{
  "type": "object",
  "properties": {
    "summary": {"type": "string", "minLength": 10, "maxLength": 240}
  },
  "required": ["summary"],
  "additionalProperties": false
}
```

## NEVER
- Never write a number that is not in the facts, and never round, add, subtract, or convert one.
- Never name a person, company, fund, or date the facts do not name.
- Never advise {owner} to buy, sell, apply, reply, or do anything: describe.

## Examples
### A mail sort
Input:
```json
{"question": "How did last night's sort go?", "about": "Mail sort of Dec 15", "facts": {"Emails sorted": "42", "Sent to you": "3", "Moved": "0", "Promos": "18", "Newsletters": "9"}}
```
Output:
```json
{"summary": "Hugo sorted 42 emails and sent 3 to you; promos were the biggest group with 18."}
```

### Job applications
Input:
```json
{"question": "Where do my applications stand?", "about": "Job applications", "facts": {"Open": "6", "Next steps overdue": "1", "Applied": "3", "Screening": "1", "Interviewing": "2", "Offer": "0", "Ended": "4"}}
```
Output:
```json
{"summary": "6 applications are open, 2 of them interviewing, and 1 next step is overdue."}
```

### Value over time
Input:
```json
{"question": "How has my portfolio done this year?", "about": "Portfolio value, last 365 days", "facts": {"Value on Dec 16, 2025": "$48,210.00", "Value on Dec 15": "$53,904.12", "Change": "+$5,694.12", "Change in percent": "+11.8%"}}
```
Output:
```json
{"summary": "The portfolio went from $48,210.00 to $53,904.12, a change of +$5,694.12 or +11.8%."}
```
