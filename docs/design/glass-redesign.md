# The Hub, glass redesign

The owner's brief for a complete visual redesign of The Hub, written down so each stage works from the same spec.
It changes how the Hub looks and feels, never what Hugo does.

## Goal

Hugo should feel like a premium personal operating system built around a private AI assistant, one continuous dark environment that the owner looks forward to opening every morning.
Simply adding transparency and rounded corners to the current layout does not meet the goal: layouts, hierarchy, type scale and motion all change.

The owner's visual reference is an Instagram reel (a dark glass dashboard with a floating vertical rail, large conversational headlines, bento grids, round charts and smooth motion).
Sessions cannot open it, so this file is the spec; if the owner sends screenshots of it, they go in `docs/design/glass-ref/` and win over this text.

## Scope

In: Home, Decisions, Ask Hugo (with voice), Email, Jobs, Money, Settings, sign-in, and the shell around them.
Out: Car, House, Health and every other future area.
Their code stays; they are hidden from the navigation.

## Rules that do not change

Everything in `AGENTS.md` still holds.
For this work that means in particular:

- The CSP: only the board's own `board.css`, `board.js` and the vendored Geist fonts; no inline script or style, no `style=` attributes, no external hosts.
  Draw with classes and inline SVG; any per-value geometry (bar widths, chart paths, ring offsets) is SVG attributes computed by Python, or set by `board.js` from `data-` attributes.
  If something truly needs a new local file (an icon sprite, a font weight), add it under `static/` and to the server's allow-list in the same commit, with a test.
- No model call from the board; every headline, count and sentence on a page is built by code from stored data.
- Every stored value is escaped; sender text never appears in Hugo's own voice (`screens/provenance.py`).
- Approvals only through `runtime/actions.py`; dry run stays visible wherever actions are reviewed, and Approve stays refused, and says why, while live moves are off.
- No bulk execution unless the backend validates each item and the owner confirms the exact list and count.
- All money figures come from the existing code; no trading or money movement; nothing hard-coded.
- No cloud analytics, tracking, CDN, or remote images; no fake or decorative controls that do nothing.
- Email content keeps its sanitizing, escaping and blocked remote images; mask verification codes (runs of 4 to 8 digits next to "code", "OTP", "verification" and the like) in previews.
- Screenshots use the made-up world only: `uv run python -m tests.board_demo [PORT]`.

## Design override from the owner

No photographs, wallpapers or scenery.
Keep Hugo's dark identity: a deep charcoal background with subtle tonal depth (a large, very soft radial lift behind the content and a faint vignette, nothing that reads as a colour wash).
The glass comes from layered translucent surfaces, soft shadows, delicate borders and inner highlights.
Keep the atmospheric blue light around Hugo's wireframe character.

## Tokens

Starting values, refined by looking at screenshots.

| token | value |
|---|---|
| page background | deep charcoal, about #0c0e11, with a soft radial lift (about #151a21 at its centre) and a vignette |
| glass | rgba(15, 22, 28, 0.55) |
| glass, raised | rgba(20, 28, 36, 0.72) |
| surface inside glass | rgba(255, 255, 255, 0.05) |
| border | 1px solid rgba(255, 255, 255, 0.10) |
| inner highlight | inset 0 1px 0 rgba(255, 255, 255, 0.06) |
| shadow | soft and wide, for example 0 24px 60px rgba(0, 0, 0, 0.35) |
| blur | 24 to 36px, saturate 130 to 150% (`backdrop-filter`), on floating overlays only |
| card radius | 20 to 24px; controls 12px; chips 999px only for small badges |
| card padding | 22 to 28px |
| grid gap | 16 to 20px |
| text | #F5F3EF; secondary rgba(255, 255, 255, 0.68); muted about 0.48 |
| accent (Hugo) | Hugo's own sky blue #7cc4ef (the same blue as the character's light), with dark text on it; the selected nav item is a deep blue of the same hue, about #1e3a4d; no indigo or purple anywhere (the owner changed this on 2026-12-19) |
| positive / warning / negative | #94C9A9 / #E5B383 / #E88D8D |
| type | Geist and Geist Mono, local |
| sizes | page headline 40 to 52px; big numbers 48 to 72px; card headings 16 to 20px; body 14 to 16px; metadata 12 to 13px |
| motion | 200 to 400ms, one ease-out curve |

Text is bigger than today everywhere; layouts are fluid and use wide screens (design for 1920x1080, 1440x900, 1366x768 and phones).
Avoid nested cards, extra borders, heavy gradients, neon glows and generic SaaS styling.
The light theme may be dropped if it cannot be made equally good; say so in the report.

## From the owner's review of the sketch (2026-12-19)

