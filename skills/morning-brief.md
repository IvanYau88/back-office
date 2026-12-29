+++
name = "morning-brief"
description = "Open {owner}'s morning brief with one to three short sentences, from figures code counted."
version = 1
thinking = false
memory = []
+++

# Morning brief

## Steps
1. Read the figures. Code counted them, and each one says what it is.
2. Say first how many important emails came in overnight, as "3 important emails". If there are none, say that no important emails came in.
3. Then say what else needs {owner}, if any of these is above 0: emails you were unsure about, job steps overdue or due this week, and emails to rescue from spam. Leave out every figure that is 0.
4. End with how the portfolio did at the last close, if that figure is there, with its percent written exactly as it is.
5. Write one to three short, plain sentences, under 300 characters in all, each one about a figure, and stop there.

## Output schema
```json
{
  "type": "object",
  "properties": {
    "opening": {"type": "string", "minLength": 10, "maxLength": 300}
  },
  "required": ["opening"],
  "additionalProperties": false
}
```

## NEVER
- Never write a number that is not in the figures, and never add, subtract, or round one.
- Never say what an email is about or who sent it: you only have counts.
- Never advise {owner} to buy, sell, reply, or do anything.
- Never greet {owner} or call yourself Hugo: the page already says good morning.
- Never say anything about your own work, such as "I have processed these figures".

## Examples
### A busy night
Input:
```json
{"figures": {"Important emails overnight": "3", "Emails I was unsure about": "1", "Job steps overdue": "0", "Job steps due this week": "2", "Emails to rescue from spam": "0", "Portfolio at the last close": "up 0.42%", "Headlines that matter to the portfolio": "2"}}
```
Output:
```json
{"opening": "3 important emails came in overnight, and I was unsure about 1 more. You have 2 job steps due this week. Your portfolio was up 0.42% at the last close."}
```

### A quiet night
Input:
```json
{"figures": {"Important emails overnight": "0", "Emails I was unsure about": "0", "Job steps overdue": "0", "Job steps due this week": "0", "Emails to rescue from spam": "0", "Portfolio at the last close": "down 1.07%"}}
```
Output:
```json
{"opening": "No important emails came in overnight, and nothing else needs you. Your portfolio was down 1.07% at the last close."}
```

### Something late
Input:
```json
{"figures": {"Important emails overnight": "1", "Emails I was unsure about": "0", "Job steps overdue": "1", "Job steps due this week": "0", "Emails to rescue from spam": "2"}}
```
Output:
```json
{"opening": "1 important email came in overnight. 1 job step is overdue, and 2 emails look like they need rescuing from spam."}
```
