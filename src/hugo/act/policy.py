"""What Hugo may act on, and what waits for the owner's yes. Code decides both, never the model.

- `may_use`: the windows Show me where refuses (`point/policy.py`), and also the programs that
  can run commands, manage files, or change Windows itself, or that are another assistant.
- `wants_doing`: whether what the owner typed to Ask Hugo is a task for their PC, not a question.
- `goes_on`: whether what they typed right after a task goes on with that task.
- `asks_after`: whether it asks how that task went ("did you close it?").
- `closing`: the window a task is to close, so that code can see for itself whether it is gone.
- `named`: whether the goal has a word for what a careful button does; if not, the model has to
  think twice before the owner is asked, as the button may be a page's order and not the goal's.
- `needs_yes`: why a step waits for the owner's yes, or None. A web page can call a button
  anything, so in a browser every button waits but those that only look or move around.

shortcut: a list cannot name every risky button in every program; add a word when one is missing.
"""

import re
from collections.abc import Sequence
from urllib.parse import urlsplit

from hugo.point.policy import BROWSERS, pages_ok, window_ok
from hugo.point.windows import Control, Window

# In lower case, without .exe.
_NOT_FOR_HUGO = frozenset(
    [
        "windowsterminal",
        "openconsole",
        "conhost",
        "cmd",
        "powershell",
        "powershell_ise",
        "pwsh",
        "wsl",
        "wslg",
        "ubuntu",
        "mintty",
        "putty",
        "explorer",
        "regedit",
        "mmc",
        "taskmgr",
        "msconfig",
        "control",
        "sechealthui",
        "code",
        "code - insiders",
        "cursor",
        "claude",
        "chatgpt",
        "copilot",
        "searchhost",
        "startmenuexperiencehost",
        "shellexperiencehost",
        "textinputhost",
    ]
)
_NAMED = re.compile(
    r"\bterminal\b|\bpower ?shell\b|\bcommand prompt\b|\bubuntu\b|\bwsl\b|\bregistry\b"
    r"|\bfile explorer\b|\bcontrol panel\b|\btask manager\b|\bwindows security\b|\bfirewall\b"
    r"|\brun\b|\bdisk (?:cleanup|management)\b|\buninstall\w*|\brecovery drive\b"
    r"|\bvisual studio\b|\bcursor\b|\bclaude\b|\bremote desktop\b",
    re.IGNORECASE,
)
_CAREFUL = re.compile(
    r"\b(?:send|submit|post|publish|share|reply|forward|invite|call|join|message|tweet"
    r"|pay|buy|purchase|order|checkout|check out|book|bid|donate|subscribe|transfer|trade|sell"
    r"|delete|remove|erase|clear|discard|reset|restore|format|empty|uninstall|install|update"
    r"|upgrade|download|overwrite|replace|don.?t save|save|move|rename|close|exit|quit|end"
    r"|cancel (?:plan|order|subscription)|unsubscribe|restart|shut ?down|sign ?(?:in|out|up)"
    r"|log ?(?:in|out|off)|disconnect|unlink|block|report|apply|confirm|yes|agree|accept|allow"
    r"|approve|authori[sz]e|grant|continue|proceed|turn off|disable|stop|enrol?l|register"
    r"|get|wi-?fi|airplane mode|bluetooth|network|vpn|tailscale"
    r"|run|execute|open file|upload|import|export|print|sync|(?:voice|stage) channel)\b",
    re.IGNORECASE,
)
_OK = re.compile(r"\s*(?:ok|okay|done|finish)\s*", re.IGNORECASE)
_BACK_OUT = re.compile(r"\s*(?:cancel|no|not now|back)\s*", re.IGNORECASE)
_LOOKS_ONLY = re.compile(
    r"\b(?:search|menu|next|previous|back|forward|expand|collapse|show|hide|more|less|view"
    r"|play|pause|mute|filter|sort|refresh|reload|zoom|scroll|tab)\b",
    re.IGNORECASE,
)
_SITE = re.compile(r"(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[a-z0-9._~/-]*)?", re.IGNORECASE)


# What may come before the verb: "ok hugo, can you please open ...", "in Paint, click ...".
_BEFORE = (
    r"(?:(?:hey|hi|ok|okay|hugo|please|now|then|go ahead and|(?:can|could|would|will) you"
    r"|i (?:want|need) you to|let.?s|try to)[\s,]+)*"
    r"(?:(?:in|on) [^,?]{1,40}?,? )?(?:please )?"
)
_DO = re.compile(
    _BEFORE + r"(?:re)?(?:open|launch|start|click|press|tap|type|select|choose|scroll|play|pause"
    r"|mute|unmute|close|minimi[sz]e|maximi[sz]e|toggle|use|enter|go to|switch to|turn (?:on|off)"
    r"|page down|fill (?:in|out)|do it for me)\b[\s:,]*\S",
    re.IGNORECASE,
)
# Ask Hugo answers about these itself, and mail is never Hugo's to click through.
_ASKS = re.compile(
    r"\b(?:e-?mails?|inbox|spam|unread|job applications?|portfolio|holdings|(?:my|the) notes"
    r"|(?:my|the) brief)\b",
    re.IGNORECASE,
)


