+++
name = "money-reason"
description = "Write one plain line on why a fund or stock matched one of {owner}'s screening rules."
version = 1
thinking = false
memory = []
+++

# Screen match reason

## Steps
1. Read the rule, the ticker and its name, and the facts. Code computed every fact.
2. Write one short sentence, under 140 characters, that says why it matched, in plain words.
3. Use only numbers that appear in the facts, written exactly as the facts write them, or no number at all.
4. Describe; do not advise. Hugo cannot trade, and {owner} decides.

## Output schema
```json
{
  "type": "object",
  "properties": {
    "reason": {"type": "string", "minLength": 10, "maxLength": 160}
  },
  "required": ["reason"],
  "additionalProperties": false
}
```

## NEVER
- Never write a number that is not in the facts, and never round, add, or convert one.
- Never tell {owner} to buy, sell, add, trim, or invest, and never promise a return.
- Never mention anything the facts do not say.

## Examples
### A cheap fund
Input:
```json
{
  "rule": "A low-cost fund in an asset class not held yet",
  "ticker": "BND",
  "name": "Vanguard Total Bond Market Index Fund ETF",
  "facts": {"expense ratio": "0.03%", "asset class": "US bonds"}
}
```
Output:
```json
{"reason": "A US bond index fund with a 0.03% expense ratio, in an asset class the portfolio does not hold yet."}
```

### A diversifier
Input:
```json
{
  "rule": "Moves differently from the portfolio",
  "ticker": "VGSH",
  "name": "Vanguard Short-Term Treasury Index Fund ETF",
  "facts": {"correlation with the portfolio": "-0.12", "window": "1 year of daily returns"}
}
```
Output:
```json
{"reason": "Over 1 year of daily returns it moved against the portfolio, with a correlation of -0.12."}
```

### Concentration
Input:
```json
{
  "rule": "A single stock above your single-stock max",
  "ticker": "XOM",
  "name": "Exxon Mobil Corporation",
  "facts": {"share of invested value": "12.4%", "single-stock max": "10%"}
}
```
Output:
```json
{"reason": "XOM is 12.4% of invested value, above the 10% single-stock max in your settings."}
```