The unslop pass and the 21-point audit on the Home sketch set these, for every page:

- Digits, never numbers as words ("2 emails may need rescuing").
- No initials in circles or grey placeholder logos; sender and company names stand as text.
- No boxes inside cards: rows split by hairlines, stage counts as plain figures.
- Charts in neutral grey steps, with colour only where it means something: Hugo's blue for the one thing that matters, amber for rescues and warnings, red for late or losses, green for gains.
- No coloured glows or coloured shadows, including on the logo and the selected nav item.
- Monospace only for times, numbers and keycaps, never for words.
- One primary and one secondary action per block; repeated calls to action become quiet links.
- Blur only on floating overlays: the rail, the command bar, the status panel, menus and tooltips (the owner chose this on 2026-12-19).
  Cards use the translucent glass colour, border and inner highlight with no backdrop blur.
- Motion: one short page entrance under 300ms (a fade and a small rise of the content as a whole), not a stagger on every card.
  The big headline number and a chart line animate only when their value changes, never on every load; bars and rings simply appear.
  Hover, press and the nav highlight keep their short transitions; all of it off under `prefers-reduced-motion`.

## Hugo's workplace

The owner's idea (2026-12-19): the Hub is where Hugo works.
Email, Money and Jobs, and later the other areas, are Hugo's desks; the owner comes in to see what Hugo did and what it needs.

- Every desk page has the same three parts, in this order:
  1. What needs you: that desk's decisions and questions, at the top, empty and calm when there are none.
  2. What I did: a short log of Hugo's own recent work at that desk, newest first, for example "Sorted 142 emails at 02:30, nothing moved (dry run)", "Updated prices at the Dec 18 close", "Linked 2 emails to Northwind Traders".
     Built by code only from records that exist (runs, events, raw_log entries, job links, price updates); never a model sentence, never sender text, and only work that really happened.
     First person ("I sorted"), as Hugo speaks elsewhere.
  3. The desk itself: the area's data (the inbox, the portfolio, the applications).
- Hugo is visible at work: a small version of the wireframe character in each desk's header shows its state at that desk, from code: idle, working (with what, such as "Sorting"), or waiting on you (amber eyes).
  It is the same character as on Ask Hugo, drawn small, no new icon; its state only changes with real state.
- Home is the floor plan: each card is a desk with its state, the last thing Hugo did there, and what it needs.
- The rail's badges are "needs you" counts per desk.
- Future areas (Car, House, Health and the rest) get the same desk layout when they are built; until then they stay hidden.

## Shell and navigation

- A floating vertical glass rail, about 76px wide, 16px from the screen edges, rounded, with thin outline icons.
- Order: Hugo logo (a small version of the wireframe character), Home, Decisions, Ask Hugo, Email, Jobs, Money; at the bottom, Settings and a status button.
- The selected item sits on a deep blue surface that slides between items; hover is a soft surface step; each icon has a tooltip; small count badges.
- The status button opens a compact panel: worker state, model name and availability ("model unavailable" from the existing guard), next scheduled run, dry run or live.
  Technical detail lives there, not in page headers.
- A command bar opens Ask Hugo from any page (Ctrl+K and a floating button): it posts a question through the existing Ask path.
- Phone: a floating bottom bar instead of the rail.
- Pages change with a short fade and rise; the background never moves.

## Home

