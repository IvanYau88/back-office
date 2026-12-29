"""Windows Hugo never looks into, checked in code before it reads or photographs anything:
The Hub, email, banking, and password managers.

Two checks, because a browser's title does not say enough:

1. `window_ok` on the front window's program and title, before anything inside it is read.
2. `pages_ok` on the addresses of the pages it shows, before its controls reach the model and
   before any picture. A browser whose address cannot be read is refused, and so is a page
   that is not http(s). A window that shows a password field is refused by `job.py`.

shortcut: a list cannot name every bank and mail site; add one here when it is missing.
"""

import re
from collections.abc import Sequence
from urllib.parse import urlsplit

BROWSERS = frozenset(
    [
        "chrome",
        "msedge",
        "firefox",
        "brave",
        "opera",
        "vivaldi",
        "arc",
        "iexplore",
        "librewolf",
        "waterfox",
        "zen",
    ]
)
# Program names in lower case, without .exe. A remote desktop hides what it shows.
PROGRAMS = frozenset(
    [
        "outlook",
        "olk",
        "hxoutlook",
        "hxmail",
        "thunderbird",
        "mailspring",
        "emclient",
        "mailbird",
        "protonmail",
        "postbox",
        "1password",
        "bitwarden",
        "keepass",
        "keepassxc",
        "lastpass",
        "dashlane",
        "nordpass",
        "roboform",
        "protonpass",
        "enpass",
        "keeperpasswordmanager",
        "credentialuibroker",
        "consent",
        "lockapp",
        "logonui",
        "mstsc",
        "msrdc",
        "vmconnect",
        "vmware",
        "virtualboxvm",
        "teamviewer",
        "anydesk",
    ]
)
_TITLE = re.compile(
    r"\bthe hub\b|\bhugo_board|\b(?:g|e-?|web|hot|proton |yahoo )?mail\b|\binbox\b|\boutlook\b"
    r"|\bbank(?:ing|s)?\b|\bcredit union\b|\bpaypal\b|\bvenmo\b|\bzelle\b|\bcash app\b"
    r"|\bchase\b|\bwells fargo\b|\bciti(?:bank)?\b|\bcapital one\b|\bamerican express\b"
    r"|\brobinhood\b|\bfidelity\b|\bschwab\b|\bvanguard\b|\bcoinbase\b"
    r"|\bpasswords?\b|\b1password\b|\bbitwarden\b|\blastpass\b|\bkeepass\w*|\bdashlane\b"
    r"|\bvault\b|\bcredential\w*",
    re.IGNORECASE,
)
_SITES = [
    "mail.google.com",
    "outlook.com",
    "outlook.live.com",
    "outlook.office.com",
    "outlook.office365.com",
    "mail.yahoo.com",
    "proton.me",
    "protonmail.com",
    "mail.aol.com",
    "icloud.com",
    "fastmail.com",
    "zoho.com",
    "gmx.com",
    "mail.com",
    "tutanota.com",
    "tuta.com",
    "hey.com",
    "chase.com",
    "bankofamerica.com",
    "wellsfargo.com",
    "citi.com",
    "citibankonline.com",
    "capitalone.com",
    "usbank.com",
    "pnc.com",
    "truist.com",
    "td.com",
    "ally.com",
    "discover.com",
    "americanexpress.com",
    "sofi.com",
    "chime.com",
    "navyfederal.org",
    "usaa.com",
    "schwab.com",
    "fidelity.com",
    "vanguard.com",
    "etrade.com",
    "robinhood.com",
    "webull.com",
    "interactivebrokers.com",
    "coinbase.com",
    "kraken.com",
    "paypal.com",
    "venmo.com",
    "cash.app",
    "wise.com",
    "revolut.com",
    "zellepay.com",
    "mint.com",
    "plaid.com",
    "hsbc.com",
    "1password.com",
    "bitwarden.com",
    "lastpass.com",
    "dashlane.com",
    "nordpass.com",
    "keepersecurity.com",
    "roboform.com",
    "enpass.io",
    "passwords.google.com",
    "accounts.google.com",
    "login.live.com",
    "login.microsoftonline.com",
]
_HOST_WORD = re.compile(r"(?:^|[.-])(?:web|e)?mail(?:[.-]|$)|bank|creditunion|password")


def window_ok(process: str, title: str) -> bool:
    return process.lower() not in PROGRAMS and _TITLE.search(title) is None


def pages_ok(process: str, addresses: Sequence[str], *, board_port: int) -> bool:
    if not addresses:
        return process.lower() not in BROWSERS
    return all(_page_ok(a, board_port) for a in addresses)


def _page_ok(address: str, board_port: int) -> bool:
    try:
        parts = urlsplit(address)
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        return False
    if parts.scheme not in {"http", "https"} or not host:
        return False
    if port == board_port or host.endswith(".ts.net"):  # The Hub, here or over Tailscale
        return False
    if any(host == site or host.endswith("." + site) for site in _SITES):
        return False
    return _HOST_WORD.search(host) is None
