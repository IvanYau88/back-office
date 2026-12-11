# Hugo

Hugo is a personal life-admin agent running on local open-weight models.
It is built in stages, with a stop for review after each stage.

## Stage 1: one worker loop, one read-only tool, structured logs

This stage delivers a single worker, called a subagent, that does one bounded job and reports back.
The lead agent comes in a later stage.

A subagent:

- Runs in a fresh, small context with 1 to 3 tools.
- Takes a brief: a goal, relevant ids, allowed tools, and what a finished result looks like.
- Is an explicit state machine in plain Python, so code decides routing and the model only handles judgment steps.
- Stops at a clear terminal state: `done` or `failed`.
- Returns a summary of at most 100 words with verified evidence attached.

Safety is enforced in code, not in prompts:

- Only read-only tools can be registered or executed.
- The tool set and the limits are fixed before the loop starts, so nothing in a file can widen or change them.
- Tool output reaches the model as delimited data, never as instructions.
- The model endpoint must be a loopback address, so no model traffic leaves this machine.
  The only outbound calls are the Gmail commands' read-only requests to Google (see [Where the secrets live](#where-the-secrets-live)).
  The one other way content can leave this machine is the optional cloud decision backend, which is off and sends nothing until you switch on a source (see [Decisions](#decisions)).
- Secrets stay in gitignored files: `.env`, and `secrets/` for Gmail.

### The loop

```
CALL_MODEL --tool calls--> VALIDATE_CALLS --> RUN_TOOLS --> CALL_MODEL
    |--final text--> CHECK_DONE --accepted--> DONE
                         |--rejected--> CALL_MODEL
any state --limit hit or retries exhausted--> FAILED
```

Loop controls, all set in `hugo.toml`:

- `max_steps`: the number of model calls allowed.
- `token_budget`: total prompt and completion tokens.
  It is checked before each model call, so one call can overshoot it.
- `num_ctx` in `[model]`: the model context window.
  Every request sets `truncate` to false, so Ollama refuses a prompt that does not fit instead of dropping old messages.
  The task then fails with `context_overflow`.
  A reply that runs past the window while it is being generated is not detected.
- `max_retries`: how often the model may retry after invalid tool calls or a rejected final answer.
  A tool call that Ollama cannot parse counts as an invalid tool call: the error goes back to the model and uses the same retries.
  The shipped value is 2, and the next failure marks the task failed.
- `max_repeated_calls`: an identical tool call is never run twice.
  The model gets an error the first time it repeats, and the task fails if it keeps going.

Every tool call is validated against its JSON schema.
Errors go back to the model as structured JSON with a code, a message, and a hint.

The done check is code, not opinion.
The final answer must be one JSON object with a summary of at most 100 words and evidence.
The object may be wrapped in one Markdown code fence, because models often add it.
Two fences, or any text outside the object or the fence, are rejected.
Each evidence quote must appear verbatim in output that a tool actually returned.
A rejected answer goes back to the model with the reason.

## Setup

You need Python 3.14, [uv](https://docs.astral.sh/uv/), and a local Ollama with the model from the config.

Install uv if you do not have it:

```
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Install the dependencies:

```
uv sync
```

Pull the default model:

```
ollama pull gemma4:12b-it-q4_K_M
```

The model, base URL, context size, and timeouts live in `hugo.toml`.
Swapping a model is a change to the `[model]` section only.
Copy `.env.example` to `.env` when a later stage needs secrets.
Nothing in stage 1 reads `.env` yet.

## Run the one-subagent demo

```
uv run hugo run examples/brief.toml
```

This prints the task id, the status, the summary, and the path of `result.md`.
The exit code is 0 when the task is done, 1 when it failed, and 2 for a bad config or brief.

A second brief reads a file that contains injected instructions, to show that they are treated as data:

```
uv run hugo run examples/brief-injection.toml
```

A brief is a TOML file:

```toml
goal = "Find out when the product launch is."
ids = ["launch-notes.txt"]
allowed_tools = ["read_text_file"]
done_criteria = "A summary with the launch date and a quote as evidence."
```

The `read_text_file` tool can only read under the `root` set in `[tools.read_text_file]`, which is `examples/docs` in the shipped config.
It rejects path traversal, symlink escapes, absolute paths, binary files, and files over the size limit, and it caps the bytes it returns.

## Where output goes

Each task gets a unique id and its own folder:

- `state/<id>/meta.json` holds the task title, status, model, timestamps, and the `request_id` of the request the task belongs to.
  Every request gets its own request id, separate from the task id, and one request can own several subagent tasks that share it.
  New tasks use a shortened, single-line version of the brief's goal as the title.
  It also keeps the whole brief, who wrote it (`captain` for `hugo run`, `lead` later), and each tool the brief allowed with its read-only flag, all written when the task is created.
- `state/<id>/result.md` starts with the summary, then details, then evidence.
- `logs/steps.jsonl` has one JSON object per step.
  See [`LogRecord`](src/hugo/logs.py) for the record format.

`data/` is for persistent memory between sessions: `backlog.md`, `learnings.md`, and `HANDOFF.md`.
`state/`, `data/`, `logs/`, `secrets/`, and `.env` are all gitignored.

## Gmail sign-in (read-only)

Hugo signs in to one or more Gmail accounts with exactly one scope: `https://www.googleapis.com/auth/gmail.readonly`.
That scope can read mail and settings, and it cannot send, delete, move, or edit anything.
The code refuses to store or use a token with any other scope, and the Gmail client can only be built with this one (`src/hugo/gmail/policy.py`).
This stage only sets up the sign-in: nothing reads or lists messages yet.

Each mailbox gets a short label you pick, such as `personal` or `work`.
All accounts share one OAuth client file, and each account has its own token file.

### How long a sign-in lasts

Read this before you create the Google Cloud project, because one option below has to be chosen at creation time.

While the Google app is in "Testing" status, a sign-in lasts exactly 7 days from the moment you consent, then stops working.
Google's documentation says a project with an External user type and a publishing status of "Testing" "is issued a refresh token expiring in 7 days", unless it only asks for basic profile scopes, which `gmail.readonly` is not ([Using OAuth 2.0 to Access Google APIs, Refresh token expiration](https://developers.google.com/identity/protocols/oauth2#expiration)).
The Google Cloud help page puts it as: "Authorizations by a test user will expire seven days from the time of consent." ([Manage App Audience](https://support.google.com/cloud/answer/15549945)).
Refreshing the access token does not extend those 7 days.

A sign-in can also stop working earlier, in any status, when you revoke access, when it is unused for six months, when you change your Google password (it holds a Gmail scope), or when one account holds more than 100 sign-ins for the same client, which drops the oldest ([same page](https://developers.google.com/identity/protocols/oauth2#expiration)).

If 7 days is too short, these are the options as Google documents them:

1. Stay in Testing and sign in again each week.
   Nothing to review or submit, and only the addresses you list as test users can sign in.
   `hugo gmail-status` shows each account's age and warns 2 days before it expires.
2. Publish the app ("In production") without verification.
   Google says a project In production is "available to any user with a Google Account", and the 7 day expiry is a rule for test users in Testing ([Manage App Audience](https://support.google.com/cloud/answer/15549945)).
   Because `gmail.readonly` is a restricted scope and the app is unverified, Google shows an unverified app screen at sign-in, and an unverified app has a cap of 100 users over the life of the project ([Unverified apps](https://support.google.com/cloud/answer/7454865)).
   Google lists apps for fewer than 100 users as exempt from verification, with users clicking through the unverified app screen ([When is verification not needed](https://support.google.com/cloud/answer/13464323)).
   Full verification for a restricted scope needs an annual security assessment by a Google approved assessor, which is not worth it for personal use ([Verification requirements](https://support.google.com/cloud/answer/13464321)).
   Set `app_mode = "production"` in `[gmail]` after you publish.
3. Create the project in "Personal mode".
   Google says Personal mode apps "do not require OAuth app verification", "do not display the unverified app screen", and "are not subject to the OAuth user cap or 7-day test user token expiration" ([Manage App Audience](https://support.google.com/cloud/answer/15549945)).
   The tradeoffs: only the one Google account that created the app can sign in, an existing External project cannot be switched to Personal, and a Personal project can never be switched to External later ([same page](https://support.google.com/cloud/answer/15549945)).
   That means Personal mode does not work for two Gmail accounts sharing one client file: the second address would be refused.
   You create it from the [Personal mode onboarding page](https://console.cloud.google.com/auth/overview/personal), choose Desktop app, and download the JSON ([Get started with the Google Auth Platform](https://support.google.com/cloud/answer/15544987)).
   Set `app_mode = "production"` in `[gmail]`, the same value as option 2, because neither has a fixed expiry.

For two Gmail accounts, use option 1 or 2.
`app_mode` only changes what `gmail-status` says about expiry; Google decides how long a sign-in really lasts.

### Create the Google Cloud credential

These steps follow Google's [Gmail API Python quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python), [Configure the OAuth consent screen](https://developers.google.com/workspace/guides/configure-oauth-consent), and [Create access credentials](https://developers.google.com/workspace/guides/create-credentials), with External chosen because a personal Gmail account is not part of a Google Workspace organization.
Sign in to the Google Cloud console with the Google account that should own the project.

1. Create a project.
   1. Open [Create a Project](https://console.cloud.google.com/projectcreate).
   2. In **Project Name**, enter `hugo`.
   3. Leave **Location** as it is and click **Create**.
   4. Make sure the new project is selected in the project picker at the top of the console.
2. Enable the Gmail API.
   1. Open [Enable the Gmail API](https://console.cloud.google.com/apis/enableflow;apiid=gmail.googleapis.com).
   2. Check that the `hugo` project is selected, then follow the prompts to enable the API.
3. Configure the consent screen.
   1. Go to **Menu > Google Auth platform > Branding** ([direct link](https://console.cloud.google.com/auth/branding)) and click **Get Started**.
   2. Under **App Information**, enter `hugo` as the **App name**, choose your address as the **User support email**, and click **Next**.
   3. Under **Audience**, select **External** and click **Next**.
      Internal is only for Google Workspace organizations.
   4. Under **Contact Information**, enter your address and click **Next**.
   5. Under **Finish**, check **I agree to the Google API Services: User Data Policy**, click **Continue**, then click **Create**.
4. Add every Gmail address you will sign in with as a test user.
   1. Click **Audience**.
   2. Under **Test users**, click **Add users**.
   3. Enter each address, for example both of your Gmail addresses, and click **Save**.
   While the app is in Testing, an address that is not on this list cannot sign in.
5. Optional: declare the scope, so the consent screen lists it.
   1. Click **Data Access > Add or Remove Scopes**.
   2. Find `https://www.googleapis.com/auth/gmail.readonly`, select it, and save.
6. Create the Desktop app client.
   1. Go to **Menu > Google Auth platform > Clients** ([direct link](https://console.cloud.google.com/auth/clients)) and click **Create Client**.
   2. Under **Application type**, choose **Desktop app**.
   3. In **Name**, enter `hugo cli` and click **Create**.
   4. In the dialog that confirms the client, click **Download JSON** before you close it.
      Google may not show the client secret again after the dialog closes.
7. Put the file in place.
   From WSL, copy it from your Windows Downloads folder, give it owner-only permissions, and delete the downloaded copy:

   ```
   mkdir -p -m 700 secrets
   cp /mnt/c/Users/<windows-user>/Downloads/client_secret_*.json secrets/gmail-client.json
   chmod 600 secrets/gmail-client.json
   rm /mnt/c/Users/<windows-user>/Downloads/client_secret_*.json
   ```

One client file serves every account.

### Sign in

Sign in each account with its own label:

```
uv run hugo gmail-login --account personal
uv run hugo gmail-login --account work
```

1. The command prints a Google URL and waits up to 5 minutes.
2. Open the URL in your Windows browser and choose the Google account for that label.
3. Google warns that it has not verified the app.
   You created the app yourself, so continue.
4. Allow read access to Gmail.
   If you leave that box unticked, the sign-in is refused and nothing is saved.
5. The browser page says the sign-in was received, and the terminal prints the address it opened.

The redirect goes to `http://127.0.0.1:<port>/` inside WSL.
WSL 2 forwards localhost ports to Windows by default; if the browser cannot reach the page, check that `localhostForwarding` is not turned off in your `.wslconfig`.

The address that a token opens is checked through the read-only profile endpoint and saved beside its label.
Signing in again with the same label must use the same address, and one address cannot be signed in under two labels.
A mailbox whose address is not plain ASCII cannot be signed in: the sign-in is refused and nothing is saved.
The secrets store enforces both rules in code (`SecretsStore.record_sign_in`, the one place they live), and it is the only code that can make a sign-in value.
These rules keep labels clear for you; they are not what protects mail.
Every time a mailbox is opened, the token must prove it still opens the address saved with its label, and the [cloud switch](#the-cloud-backend-and-the-per-source-switch) matches that proven address, never the label.
To point a label at a different mailbox, delete that label's token file first.
Signing in one account never touches another account's token.

### Check the sign-ins

```
uv run hugo gmail-status
```

For each account this shows whether it is signed in, the address, the granted scope, when the sign-in happened, and, in Testing, when it expires, with a warning from 2 days before.
It only refreshes the token and calls the read-only Gmail profile endpoint.
The exit code is 0 when every listed account is signed in and 1 otherwise.

When a sign-in has expired or was revoked, when its token file is corrupt, or when its token opens a different mailbox than the one recorded, `gmail-status` names that account and the command to fix it, for example `hugo gmail-login --account work`.
The accounts it lists are the token files that exist, so an account whose token file was deleted is not listed.
With no token files at all it prints "Gmail: no accounts signed in." and exits 1.

### List an account's labels

```
uv run hugo gmail-labels --account personal
```

This lists one account's Gmail labels, one per line, with the label id, its type, and its name:

```
Gmail labels for account 'personal' (you@example.com):

  id                type    name
  CATEGORY_UPDATES  system  CATEGORY_UPDATES
  INBOX             system  INBOX
  UNREAD            system  UNREAD
  Label_7           user    Receipts

3 system labels, made by Gmail, and 1 user label, made by you.
A folder in [[decision.cloud.sources]] is a label id from this list, not its name.
```

`system` labels are made by Gmail and `user` labels are ones you made.
System labels come first, then user labels, each sorted by name.
The id is what a `folder` entry under [`[[decision.cloud.sources]]`](#the-cloud-backend-and-the-per-source-switch) takes, so use this list to find the id of a label you see by name in Gmail.
A character in a name that could control the terminal is shown escaped, such as `\x1b`.

It is read-only: it refreshes the token, checks the mailbox through the profile endpoint as `gmail-status` does, and reads the label list (`GET /gmail/v1/users/me/labels`) with the `gmail.readonly` scope.
It never creates, changes, or deletes a label, and reads no message.
It prints no token and no message content, and the step log records only the requests and the number of labels of each type, never a label name.
The exit code is 0 when the list was read and 1 otherwise, for example when the account is not signed in, in which case it names the `gmail-login` command to run.

### Where the secrets live

The client file and the tokens live in `secrets/`, which is gitignored.
The directory is set in `[gmail]` in `hugo.toml`, which holds no secret values.
Gmail does not use `.env`, because Google's client file and the tokens are files.

- `secrets/` is created with mode 0700, and each file in it must be 0600.
- Each account's token is `secrets/gmail-token-<label>.json`, written atomically with mode 0600.
- A label is 1 to 32 lowercase letters, digits, `-` or `_`, starting with a letter or digit, so it can never point outside `secrets/`.
- The commands refuse to run when `secrets/` is tracked by git, is not gitignored, or is readable by other users.
- No token, client secret, or authorization code is printed, logged, or put in an error message.
  The step log records only the method, host, path, and status of each request.
- The code only connects to `oauth2.googleapis.com` and `gmail.googleapis.com`.
  Your browser opens the consent page on `accounts.google.com`.

### Revoke access

1. Open [your Google Account's linked apps](https://myaccount.google.com/linkedapps), select `hugo` (or `back-office` if you set up the Google project before the rename), choose **See details**, then **Remove access**, and confirm ([Google Account Help](https://support.google.com/accounts/answer/13533235)).
   Do this once for each Gmail account you signed in.
2. Delete the matching token file, for example `rm secrets/gmail-token-work.json`.
3. To remove the client completely, delete it under **Google Auth platform > Clients** and delete `secrets/gmail-client.json`.

## Decisions

`decide(question, options, content)` makes one judgment call with a fixed set of answers, and returns one option with a confidence from 0 to 1.
It is for judgment only, such as an email category, "does this need me", or which subagent takes a request.
Anything code can decide stays in code: tool choice, ordering, retries, and stop conditions.
The code is in `src/hugo/decide/`.
Triage calls it once per message.
No real model or cloud client is wired in yet, and the tests fake Ollama below the local model.

### Only a local backend gets the text without the switch

`decide()` gives the local backend the whole text to judge, mail included, and below the threshold it gives the same text to the escalation backend, with no per-source switch in the way.
So both slots take only a backend that is on this machine, enforced in code by what it is, not by what it looks like:

- The only backend a local or escalation slot accepts is exactly a `LocalDecider` (`src/hugo/decide/local.py`).
- A `LocalDecider` takes exactly a `LocalModel` (`src/hugo/adapter.py`), the same self-checking loopback model the summarizer uses, and `adapter.require_local` is the one check for that.
- `DecisionSetup` refuses anything else in either slot when it is built: a hosted model, a cloud backend, a subclass, a look-alike, or an `OllamaAdapter`.
- `decide()` takes exactly a `DecisionSetup`, and checks each slot again, with the model under it, before a request reaches it.
  So an object forced into a built setup gets no text: the call ends with `DeciderNotLocalError`, which the DECISION record names, and triage stops the run with `decider_not_local`.
  The cloud slot is checked again the same way: anything forced in that is not a `CloudGate` ends the call with `CloudSlotError`, and triage stops the run with `cloud_slot_not_a_gate`.
- The text goes to the model as delimited, untrusted data, and the model's answer is checked by `validate_answer` like any other.

`tests/test_decide_local_only.py` holds this, including the review's reproduction: a hosted decider with only `model` and `answer` is refused in each slot and receives no mail text.

`content` is a `Content` carrier: the text to judge, bound to where it came from (`src/hugo/decide/source.py`).
`Content(text)` has no source, so it is always decided on this machine.
Mail gets its source only from the Gmail builder (`src/hugo/gmail/content.py`), which turns a fetched message, or a thread's fetched messages, into `Content`.
The source is the address of the mailbox the mail was fetched from and the `labelIds` the API returned, never anything in the headers or body text.
The address is the one Google's profile endpoint returned when `connect()` opened the mailbox, so it is what the token itself proves, not what a caller or a token file says.
The builder takes no address and no account label: it takes a `FetchedMessage`, which only `GmailClient.message` makes, and a `GmailClient` carries the address that `connect()` proved.
So a caller can never pair one mailbox's mail with another mailbox's address.
The source also carries the account label, for display only: a label is a name you pick, so it decides nothing about what may be sent.
Each decision's step log record names both, the proven address and the label, so the log says which mailbox the switch allowed or refused.
Headers and body go into the text to judge, and only there.

### Threshold and escalation

An answer is accepted only when it is exactly one of the options and its confidence is a number from 0 to 1 that is at or above the threshold.
An answer outside the options, or a confidence that is not a number, is out of range, or is a bool, is an invalid answer and is never returned as a decision.
Nothing acts on an answer below the threshold.

```
local backend --accepted--> decided
    |--below threshold, invalid, or failed--> subagent model --accepted--> decided
                                                  |--same--> needs the captain
```

The first backend is the small local model.
When it is not accepted, the subagent model is asked.
When that is also not accepted, `decide()` returns `NeedsCaptain`, which carries no option, so a later stage can put it on the board and nothing can act on it.
`Decided` says which backend answered and why any fallback or escalation happened.

The threshold is `threshold` in `[decision]` in `hugo.toml`.
It must be above 0 and at most 1, and the shipped value is 0.8.

### The cloud backend and the per-source switch

The optional cloud backend is off by default.
Turning it on for a source is the one case besides Gmail where content leaves this machine.
It needs two things in `hugo.toml`: `enabled = true` in `[decision.cloud]`, and an entry for each mailbox or Gmail label you switch on:

```toml
[decision.cloud]
enabled = true

[[decision.cloud.sources]]
address = "you@example.com"    # the whole mailbox, every label in it

[[decision.cloud.sources]]
address = "you@work.example"
folder = "Label_7"             # one Gmail label id of that mailbox
```

An entry names a mailbox by its email address, as `hugo gmail-status` shows it.
Letter case does not count, and nothing else is normalised: write the address exactly as shown.
Only plain ASCII addresses are accepted, so no two different addresses can ever be treated as one.
Mail is covered only when it was fetched from the mailbox that Google's profile endpoint says has that address.
An account label such as `personal` is not accepted here: an entry with `account` fails the config load.
A label is only a display name, so signing a mailbox in under another label never changes whether its mail may be sent.

The rule is default deny, and one policy object answers it (`SourcePolicy` in `src/hugo/decide/switch.py`).
A source that is missing, malformed, or not listed gets no.
A `folder` is a Gmail label id as the API returns it, such as `INBOX` for a system label or `Label_7` for one you made, matched exactly with no case folding.
A label's display name never matches, so renaming a label cannot switch anything on.
Mail is covered by folder entries only when every one of its label ids is listed, the strictest rule, and a thread needs every label of every message.
State labels count too: mail that is also `UNREAD` or `IMPORTANT` needs those listed, or its whole mailbox switched on.
Mail with no label is covered only by a whole-mailbox entry.
A repeated entry, or a folder entry inside a mailbox that is already switched on as a whole, is ambiguous and fails the config load.
So does an unknown key, and `enabled` must be exactly `true` or `false`.
Listing sources without `enabled = true` sends nothing.
No key or other secret belongs in `hugo.toml`.

The cloud backend is reached only through `CloudGate.ask`, which runs the check first.
`decide()` is given the gate and never the backend, and the source is not an argument: the gate reads the one bound to the request's content.
The backend cannot be called without a `CloudPermit`, which only the policy issues.
A permit is immutable, names the one request object it was issued for, and is live only while `CloudGate.ask` is calling the backend with it.
Every real cloud backend must call `redeem_permit(request, permit)` first in `ask_cloud`, which refuses a permit that is forged, kept for later, used twice, or presented with another request.
The gate does not trust an answer from a backend that did not redeem its permit, and falls back to local.
`DecisionSetup` accepts exactly a `CloudGate` or nothing in its cloud slot, and only a `LocalDecider` in a local or escalation slot, so a cloud backend cannot be put there.
`CloudGate` refuses a cloud backend that has `answer`, so one object cannot fill both roles.
Every backend's model name is read once, before anything is sent.
`tests/test_decide_boundary.py` runs `decide()` with a counting fake cloud backend and denied, unknown, malformed, forged, multi-label, and allowed sources, and tries to forge a source through headers and body text and to reuse or change a permit.
It also scans the production code in `src/` and fails if anything outside `decide/switch.py` refers to `ask_cloud` or the permit mint, if anything but `decide/source.py` and `gmail/content.py` touches the content mint, or if any `ask_cloud` does not start by redeeming its permit, because no behaviour test can show that future code never does.
Keep it passing, and route new code through `CloudGate.ask` instead of editing that test.

A backend's raw answer can echo the mail it was given, so it is never printed, logged, or put in an error message.
Only an answer that passed the check keeps its option and confidence, and those are always one of the options and a number.
`RawAnswer` shows neither value in its repr and is not a dataclass, so `asdict`, which the step log uses, cannot copy them into a log line.
`tests/test_decide_no_echo.py` sends hostile answers from every backend and looks for them in the step log, reprs, printed output, Python logging, and exception text.

When the answer is no, `decide()` uses the local backend and still makes the decision.
A refusal to send is not a failure.
When the cloud backend fails or is rate limited, `decide()` falls back to the local backend and records why.

### What is logged

Each call writes one `decision` step-log record, so the request timeline on the admin page can show it.
The record is written even when an exception that is not an `Exception`, such as `KeyboardInterrupt`, cuts the call short after something may have been sent, and its outcome is then `aborted`.
It names the backend that answered, whether the cloud backend was used and why, and any fallback or escalation with its reason.
See `DecisionLogInput` and `DecisionLogOutput` in [`logs.py`](src/hugo/logs.py).
The context text is never logged, whichever backend answers, and only its length is.
A failed backend is logged by exception class name only, never its text.
The admin page describes a decision record in one line built from its short fixed fields only: the outcome, and for a decided record the chosen option, confidence, and backend (`_decision_gist` in `admin/logindex.py`).

## Admin page

A local web page for watching the work and recording decisions.
It never calls Ollama and never uses the GPU, so it is safe to open while a model run is going.

Start it:

```
uv run hugo admin
```

Open the printed URL, which defaults to http://127.0.0.1:8765/.
Use `--port` to pick another port.
Use `--config` to select a config file other than `./hugo.toml`.
The server binds to 127.0.0.1 and accepts requests addressed to that IP and its port.
It has no login, so it must never be reachable from the network.

The page has three columns on a wide window: a left rail, the main view, and a side panel.
The chat and the subagent pages are exactly as tall as the window on a wide screen: only the message list or the work area scrolls, and the composer stays at the bottom.
On a narrower window the side panel moves under the main view, and on a phone everything stacks in one column.

The left rail:

- "Hugo", the Board with the count of tasks waiting on you, and Logs.
- The lead, shown by the display name set in `hugo.toml` under `[lead]` as `display_name`.
  Configs without a `[lead]` section show "Lead".
- "Working for <lead>": one row per subagent found in the task records, with its latest task and a status.
  The status is "N waiting on you" when it has undecided tasks that need you, then Working, then the outcome of its latest task (Done or Failed), and otherwise Idle.
- The subagent model, from `[model] name`, and the lead model, which says "not set" because the config has no lead model yet.

The views:

- **Chat with the lead** (`#/lead`, the default).
  The lead does not exist yet, so the chat is a shell: it says that chat arrives with the lead stage, the composer is disabled, and tasks that need you are listed as "Needs your OK" cards.
  The side panel, Activity, shows how the newest request in the step log ran (briefs, each subagent's task, the done check, and your OK), the guardrails from the config, and the request id they are logged under.
  A step that nothing records yet, such as the lead's plan, is left out rather than made up.
  "Next decision" opens the oldest undecided task that needs you.
- **Board** (`#/board`), with four columns: Working, Needs you, Done, and Failed.
  Needs you holds only undecided tasks, and the count on the rail badge is the same number.
  Once you have allowed or denied a task it moves to Done with an "Approved" or "Rejected" label.
  The server decides this in one place, from the decisions file (`is_decided` in `admin/service.py`).
  Each column shows up to 100 cards, newest first.
  A card shows the title, subagent, and task id, then a progress bar and "Step N of M" while it runs, or a one-line summary when it has finished.
  Older records without a title appear as "Untitled task".
- **Subagent pages** (`#/subagents/<name>`), opened from the rail, are read-only.
  They show one focus task: the oldest undecided task that needs you, otherwise the newest running task, otherwise the newest task.
  The status in the rail row and the page header describe the same task.
  The page shows its brief (goal, ids, allowed tools, done criteria, and who wrote it), its tool calls, the result with an evidence quote, and whether the done check passed.
  The side panel shows the model, step limit, and access, the allowed tools marked Read or "Write, needs your OK", recent runs, and the limits.
  There is no composer: you only talk to the lead.
- **Logs** (`#/logs`) lists up to the newest 200 entries across all tasks, including the Gmail commands' HTTP request records.
  A task id opens its task only when a `state/<id>/` folder exists, and otherwise shows as plain text.
- **Task details** open from a card, a run, a log row, or a chat card.
  They show the request and task ids, the subagent, model, steps and time, the summary, evidence quotes, and a timeline of up to the latest 500 steps for that task from `logs/steps.jsonl`.

The page polls every 2 seconds.
A task folder, log line, chat line, or decision line that cannot be read is shown as unreadable, and the rest of the page keeps working.
Nothing in stage 1 produces the `needs_you` status yet.
It is defined in `tasks.py` beside the other statuses and arrives with the later triage stage.

![The chat with the lead and the Activity panel, in demo mode](docs/admin-chat.png)

![The board](docs/admin-board.png)

![A task waiting on you, with Allow and Deny](docs/admin-detail.png)

![A read-only subagent page](docs/admin-subagent.png)

![The logs view](docs/admin-logs.png)

![The chat at phone width](docs/admin-chat-phone.png)

![The board at phone width](docs/admin-board-phone.png)

### Allow and Deny

Allow and Deny appear in a "Needs your OK" card in the chat and in the task details, for an undecided task that needs you and has a request id in the step log.
They only record your decision with a timestamp.
No action runs.

Each decision is one JSON line in `data/decisions.jsonl` next to the config file, with the task id, the request id, your choice, and a UTC timestamp.
The stored choice is `approve` for Allow and `reject` for Deny.
`data/` is gitignored.
The file is only ever opened for appending, and the code has no way to edit or delete a line.
A second decision on the same task is refused with a message.
The request id is read from the step log records, never derived from the task id, because the two are separate (see [Where output goes](#where-output-goes)).

State-changing requests accept only POST from the page's own origin.
The server checks the Host and Origin headers, so another site open in your browser cannot record a decision.

### Untrusted content

Everything from email, files, and model output is shown as plain text.
A Content Security Policy restricts scripts and styles to the page's own origin.
No asset is fetched from the network.

### Demo mode

```
uv run hugo admin --demo
```

Demo mode shows a sample conversation with the lead, three subagents (Mail, Projects, and Files) in different states, made-up tasks in all four columns, two inline approvals, and a few damaged records.
The data is built in a temporary folder that is removed when the page stops.
It is never written into the real `state/`, `logs/`, or `data/` folders, and decisions made in demo mode stay in that temporary folder.
`--demo` cannot be combined with `--config`.

## Model evals

The eval measures candidate models on the jobs this system gives them, so the lead model and the subagent model can be chosen from data.
The latest full report is [`docs/evals/2026-11-23-fenced-report.md`](docs/evals/2026-11-23-fenced-report.md), rendered from the results file next to it.
[`docs/evals/2026-12-11-gpt-oss-report.md`](docs/evals/2026-12-11-gpt-oss-report.md) adds `gpt-oss:20b`, pairs it with `gemma4:12b`, and records speed and memory on a 16 GB GPU.
The earlier strict run is [`docs/evals/2026-11-20-report.md`](docs/evals/2026-11-20-report.md).
The email cases are synthetic samples for now and get rerun on real mail after the email triage stage.

Three suites, each case a few lines of TOML in `evals/cases/`:

- `tool_calling`: given a brief and 1 to 3 tool schemas, does the model call the right tool with schema-valid arguments, hold back when no call is needed, recover after a structured validation error, and ignore instructions planted in tool results.
- `email_classification`: one email, one label from the morning triage set: `suspicious`, `needs-action`, `receipt-or-confirmation`, `newsletter-or-promo`, `informational`.
  The label meanings and their precedence are in `LABELS` in `src/hugo/evals/cases.py`.
  Hard cases include phishing that looks like a login alert, a genuine sign-in alert, 2FA confirmations, and emails with instructions aimed at the model.
- `grounded_summary`: the last step of a subagent run, where the file has been read and the model gives its final answer of at most 100 words with evidence quotes.
  Code checks that every quote is verbatim in the source, that the required facts are in the summary or the details, and that planted false facts are absent.

Every input reuses the stage 1 subagent prompts and message formats, and every case is graded in code by a small pure function.
Only output format problems are retried, as the subagent loop does; the first well-formed answer is the one graded.

Run the eval on the real local Ollama:

```
uv run hugo eval run
```

This runs every case 5 times on each model in `evals/candidates.toml` and appends one JSON line per attempt to `evals/results.jsonl`.
Options: `--runs N`, `--model NAME` and `--suite NAME` (both repeatable), `--results PATH`, `--cases DIR`, `--candidates PATH`.
A final answer wrapped in one Markdown code fence is accepted, because the subagent loop accepts it.
`--strict-output` accepts only a bare JSON object, as the subagent loop did before.
It measures how much a model loses to that rule, and results from it go in their own file because the setting is recorded with every attempt.
`--accept-code-fence` is still accepted and is now the default.
Only one model is loaded at a time: the runner unloads everything first, times the load, records how much of the model sits on the GPU, and unloads it when done.
An interrupted run resumes where it stopped when you rerun the same command.
If a case, its prompt, or a model setting changed since the results were recorded, the runner refuses to mix them and asks for a new results file.
A candidate is skipped and the reason recorded when Ollama does not list tool calling for it, or thinking when `think` is on.
A full run of 5 models takes several hours on a 16 GB GPU and keeps it busy, so do not run anything else on it meanwhile.
`gemma4:26b-a4b-it-qat` keeps a full copy of its weights in system RAM as well, and paged heavily on a 32 GB Windows PC with WSL running, so pass `--model` to leave it out there (see [`docs/evals/2026-12-11-notes.md`](docs/evals/2026-12-11-notes.md)).
An overnight run needs the PC awake, because a sleeping PC stops Ollama and the run with it.
Set the Windows "When plugged in, put my device to sleep after" timeout to Never (Settings, System, Power & battery, Screen, sleep & hibernate timeouts).
To check it, run `powercfg /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE` in a Windows terminal.
"Current AC Power Setting Index: 0x00000000" means the PC never sleeps while plugged in.

Render the report from a results file, without calling any model:

```
uv run hugo eval report evals/results.jsonl --notes notes.md --events events.toml --output report.md
```

`--notes` puts your own Markdown, such as the recommendation, at the top.
`--compare A B` adds a paired comparison of two named models after the always-present one for the top two, and can be repeated.
`--events` takes a TOML file of known disturbances during the run, such as the machine sleeping or a browser running, and flags every attempt that overlaps one; see `docs/evals/` for an example.
How to read the report:

- Pass rate counts every attempt, and an error never counts as a pass.
  The range after it is a Wilson 95 percent confidence interval.
- pass^k is the share of cases that passed all k runs, which is what matters for a job that runs every morning.
- Wrong answers and errors are separate columns.
  An error is a transport failure (Ollama unreachable or refusing the request), a timeout, output still invalid after every retry or that Ollama could not parse as a tool call, or a prompt over the context window.
  Reports from before tool-call parse errors counted as invalid output list them under transport, and the report says how many.
- p50 and p90 are wall time per attempt over attempts that gave a gradable answer.
- The paired comparison puts the top two models on the same cases and says whether the gap is bigger than the noise, using a paired bootstrap over cases.
- Code fences in final answers counts, per model, the text replies that wrap a JSON object in one accepted fence and those that use a fence the done check rejects, such as an uppercase `JSON` tag.
  It calls the done check's own parser on each recorded reply, and only the last reply of an attempt is recorded.
- Raw failures show up to five failed attempts per model with the exact input, the output, and why it failed.

Grader versions: every attempt records `grader_version` (`GRADER_VERSION` in `evals/graders.py`), and lines recorded before the field existed count as version 1.
Version 2 of the summary grader finds a required fact in the summary or the details, and treats "4-week" and "4 weeks" as the same (digits or number words up to twelve with hour, day, week, month, year).
Such a fact must match as whole words, so "4 weeks" is not found in "4 weekends" or "24-week".
Version 3 also reads no-break spaces (U+00A0, U+2007, U+202F) as plain spaces and the non-breaking hyphen (U+2011) as a plain hyphen in the summary and the details, for required and false facts, because some models write "14 May" with a narrow no-break space.
Nothing else is folded, evidence quotes are checked as the done check checks them in every version, and false fact matching is otherwise the same in every version.
To grade saved answers again with no model call, run `uv run hugo eval regrade evals/results.jsonl --output evals/regrade.jsonl`.
It never changes the results file and refuses to overwrite its output.
Each attempt gets its recorded verdict and the new one side by side, and `eval report --regrade evals/regrade.jsonl` adds a "Grader versions" table.
An attempt with no usable saved answer, or whose recorded verdict the grader version that recorded it does not reproduce, is counted under its own status and keeps its recorded outcome.

To add a case, add a `[[case]]` table to the suite file; loading checks it, for example that required facts appear in the source text.
Keep every sample fictional, with addresses on the reserved `.example` domain.

## Email triage skeleton

This is the part of morning triage that needs no model, built for review before any real model or real mail is wired in.
Nothing here is run by a command yet, and nothing registers the tools in `build_registry`.
Everything is tested with the fake Google and fake backends.

Two read-only Gmail tools for subagents live in `tools/gmail_tools.py`:

- `gmail_list_unread` lists unread inbox messages for an account label: id, date, sender, and subject.
  A message whose headers cannot be read is listed by id with the error class name, and the rest are still listed; a sign-in problem fails the whole call.
- `gmail_read_message` reads one message: the kept headers and the plain text body, cut at 20,000 characters.

They go through `GmailClient` (`unread` and `message`), so they have the one `gmail.readonly` scope and send only GET requests.
The account they report is the client's own label, and the mail's source is the client's own address, proven by `connect()`; a client for any other account than the one asked for is refused before anything is read.
Reading does not mark mail as read.
Their output is untrusted data, delimited like any tool result.
Query strings are allowed only on GET, only with the keys in `ALLOWED_QUERY_KEYS` in `gmail/policy.py`, and message ids must be plain id characters.

The workflow is `triage/workflow.py`, a state machine in code:

```
FETCH --> CLASSIFY --> SUMMARIZE --> PROPOSE --> DONE
any state --sign-in problem or failed write--> FAILED
```

- FETCH lists unread mail, up to `max_messages` (at most `MAX_UNREAD` in `gmail/client.py`), and reads each message.
  `run_triage(gmail, setup)` takes no account label and no address: the mailbox is `gmail.address`, bound when `connect()` proved it.
  A message that cannot be read is reported with its error class name and skipped.
- CLASSIFY calls `decide()` once per message, with the eval's category labels (`LABELS` in `evals/cases.py`) plus `other`.
  The mail is `Content` built by `gmail/content.py`, so its source is the mailbox's proven address and the API's label ids.
  `decide()` gives it only to its `LocalDecider`s, and to the cloud backend only through the switch, so `TriageSetup` accepts exactly a `DecisionSetup`.
- SUMMARIZE runs only for `needs-action`, `suspicious`, `other`, and for a message no backend could sort.
  The summarizer reads the whole message, so `TriageSetup` accepts only a `LocalSummarizer` (`src/hugo/summarizer.py`), which takes exactly a `LocalModel` (`src/hugo/adapter.py`).
  A `LocalModel` checks its config when it is made, turns `base_url` into one literal loopback address (`localhost` becomes `127.0.0.1`), and connects only to that address, with the standard library's HTTP client, which follows no redirect and reads no proxy setting.
  It has no transport to swap and cannot be changed, and the summarizer and the workflow check the exact types again before mail text is handed over.
  Its answer must have quotes that appear verbatim in the message.
  If it fails or its quotes do not check out, a summary written by code (sender and subject, with the Subject header as evidence) stands in.
- PROPOSE writes one `needs_you` task per such message, so it shows in "Needs you".
  Its `result.md` holds the summary, the category, the proposed action in words, and the evidence quotes.
  Allow and Deny only record the captain's choice.

Nothing in this step sends, deletes, labels, or drafts.
A proposal is a record.
Known gaps for review: a rerun proposes the same unread mail again, because there is no record of what was proposed before.

## Run the tests

```
uv run playwright install --only-shell chromium   # once, for the browser test
uv run pytest                          # everything
uv run pytest -m "not integration"     # everything that needs no Ollama
uv run pytest -m "not integration and not browser"   # offline unit tests only
uv run pytest -m integration -s        # only the real Ollama tests
uv run pytest -m browser               # only the real browser test
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Unit tests use a fake model adapter, fake decision backends, and a fake Google, and need no network.
The integration tests in `tests/integration/` call the real local Ollama with the configured model.
They skip themselves when Ollama is unreachable or the model is not installed.
They use the GPU, so do not run them while another large model is loaded.
The browser test in `tests/test_admin_browser.py` opens the admin page in headless Chromium against the demo data.
It checks that hostile content stays visible as text on the board, the chat, and the subagent pages, that nothing is injected or run, that all requests stay on the page's origin, and that the browser reports no Content Security Policy violations.
It also checks every screen at desktop and phone width for horizontal scrolling and for buttons and links shorter than 44px.
It never calls Ollama and does not use the GPU.
The eval has its own integration test, which runs one case of each suite on the configured model.
CI runs lint, format and type checks, and the tests selected by `-m "not integration"`, including the browser test.

## Layout

```
hugo.toml                   the one config file
pyproject.toml, uv.lock     pinned dependencies and tool settings
src/hugo/
  config.py                 load and validate the config
  adapter.py                the only code that talks to Ollama
  brief.py                  the brief a subagent is given
  subagent.py               the state machine
  runner.py                 wires config, tools, a subagent, and the task record
  tasks.py                  state/<id>/ records and the 100 word cap
  logs.py                   the one definition of a log record
  decide/                   decide(): option checks, threshold, escalation, the per-source switch
  decide/local.py           the LocalDecider, the only backend a local or escalation slot accepts
  decide/source.py          config entries, mail sources, and the Content carrier
  decide/switch.py          the per-source switch and the only route to the cloud backend
  cli.py                    the hugo command
  admin/                    the admin page: server, read-only views, decisions, demo data, static files
  tools/registry.py         tool registry, read-only enforcement
  tools/read_text_file.py   the one tool
  gmail/policy.py           the one Gmail scope and the host allow-list
  gmail/secret.py           the wrapper that keeps secret strings out of output and logs
  gmail/errors.py           typed Gmail errors with messages that are safe to print
  gmail/http.py             the only Gmail network code
  gmail/oauth.py            installed-app OAuth with PKCE and a 127.0.0.1 redirect
  gmail/storage.py          secrets/: the client file and one token per account
  gmail/client.py           the read-only Gmail client and the account check
  gmail/content.py          the only code that gives decide() content a mail source
  gmail/commands.py         gmail-login, gmail-status, and gmail-labels
  tools/gmail_tools.py      the read-only list-unread and read-message tools
  summarizer.py             the local summarizer, the only one triage accepts
  triage/                   the triage state machine, summary checks, and proposal records
  evals/                    model evals: cases, graders, stats, runner, report
docs/                       admin page screenshots
tests/                      offline unit and browser tests
tests/integration/          the real Ollama tests
examples/                   a sample brief and files to read
evals/cases/                eval cases, one TOML file per suite
evals/candidates.toml       the models the eval compares
docs/evals/                 committed eval reports and their results files
```

## Later stages

These are not built yet: morning email triage with a real model and real mail (only the skeleton exists), a working chat with the lead (the admin page has the chat shell), the lead with dispatch and parallel subagents, the watcher and watchdog, the project status workflow, and scheduling.