- No big brief container: the date and a personal headline sit straight on the background, for example "Good evening. Two emails may need rescuing." with a quieter line under it ("198 other proposed moves, 0 overdue, portfolio updated") and two buttons, Ask Hugo and Review decisions.
  Code picks the most relevant fact by fixed rules (rescues, overdue, today's interview, a big money move, else a calm line) and words it.
- An asymmetric bento grid under it:
  - Waiting on you, a tall hero card over two rows: the count, a breakdown by kind (rescues first, then moves by destination, labels, stuck jobs), previews of the most relevant items, a small category bar, Review decisions.
  - Portfolio: combined value, day change in dollars and percent, a small line chart, last close, a hide-balances toggle (kept in the browser).
  - Email: emails in the latest run, important, needs review, the label mix, dry run.
  - Jobs: active applications, recently updated, the stage mix, the next follow-up when one exists.
  - Due soon: deadlines and overdue items as a short timeline, with a calm empty state.
  - System: last good run, next run, model availability, errors to look at; visually secondary.
- A floating Ask Hugo bar near the bottom.

## Decisions

A three-part workspace for hundreds of items:

- Left: categories with counts (possible spam rescues first, moves by destination, labels to choose, stuck jobs), and search.
- Middle: the scrollable list, sender and subject, destination, a small label badge, the selected row on a deep blue surface; similar items grouped by sender or destination where it helps.
- Right: the email preview, Hugo's recommendation and the reason code knows (label, who decided, checks passed), where it is now, where it would go, exactly what Approve does, and the alternatives.
- Sticky Reject, Later, Approve.
  While live moves are off, Approve is visibly unavailable with the reason next to it.
- Keyboard: j and k (and the arrow keys) move, Enter opens.
- Batch review only where the backend allows it, with the exact list and count confirmed; never while live moves are off.
- Lists longer than 200 need paging or search; the count says how many there are in all.

## Ask Hugo

The owner's decision (2026-12-19), after seeing stage 2: Ask Hugo keeps the original character-first layout from docs/design/ask-v2/ (idle.html, work.html, listen.html, card.html), inside the new shell with the left rail.
Hugo does not shrink or move to the top when a conversation starts.

- The rail stays on the left, as on every page, so the owner can switch pages; Ask Hugo has no top bar of its own (no duplicate Settings link); History and New chat are quiet links in the top right corner.
- Hugo, the wireframe character with two glowing eyes and its blue light, stays large in the centre of the page in every state, as in ask-v2: idle, working, listening, speaking.
  Improve its rendering and lighting, never replace it.
- The last two exchanges sit low, just above the input, as in ask-v2's strip (the older one dimmer), not as a full thread over Hugo.
- An answer's card (a table, a chart, the sort figure) opens over Hugo, as in card.html, with a close button; Hugo stays visible behind it.
- The input is a large glass bar at the bottom with the call and microphone buttons.
- The line under Hugo says its state from code ("idle · 9 things need you", "thinking", "listening").
- History (the whole thread, past conversations, New chat) is its own view, reached from the History link, as today.
- Voice: the same layout; Hugo reacts to the audio; listening, thinking and speaking states; the live transcript where the service provides one; mute and end call.
- Only checked or code-built replies ever show.

## Email

- A large glass list beside a reading panel.
- Search, label filters, an important marker, the proposed destination, the selected row highlighted.
- The reading panel: what Hugo said and why (from stored fields), where it is and would go, the Not right correction, the last run's status; model names inside an expandable details section.
- The excerpt sits on a dark surface that belongs to the glass, not the bright paper card; same escaping, verification codes masked.

## Jobs

- A conversational header from real data ("Seven applications are still active.").
- Small summary cards for stages that exist in the data: active, interviews, follow-ups, closed.
- A clean pipeline of the stages.
- A glass table: company, position, stage badge, next step, last activity; comfortable rows, hover, search and filters, missing data shown as missing.
- Selecting a row opens its details in place (a side panel), with the history of linked emails and changes.
- Never invent dates, stages or follow-ups.

## Money

The most visual page; every number from the existing calculations.

- Top: the account selector, the selected balance large, day and total gain, last close, a privacy toggle.
- Main chart: a smooth line with a soft fill, minimal axes, a crosshair with a warm-white tooltip, value against cost, ranges limited to the history that exists; missing history is a gap, never zero; the selected account and all accounts are clearly told apart.
- Accounts as glass rows with balances and performance.
- Risk as four metric cards (volatility, max drawdown, market sensitivity, value at risk) keeping the plain-words lines, with small indicators.
- An allocation donut, target bars, holding exposure, the emergency fund bar, a Roth contribution ring, ideas, headlines.
- The record-a-change forms fold away until needed.

## Settings

The same settings, in the new shell and type scale.

## Motion

One short page entrance (the content fades and rises a few pixels as a whole), the nav highlight sliding, soft presses, quick hover steps.
A number or chart line animates only when its value changes; nothing counts up or draws on every load.
Under 300ms for the entrance, 120 to 200ms for feedback, one curve.
Nothing replays on background refreshes; all of it off under `prefers-reduced-motion`.
Animation is in `board.css` and `board.js` only.

## Stages

Each stage: build, run ruff, ruff format, mypy and the offline tests, look at the real pages in a browser on the made-up world at 1920x1080, 1440x900, 1366x768 and a phone, fix what looks off, commit, push, restart hugo-board, and keep screenshots in the gitignored `data/` folder, never in the repository.

1. Design system, shell and navigation, Home.
2. Ask Hugo and voice, the small Hugo character for desk headers, and the shared "what needs you / what I did" desk parts (used by stages 3 and 4).
3. Decisions and Email.
4. Jobs and Money.
5. Phones and tablets, accessibility (focus rings, contrast, keyboard), motion and polish, Settings, sign-in.
   The owner wants the phone version to differ from the desktop version in ways he will describe; until that conversation, phone layouts only need to work and be readable, and stage 5 starts with his notes.
