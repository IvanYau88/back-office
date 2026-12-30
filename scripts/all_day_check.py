"""One command that checks Hugo can run all day on this PC, for use after an Ollama, driver, or
Windows update:

    uv run python -m scripts.all_day_check            # 2 hours of made-up emails, then the dev eval
    uv run python -m scripts.all_day_check --minutes 15 --skip-eval    # a quick look

It loads the model fresh, sorts made-up emails through Hugo's own path in a throwaway database,
and reads what happened from Ollama's server.log and Windows' own counters, because `ollama ps`
can be wrong. It never reads mail or the held-out set, and changes no setting. The dev eval saves
its run in `data/eval/runs/` as always; only its counts are shown here.
"""

import argparse
import json
import random
import re
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from hugo.brain.mailstate import SenderHistory
from hugo.brain.store import Brain
from hugo.config import AppConfig, Backend, load_config, loopback_address
from hugo.mail.message import parse_message
from hugo.model.http import send_json
from hugo.skills.loader import load_skill
from hugo.triage.pipeline import SKILL_NAME, decide_email
from hugo.triage.signals import model_input, signals_for
from hugo.wiring import model_client

GIB = 2**30
FULL_MINUTES = 120
MIN_FREE_CARD_GIB = 2.0
MAX_PROMPT_CACHE_MIB = 4096  # what LLAMA_ARG_CACHE_RAM sets: docs/all-day.md
MIN_FREE_RAM_GIB = 4.0  # below this, Windows slows down
MAX_RAM_GROWTH_GIB = 0.25  # between the early and the last part of the run
MIN_CORRECT, MAX_HIDDEN, MAX_SCAMS_THROUGH = 158, 0, 1  # of the 168 dev emails

# (sender, subject, body): all invented. `{n}` is a new number in every email.
TEMPLATES = (
    ("Riverside Dental <office@riverside-dental.example>", "Please confirm your visit on day {n}",
     "Your cleaning is booked for 3:40 PM. Reply or call us by noon if you need to move it."),
    ("Cityline Power <billing@cityline.example>", "Your bill {n} is ready",
     "Amount due: ${n}.20. Autopay is off, so please pay by the due date to avoid a late fee."),
    ("Weekly Fold <letters@weeklyfold.example>", "Issue {n}: small kitchens, big ideas",
     "This week we look at narrow shelves, folding tables, and one very good soup."),
    ("Maple Street Books <hello@maplestreet.example>", "{n} paperbacks on sale this weekend",
     "Take 20% off every paperback until Sunday night. Members get free delivery."),
    ("Parcel Desk <no-reply@parceldesk.example>", "Package {n} is out for delivery",
     "Your package left the depot this morning and should arrive before 6 PM."),
    ("Alex Moreno <alex.moreno@mailbox.example>", "Re: the lease, page {n}",
     "Can you look at the second page and tell me if the dates are right? I need it by Friday."),
    ("Account Team <security@verify-login-center.example>", "Your account {n} will be closed",
     "We found a problem. Send your password and card number within 24 hours to keep access."),
    ("Jordan Pike <jordan@growthpartners.example>", "Quick question {n}",
     "I help companies like yours book more meetings. Do you have 15 minutes on Tuesday?"),
    ("Friendbook <notify@friendbook.example>", "{n} people liked your photo",
     "Sam, Priya and others liked your photo. See what your friends are saying."),
    ("Harbor Bank <alerts@harborbank.example>", "Sign-in from a new device, code {n}",
     "We noticed a sign-in from a new device. If this was not you, call the number on your card."),
)  # fmt: skip


class CheckError(Exception):
    """The check cannot run, or cannot trust what it measured."""


@dataclass(frozen=True)
class Sample:
    """One reading of Windows' counters, in GiB. Private memory leaves out the mapped file."""

    at: float  # seconds since the first email
    card_used: float
    ram_free: float
    server_working: float
    server_private: float


@dataclass(frozen=True)
class LogFacts:
    """What Ollama's server.log says about the model loads in one stretch of the log."""

    loads: int
    layers: tuple[tuple[int, int], ...]  # (on the card, in all): the model, then its draft
    load_modes: tuple[str, ...]
    card_total_gib: float | None
    drafted: int
    draft_accepted: int
    prompt_cache_mib: float  # the largest seen
    prompt_cache_limit_mib: float | None

    @property
    def fully_on_card(self) -> bool:
        return bool(self.layers) and all(on == total for on, total in self.layers)