def wants_doing(text: str) -> bool:
    """Whether the owner typed a task ("open Discord"), by its first verb. Code decides, so
    no model ever starts one, and a question goes to Ask Hugo's planner as always."""
    return _DO.match(text.strip()) is not None and _ASKS.search(text) is None


# After a task, what goes on with it: another thing to do, or a sum. Not enough on its own.
_MORE = re.compile(
    _BEFORE + r"(?:and |also |next )*(?:please )?"
    r"(?:work ?out|calculate|compute|add|subtract|multiply|divide|do(?! (?:i|we|you|they|my)\b)"
    r"|put|write|draw|set|make|change|clear|save|send|search|pick|try|zoom|undo|times|plus|minus"
    r"|divided by)\b[\s:,]*\S",
    re.IGNORECASE,
)
_SUM = re.compile(
    r"\d\s*(?:x|\*|\+|times?|plus|minus|divided by|multiplied by)\s*\d|\d\s[-/]\s\d", re.IGNORECASE
)
_OPENS = re.compile(_BEFORE + r"(?:re)?(?:open|launch)\b", re.IGNORECASE)


def goes_on(text: str) -> bool:
    """Whether what the owner typed right after a task goes on in the window it used. Opening a
    program starts afresh, and what Ask Hugo answers itself stays a question."""
    line = text.strip()
    if _OPENS.match(line) or _ASKS.search(line):
        return False
    return wants_doing(line) or _MORE.match(line) is not None or _SUM.search(line) is not None


_CLOSES = re.compile(
    _BEFORE + r"(?:close|quit|exit)\s+(?:the |my )?(.+?)(?:\s+(?:app|window|program))?"
    r"(?:\s+(?:please|now|again))*[\s.!?]*",
    re.IGNORECASE,
)
_ASKED = re.compile(
    r"\s*(?:(?:so|and|ok|okay|wait|hey|hugo)[\s,]+)*(?:did|have|has|is|was|are|were)\b",
    re.IGNORECASE,
)
_ABOUT = frozenset(
    [
        "so",
        "and",
        "ok",
        "okay",
        "wait",
        "hey",
        "hugo",
        "did",
        "have",
        "has",
        "is",
        "was",
        "are",
        "were",
        "you",
        "it",
        "that",
        "this",
        "the",
        "my",
        "do",
        "done",
        "work",
        "finish",
        "yet",
        "now",
        "already",
        "really",
        "actually",
    ]
)


def closing(goal: str) -> str | None:
    """What a goal that only closes one thing closes: a name, or "" for "it"."""
    found = _CLOSES.fullmatch(goal)
    if found is None or re.search(r",|\b(?:and|then)\b", found[1], re.IGNORECASE):
        return None
    name = found[1].lower()
    return "" if name in {"it", "that", "this", "window", "app", "program"} else name


def asks(text: str) -> bool:
    return _ASKED.match(text) is not None


def asks_after(text: str, goal: str) -> bool:
    """Whether a question right after a task is about it: it has no word that is not in the goal,
    so "did you get my mail?" stays a question for Ask Hugo."""
    words = _stems(text)
    return asks(text) and len(words) > 1 and words <= _stems(goal) | _stems(" ".join(_ABOUT))


def _stems(text: str) -> set[str]:
    return {re.sub(r"(?:ed|e)$", "", w) for w in re.findall(r"[a-z0-9]+", text.lower())}


def may_use(window: Window) -> bool:
    return (
        window.process.lower() not in _NOT_FOR_HUGO
        and _NAMED.search(window.title) is None
        and window_ok(window.process, window.title)
    )


def may_open(name: str) -> bool:
    """A program of the Start menu, by its name there."""
    return _NAMED.search(name) is None and window_ok(name, name)


def site_address(text: str, *, board_port: int) -> str | None:
    """The https address of a site the owner named, or None if it is none, or not for Hugo."""
    if _SITE.fullmatch(text) is None:
        return None
    parts = urlsplit(text if "://" in text else f"https://{text}")
    address = f"https://{parts.netloc}{parts.path}"
    return address if pages_ok("chrome", [address], board_port=board_port) else None


def named(name: str, goal: str) -> bool:
    careful = " ".join(found[0] for found in _CAREFUL.finditer(name))
    return bool(_stems(careful or name) & _stems(goal))


def needs_yes(window: Window, control: Control, *, dialog: Sequence[str] | None) -> bool:
    """Whether pressing or filling this control waits for the owner. `dialog` is the title and
    the plain text of the dialog that shows it, or None when it is not in one."""
    if control.can == "type":
        return control.state != "empty"  # filling a field replaces what is in it
    name = control.name
    if _BACK_OUT.fullmatch(name):
        return False
    if _CAREFUL.search(name):
        return True
    if _OK.fullmatch(name):
        return dialog is None or any(_CAREFUL.search(t) for t in dialog)
    if dialog is not None and any(_CAREFUL.search(t) for t in dialog):
        return True
    web = window.process.lower() in BROWSERS
    return web and control.kind in {"Button", "SplitButton"} and _LOOKS_ONLY.search(name) is None
