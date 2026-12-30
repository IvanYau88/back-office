"""The all-day check's reading and judging, on made-up logs and readings. No model, no Windows."""

import random
from datetime import datetime

import pytest
from scripts import all_day_check as check

from hugo.mail.message import parse_message

LOAD = """time=2026-12-30T10:37:15 level=INFO msg="starting llama-server" cmd="..."
  Device 0: AMD Radeon RX 7800 XT, gfx1101 (0x1101), Wave Size: 32, VRAM: 16368 MiB
ggml_cuda_init: found 1 ROCm devices (Total VRAM: 16368 MiB):
load_tensors: loading model tensors, this can take a while... (load_mode = none)
load_tensors: offloaded 49/49 layers to GPU
load_tensors: loading model tensors, this can take a while... (load_mode = none)
load_tensors: offloaded 5/5 layers to GPU
"""
ASKED = """srv  update:  - cache state: 2 prompts, 969.481 MiB (limits: 4096.000 MiB, 8192 tokens)
slot print_timing: id  0 | task 8 | draft acceptance = 0.85185 (   23 accepted /    27 generated)
srv  update:  - cache state: 1 prompts, 11.346 MiB (limits: 4096.000 MiB, 8192 tokens)
"""


def samples(private: list[float], card: float = 10.0, ram_free: float = 12.0) -> list[check.Sample]:
    return [check.Sample(i * 10.0, card, ram_free, 2.0, gib) for i, gib in enumerate(private)]


def failed(log: str, readings: list[check.Sample], counts: dict[str, int] | None) -> list[str]:
    return [words for ok, words in check.verdicts(check.read_log(log), readings, counts) if not ok]


GOOD_EVAL = {"emails": 168, "correct": 158, "hidden": 0, "scams_through": 1}


def test_a_good_run_passes_every_check() -> None:
    facts = check.read_log(LOAD + ASKED)
    assert facts.layers == ((49, 49), (5, 5))
    assert (facts.drafted, facts.draft_accepted) == (27, 23)
    assert (facts.prompt_cache_mib, facts.prompt_cache_limit_mib) == (969.481, 4096.0)
    # Memory that fills in the first quarter and then stays flat is a cache, not a leak.
    assert failed(LOAD + ASKED, samples([1, 4, 8, 8, 8, 8, 8, 8]), GOOD_EVAL) == []


@pytest.mark.parametrize(
    ("log", "readings", "counts", "words"),
    [
        (LOAD.replace("= none", "= mmap") + ASKED, samples([3.0] * 8), None, "not mapped"),
        (LOAD + ASKED.replace("4096.000", "8192.000"), samples([3.0] * 8), None, "limited to 4 GB"),
        (LOAD * 2 + ASKED, samples([3.0] * 8), None, "loaded once"),
        (LOAD.replace("49/49", "40/49") + ASKED, samples([3.0] * 8), None, "fully on the card"),
        (LOAD, samples([3.0] * 8), None, "draft model"),
        (LOAD + ASKED, samples([3.0] * 8, card=14.5), None, "stayed free"),
        (LOAD + ASKED, samples([3.0] * 8, ram_free=3.2), None, "of RAM free"),
        (LOAD + ASKED, samples([1, 2, 3, 4, 5, 6, 7, 8]), None, "climbing"),
        (LOAD + ASKED, samples([3.0] * 8), {**GOOD_EVAL, "correct": 157}, "at least 158"),
        (LOAD + ASKED, samples([3.0] * 8), {**GOOD_EVAL, "hidden": 1}, "important email hidden"),
        (LOAD + ASKED, samples([3.0] * 8), {**GOOD_EVAL, "scams_through": 2}, "1 scam"),
    ],
)
def test_each_problem_fails_its_own_check(
    log: str, readings: list[check.Sample], counts: dict[str, int] | None, words: str
) -> None:
    (only,) = failed(log, readings, counts)
    assert words in only


def test_too_few_readings_are_refused() -> None:
    with pytest.raises(check.CheckError, match="too few"):
        check.ram_growth(samples([1.0] * 7))


def test_eval_counts_a_scam_filed_as_anything_else_as_let_through() -> None:
    confusion = {"spam": {"spam": 50, "newsletter": 1}, "important": {"important": 40}}
    metrics = {"emails": 168, "correct": 158, "hidden_from_owner": 0, "confusion": confusion}
    assert check.eval_counts(metrics) == GOOD_EVAL


@pytest.mark.parametrize(
    ("start", "minutes", "overlaps"),
    [
        ("2026-12-30T12:00", 120, False),
        ("2026-12-31T00:30", 120, True),
        ("2026-12-30T23:50", 120, False),
        ("2026-12-31T03:30", 15, True),
        ("2026-12-31T04:01", 120, False),
        ("2026-12-30T23:59", 150, True),
    ],
)
def test_the_nightly_sort_is_left_alone(start: str, minutes: int, overlaps: bool) -> None:
    assert check.overlaps_nightly(datetime.fromisoformat(start), minutes, "02:30") is overlaps


def test_made_up_emails_are_readable_and_never_real_addresses() -> None:
    rng = random.Random(1)
    for number in range(len(check.TEMPLATES)):
        message = parse_message(check.made_up_email(number, rng))
        assert message.sender_address.endswith(".example")
        assert "{n}" not in message.subject + message.snippet


def test_a_reading_that_is_not_four_numbers_is_skipped() -> None:
    assert check.parse_sample("Get-Counter : error", 0.0) is None
    sample = check.parse_sample("1073741824 2048 0 0", 5.0)
    assert sample == check.Sample(5.0, 1.0, 2.0, 0.0, 0.0)