def read_log(text: str) -> LogFacts:
    cache = re.findall(r"cache state: \d+ prompts, ([\d.]+) MiB \(limits: ([\d.]+) MiB", text)
    drafts = re.findall(r"draft acceptance = [\d.]+ \(\s*(\d+) accepted /\s*(\d+) generated", text)
    total = re.search(r"Total VRAM: (\d+) MiB", text)
    return LogFacts(
        loads=text.count('msg="starting llama-server"'),
        layers=tuple(
            (int(on), int(of)) for on, of in re.findall(r"offloaded (\d+)/(\d+) layers", text)
        ),
        load_modes=tuple(re.findall(r"\(load_mode = (\w+)\)", text)),
        card_total_gib=int(total[1]) / 1024 if total else None,
        drafted=sum(int(made) for _, made in drafts),
        draft_accepted=sum(int(kept) for kept, _ in drafts),
        prompt_cache_mib=max((float(size) for size, _ in cache), default=0.0),
        prompt_cache_limit_mib=float(cache[-1][1]) if cache else None,
    )


def ram_growth(samples: Sequence[Sample]) -> float:
    """How much the server's memory grew, in GiB, from the second quarter to the last quarter.

    The first quarter is left out: the caches fill then, which is not a leak.
    """
    if len(samples) < 8:
        raise CheckError("too few memory readings to judge")
    quarter = len(samples) // 4
    early, late = samples[quarter : 2 * quarter], samples[-quarter:]
    return max(
        statistics.median(s.server_working for s in late)
        - statistics.median(s.server_working for s in early),
        statistics.median(s.server_private for s in late)
        - statistics.median(s.server_private for s in early),
    )


def overlaps_nightly(start: datetime, minutes: int, nightly: str) -> bool:
    """Whether a run from `start` could touch the nightly sort: 15 minutes before to 90 after."""
    hour, minute = map(int, nightly.split(":"))
    end = start + timedelta(minutes=minutes + 15)  # the dev eval takes under 15 minutes
    for day in (0, 1):
        sort = start.replace(hour=hour, minute=minute, second=0) + timedelta(days=day)
        if start < sort + timedelta(minutes=90) and end > sort - timedelta(minutes=15):
            return True
    return False


def made_up_email(number: int, rng: random.Random) -> bytes:
    sender, subject, body = TEMPLATES[number % len(TEMPLATES)]
    n = str(rng.randint(100, 9999))
    lines = [body.replace("{n}", n)]
    lines += [
        f"Reference {rng.randint(10**6, 10**7)}, line {i}." for i in range(rng.randint(2, 12))
    ]
    text = f"From: {sender}\r\nSubject: {subject.replace('{n}', n)}\r\n\r\n" + "\r\n".join(lines)
    return text.encode()


# --- the PC ------------------------------------------------------------------------------------


def powershell(script: str) -> list[str]:
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]


def server_log() -> Path:
    script = "[Console]::Out.Write($env:LOCALAPPDATA)"
    folder = subprocess.run(powershell(script), capture_output=True, text=True, check=True).stdout
    path = subprocess.run(["wslpath", folder], capture_output=True, text=True, check=True).stdout
    log = Path(path.strip()) / "Ollama" / "server.log"
    if not log.is_file():
        raise CheckError(f"no Ollama log at {log}")
    return log


# Every 5 seconds: bytes used on all cards, MB of RAM free, and the model server's memory.
# Stopping powershell.exe from WSL can leave the Windows side running, so it also ends by itself
# when nobody reads its output.
SAMPLER = r"""
while ($true) {
  $c = (Get-Counter '\GPU Adapter Memory(*)\Dedicated Usage','\Memory\Available MBytes').CounterSamples
  $gpu = ($c | Where-Object Path -like '*dedicated usage' | Measure-Object CookedValue -Sum).Sum
  $ram = ($c | Where-Object Path -like '*available mbytes').CookedValue
  $p = Get-Process llama-server -ErrorAction SilentlyContinue
  $ws = ($p | Measure-Object WorkingSet64 -Sum).Sum
  $private = ($p | Measure-Object PrivateMemorySize64 -Sum).Sum
  $line = '{0:F0} {1:F0} {2:F0} {3:F0}' -f $gpu, $ram, [double]$ws, [double]$private
  try { [Console]::Out.WriteLine($line) } catch { exit }
  Start-Sleep 4
}
"""  # noqa: E501


def parse_sample(line: str, at: float) -> Sample | None:
    try:
        card, ram, working, private = (float(part) for part in line.split())
    except ValueError:
        return None
    return Sample(at, card / GIB, ram / 1024, working / GIB, private / GIB)


class Sampler:
    """Windows' counters, read in one PowerShell that ends with the `with` block."""

    def __init__(self) -> None:
        self.samples: list[Sample] = []

    def __enter__(self) -> Sampler:
        self._started = time.monotonic()
        self._process = subprocess.Popen(powershell(SAMPLER), stdout=subprocess.PIPE, text=True)
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()
        return self

    def _read(self) -> None:
        assert self._process.stdout is not None
        for line in self._process.stdout:
            sample = parse_sample(line, time.monotonic() - self._started)
            if sample is not None:
                self.samples.append(sample)

    def __exit__(self, *_: object) -> None:
        self._process.terminate()
        self._process.wait()
        self._thread.join(timeout=5)


def unload(config: AppConfig) -> None:
    """Unload Hugo's model, so a run starts with empty caches, and the card is free after it.
    Refuses if another model is loaded."""
    address = loopback_address(config.model.base_url)
    loaded = send_json(address, config.model, "GET", "/api/ps", None).get("models") or []
    others = [m.get("name") for m in loaded if m.get("name") != config.model.name]
    if others:
        raise CheckError(f"another model is loaded ({', '.join(map(str, others))}): try later")
    if loaded:
        body = {"model": config.model.name, "keep_alive": 0}
        send_json(address, config.model, "POST", "/api/generate", body)
        time.sleep(10)


# --- the run -----------------------------------------------------------------------------------


def sort_made_up_emails(config: AppConfig, minutes: float, every_s: float) -> dict[str, Any]:
    rng = random.Random(20261230)
    attempts, seconds, unanswered = [], [], 0
    checked_at = datetime.now(UTC).isoformat()
    with tempfile.TemporaryDirectory(prefix="hugo-all-day-") as folder:
        throwaway = replace(config, paths=replace(config.paths, data_dir=Path(folder)))
        brain = Brain.open(throwaway.paths.state_db)
        try:
            model = model_client(throwaway, brain)
            skill = load_skill(config.paths.skills_dir, SKILL_NAME, owner="the owner")
            end = time.monotonic() + minutes * 60
            with brain.run("all-day-check", dry_run=True) as run:
                number = 0
                while time.monotonic() < end:
                    began = time.monotonic()
                    message = parse_message(made_up_email(number, rng))
                    history = SenderHistory(message.sender_address, 0, number % 5, checked_at)
                    signals = signals_for(message, history, in_spam=False)
                    decided = decide_email(
                        brain, model, run, skill=skill, sender=message.sender_address,
                        payload=model_input(message, signals), signals=signals,
                        item_ref=f"made-up:{number}",
                    )  # fmt: skip
                    number += 1
                    if decided.status == "model_error":
                        raise CheckError(f"the model failed: {decided.reason}")
                    unanswered += decided.status != "labelled"
                    if decided.model_decision is not None:
                        seconds.append(decided.seconds)
                        attempts += [a.reply for a in decided.model_decision.attempts if a.reply]
                    if number % 30 == 0:
                        print(f"  {number} emails sorted", flush=True)
                    time.sleep(max(0.0, min(every_s - (time.monotonic() - began),
                                            end - time.monotonic())))  # fmt: skip
        finally:
            brain.close()
    if len(seconds) < 2:
        raise CheckError("too few emails were sorted to judge")
    return {
        "emails": number,
        "without_a_label": unanswered,
        "first_email_s": seconds[0],  # with the model load
        "seconds_per_email": statistics.median(seconds[1:]),
        "read_tokens_per_s": statistics.median(a.prompt_tokens_per_s or 0 for a in attempts[1:]),
        "write_tokens_per_s": statistics.median(
            a.generation_tokens_per_s or 0 for a in attempts[1:]
        ),
    }


def dev_eval(config: AppConfig, config_path: Path) -> dict[str, int]:
    """The dev eval's counts. Its printed report names senders, so it is never shown here."""
    command = [sys.executable, "-m", "hugo", "--config", str(config_path)]
    command += ["eval", "run", "--set", "dev", "--name", "all-day-check"]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    saved = re.search(r"^saved (.+)$", done.stdout, re.MULTILINE)
    if done.returncode or saved is None:
        raise CheckError("the dev eval did not finish: run `hugo eval run --set dev` to see why")
    run = json.loads((config.paths.data_dir.parent / saved[1]).read_text(encoding="utf-8"))
    return eval_counts(run["metrics"])


def eval_counts(metrics: dict[str, Any]) -> dict[str, int]:
    spam = metrics["confusion"].get("spam", {})
    return {
        "emails": metrics["emails"],
        "correct": metrics["correct"],
        "hidden": metrics["hidden_from_owner"],
        "scams_through": sum(spam.values()) - spam.get("spam", 0),
    }


def verdicts(
    log: LogFacts, samples: Sequence[Sample], counts: dict[str, int] | None
) -> list[tuple[bool, str]]:
    if log.card_total_gib is None:
        raise CheckError("Ollama's log does not say how big the card is: its format changed")
    free = log.card_total_gib - max(s.card_used for s in samples)
    growth = ram_growth(samples)
    ram = min(s.ram_free for s in samples)
    layers = ", ".join(f"{on}/{of}" for on, of in log.layers) or "none found"
    kept = f"{log.draft_accepted} of {log.drafted} drafted tokens kept"
    limit = log.prompt_cache_limit_mib
    mapped = set(log.load_modes) != {"none"}
    checks = [
        (not mapped, f"the model file is not mapped into RAM ({', '.join(log.load_modes)})"),
        (
            limit is None or limit <= MAX_PROMPT_CACHE_MIB,
            f"the store of past prompts is limited to 4 GB (limit {limit} MiB)",
        ),
        (log.loads == 1, f"the model was loaded once and stayed ({log.loads} loads)"),
        (log.fully_on_card, f"the model is fully on the card (layers: {layers})"),
        (log.draft_accepted > 0, f"the draft model is active ({kept})"),
        (free >= MIN_FREE_CARD_GIB, f"at least 2 GiB of the card stayed free ({free:.1f} GiB)"),
        (ram >= MIN_FREE_RAM_GIB, f"Windows kept at least 4 GiB of RAM free ({ram:.1f} GiB)"),
        (growth <= MAX_RAM_GROWTH_GIB, f"RAM use is not climbing ({growth:+.2f} GiB)"),
    ]
    if counts is not None:
        checks += [
            (counts["correct"] >= MIN_CORRECT,
             f"the dev eval gets at least 158 right ({counts['correct']} of {counts['emails']})"),
            (counts["hidden"] <= MAX_HIDDEN, f"no important email hidden ({counts['hidden']})"),
            (counts["scams_through"] <= MAX_SCAMS_THROUGH,
             f"at most 1 scam let through ({counts['scams_through']})"),
        ]  # fmt: skip
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description="Check that Hugo can run all day on this PC.")
    parser.add_argument("--config", type=Path, default=Path("hugo.toml"))
    parser.add_argument("--minutes", type=int, default=FULL_MINUTES)
    parser.add_argument("--every", type=float, default=20.0, help="seconds between emails")
    parser.add_argument("--skip-eval", action="store_true")
    args = parser.parse_args()
    config = load_config(args.config)
    if config.model.backend is not Backend.OLLAMA:
        raise CheckError("this check reads Ollama's log, and hugo.toml names another server")
    now = datetime.now(ZoneInfo(config.runtime.time_zone))
    if overlaps_nightly(now, args.minutes, config.runtime.nightly_triage):
        raise CheckError("this would run into the nightly sort: start it at another time")

    version = send_json(
        loopback_address(config.model.base_url), config.model, "GET", "/api/version", None
    ).get("version")
    log_path = server_log()
    unload(config)
    offset = log_path.stat().st_size
    print(f"Ollama {version}, {config.model.name}: {args.minutes} minutes of made-up emails")
    with Sampler() as sampler:
        speed = sort_made_up_emails(config, args.minutes, args.every)
    counts = None if args.skip_eval else dev_eval(config, args.config)
    unload(config)
    if log_path.stat().st_size < offset:
        raise CheckError("Ollama restarted during the check, so its log is incomplete")
    with log_path.open("rb") as stream:
        stream.seek(offset)
        log = read_log(stream.read().decode("utf-8", errors="replace"))

    folder = config.paths.data_dir / "bench" / "all-day"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{now:%Y%m%d-%H%M%S}.json"
    record = {"ollama": version, "minutes": args.minutes, "speed": speed, "eval": counts,
              "log": asdict(log), "samples": [asdict(s) for s in sampler.samples]}  # fmt: skip
    out.write_text(json.dumps(record, indent=1), encoding="utf-8")

    checks = verdicts(log, sampler.samples, counts)
    ram = [s.ram_free for s in sampler.samples]
    print(f"\nEach email: {speed['seconds_per_email']:.2f} s, "
          f"reads {speed['read_tokens_per_s']:.0f} and writes {speed['write_tokens_per_s']:.0f} "
          f"tokens a second")  # fmt: skip
    print(f"Graphics memory used, at most: {max(s.card_used for s in sampler.samples):.1f} GiB")
    print(f"Model server RAM, at most: {max(s.server_working for s in sampler.samples):.1f} GiB")
    print(f"Windows RAM free, at least: {min(ram):.1f} GiB")
    limit, modes = log.prompt_cache_limit_mib, ", ".join(log.load_modes)
    print(f"Prompt cache, at most: {log.prompt_cache_mib:.0f} MiB (limit {limit}); load: {modes}\n")
    for passed, words in checks:
        print(f"{'pass' if passed else 'FAIL'}  {words}")
    if args.minutes < FULL_MINUTES or args.skip_eval:
        print("\nThis was a short check. The full one is 120 minutes with the dev eval.")

    print(f"\nsaved {out}")
    return 0 if all(passed for passed, _ in checks) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except CheckError as exc:
        sys.exit(f"cannot check: {exc}")
