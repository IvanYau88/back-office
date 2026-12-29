import io
import json
from pathlib import Path

import pytest

from hugo.brain.health import model_health
from hugo.brain.store import Brain
from hugo.cli import main
from hugo.mail.imap import MailClient
from tests.fakes import FakeLlamaServer, FakeOllama, fake_port
from tests.mail_fakes import FakeImap, raw_email
from tests.skill_fakes import write_skill
from tests.test_evals import RIGHT, ROWS, write_eval_set

CONFIG = """
[model]
backend = "ollama"
name = "fake-model"
base_url = "http://127.0.0.1:11434"
num_ctx = 4096
temperature = 0.0
connect_timeout_s = 1.0
request_timeout_s = 1.0

[limits]
max_retries = 2

[paths]
data_dir = "data"
skills_dir = "skills"
env_file = ".env"

[mail]
host = "imap.mail.yahoo.com"
timeout_s = 5.0

[triage]
inbox_limit = 10
spam_limit = 5
history_days = 7
allow_moves = false
"""


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "hugo.toml"
    path.write_text(CONFIG)
    return path


def hugo(config: Path, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(["--config", str(config), *args], out=out)
    return code, out.getvalue()


def test_init_creates_the_brain_and_the_mirror(tmp_path: Path, config: Path) -> None:
    code, out = hugo(config, "brain", "init")
    assert code == 0
    assert (tmp_path / "data" / "state.db").is_file()
    assert (tmp_path / "data" / "MEMORY.md").read_text().startswith("# What Hugo knows")
    assert "brain ready" in out


def test_a_stated_fact_is_logged_listed_and_mirrored(tmp_path: Path, config: Path) -> None:
    assert hugo(config, "fact", "add", "My dentist is Dr Lee.")[0] == 0
    code, listing = hugo(config, "fact", "list")
    assert code == 0
    assert "approved general  My dentist is Dr Lee." in listing
    code, log = hugo(config, "log")
    kinds = [line.split()[3:5] for line in log.splitlines()]
    assert kinds == [["run_started", "code"], ["memory_change", "owner"], ["run_finished", "code"]]
    assert "My dentist is Dr Lee." in (tmp_path / "data" / "MEMORY.md").read_text()
    code, status = hugo(config, "brain", "status")
    assert "facts     1" in status
    assert "cli  live  done" in status


def test_refusals_exit_1_with_the_reason(config: Path, capsys: pytest.CaptureFixture[str]) -> None:
    hugo(config, "fact", "add", "A fact.")
    assert hugo(config, "fact", "approve", "1")[0] == 1
    assert "not proposed" in capsys.readouterr().err
    assert hugo(config, "fact", "add", "A fact.", "--scope", "everyone")[0] == 1
    assert "is not a scope" in capsys.readouterr().err
    assert hugo(config, "fact", "retire", "99")[0] == 1
    assert "no fact 99" in capsys.readouterr().err


def test_a_bad_config_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text(CONFIG.replace("127.0.0.1", "example.com"))
    assert hugo(bad, "brain", "status")[0] == 2
    assert "loopback" in capsys.readouterr().err


def test_recall_shows_the_gate_decision(tmp_path: Path, config: Path) -> None:
    write_skill(tmp_path / "skills", "sorter")
    hugo(config, "fact", "add", "Lee is my doctor.", "--scope", "sender:lee@clinic.example")
    code, out = hugo(config, "memory", "recall", "sorter", "--sender", "lee@clinic.example")
    assert code == 0
    trace = json.loads(out.split("\nFact:")[0])
    assert trace["needed"] is True
    assert trace["facts"] == [1]
    assert out.rstrip().endswith("Fact: Lee is my doctor.")


def test_skill_check_reports_each_file(tmp_path: Path, config: Path) -> None:
    write_skill(tmp_path / "skills", "sorter")
    (tmp_path / "skills" / "broken.md").write_text("not a skill")
    code, out = hugo(config, "skill", "check")
    assert code == 1
    assert "FAIL broken:" in out
    assert "ok   sorter v1: 2 steps, 2 NEVER rules, 3 examples" in out
    assert hugo(config, "skill", "check", "sorter")[0] == 0
    assert hugo(config, "skill", "list")[1].split() == ["broken", "sorter"]


def test_lesson_list_and_mirror_commands_work_on_an_empty_brain(config: Path) -> None:
    assert hugo(config, "lesson", "list")[1].strip() == "no lessons"
    code, out = hugo(config, "memory", "mirror")
    assert code == 0
    assert "MEMORY.md" in out


def test_log_can_show_one_run(config: Path) -> None:
    hugo(config, "fact", "add", "First.")
    hugo(config, "fact", "add", "Second.")
    _, everything = hugo(config, "log")
    first_run = everything.splitlines()[0].split()[2]
    code, out = hugo(config, "log", "--run", first_run)
    assert code == 0
    assert len(out.splitlines()) == 3
    assert {line.split()[2] for line in out.splitlines()} == {first_run}


def test_status_lists_runs_newest_first_even_within_one_second(config: Path) -> None:
    for statement in ("First.", "Second.", "Third."):
        hugo(config, "fact", "add", statement)
    _, log = hugo(config, "log")
    started = [line.split()[2] for line in log.splitlines() if " run_started " in line]
    _, status = hugo(config, "brain", "status")
    listed = [line.split()[0] for line in status.splitlines() if line.startswith("  run-")]
    assert listed == list(reversed(started))


def model_check_config(tmp_path: Path, fake: FakeOllama) -> Path:
    port = fake_port(fake)
    path = tmp_path / "hugo.toml"
    path.write_text(
        CONFIG.replace('name = "fake-model"', f'name = "{fake.name}"').replace(
            "127.0.0.1:11434", f"127.0.0.1:{port}"
        )
    )
    return path


def test_model_check_proves_the_model_is_local_and_answers_in_the_schema(
    tmp_path: Path,
) -> None:
    labels = ["receipts_bills", "newsletter", "spam", "cold_outreach", "important"]
    answers: list[str | dict[str, object]] = [json.dumps({"label": label}) for label in labels]
    fake = FakeOllama(answers=answers)
    code, out = hugo(model_check_config(tmp_path, fake), "model", "check")
    assert code == 0
    assert "backend   ollama" in out
    assert "local     yes, verified before any request" in out
    assert "schema-valid answers 5/5" in out
    assert "prompt 1500.0 tok/s, output 60.0 tok/s" in out
    trace = Path(out.split("trace ")[1].strip())
    assert trace.is_file()
    assert len(trace.read_text().splitlines()) == 5
    assert all(chat["think"] is False for chat in fake.chats)
    _, status = hugo(model_check_config(tmp_path, FakeOllama()), "brain", "status")
    assert "model-check  dry run  done" in status


def test_model_check_fails_when_answers_stay_invalid(tmp_path: Path) -> None:
    answers: list[str | dict[str, object]] = ['{"label": "delete"}'] * 3
    answers += ['{"label": "spam"}'] * 4
    fake = FakeOllama(answers=answers)
    code, out = hugo(model_check_config(tmp_path, fake), "model", "check", "--think")
    assert code == 1
    assert "needs_owner" in out
    assert "schema-valid answers 4/5" in out
    assert all(chat["think"] is True for chat in fake.chats)


def test_model_check_refuses_a_cloud_model_loudly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeOllama(name="gpt-oss:120b-cloud")
    code, _ = hugo(model_check_config(tmp_path, fake), "model", "check")
    assert code == 1
    assert "is an Ollama cloud model" in capsys.readouterr().err
    assert fake.requests == []


def test_model_check_names_a_server_without_the_model_and_records_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeOllama(listed=())
    path = model_check_config(tmp_path, fake)
    port = path.read_text().split("127.0.0.1:")[1].split('"')[0]
    code, _ = hugo(path, "model", "check")
    assert code == 1
    assert capsys.readouterr().err == (
        f"refused: the server on 127.0.0.1:{port} has no model gemma4:12b-it-q4_K_M (it lists "
        "no models); another Ollama may hold the port, or run `ollama pull gemma4:12b-it-q4_K_M`\n"
    )
    brain = Brain.open(tmp_path / "data" / "state.db")
    health = model_health(brain.conn)
    assert health is not None
    assert not health.ok
    fake.listed = None
    fake.answers = [
        json.dumps({"label": label})
        for label in ("receipts_bills", "newsletter", "spam", "cold_outreach", "important")
    ]
    assert hugo(path, "model", "check")[0] == 0
    health = model_health(brain.conn)
    assert health is not None
    assert health.ok  # a passing check clears "model unavailable"
    brain.close()


def mail_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: list[str]
) -> tuple[Path, list[FakeImap]]:
    fake = FakeOllama(answers=[json.dumps({"label": a}) for a in answers])
    config = model_check_config(tmp_path, fake)
    env = tmp_path / ".env"
    env.write_text("YAHOO_ADDRESS=owner@yahoo.example\nYAHOO_APP_PASSWORD=abcd efgh\n")
    env.chmod(0o600)
    skills = tmp_path / "skills"
    skills.mkdir(exist_ok=True)
    (skills / "yahoo-triage.md").write_text(
        (Path(__file__).resolve().parents[1] / "skills" / "yahoo-triage.md").read_text()
    )
    opened: list[FakeImap] = []

    def fake_connect(account: object, *, host: str, live: bool, timeout: float) -> MailClient:
        imap = FakeImap(live=live)
        imap.add("INBOX", raw_email(), sender="billing@power.example")
        imap.add(
            "Bulk", raw_email(sender="x@lotto.example", subject="You won"), sender="x@lotto.example"
        )
        opened.append(imap)
        return MailClient(imap, live=live)

    monkeypatch.setattr("hugo.wiring.connect", fake_connect)
    return config, opened


def test_triage_runs_dry_and_reports_each_email(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, opened = mail_setup(tmp_path, monkeypatch, ["receipts_bills", "spam"])
    code, out = hugo(config, "triage")
    assert code == 0
    assert "would go to Hugo/Receipts" in out
    assert "spam  spam" in out
    assert "Triage dry run: 2 labelled, 1 would move, 0 need the owner" in out
    assert opened[0].changes() == []
    assert "Triage dry run" in (tmp_path / "data" / "MEMORY.md").read_text()


def test_triage_prints_progress_in_order_while_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _ = mail_setup(tmp_path, monkeypatch, ["receipts_bills", "spam"])
    code, out = hugo(config, "triage")
    assert code == 0
    lines = out.splitlines()
    expected = [
        "reading inbox INBOX: 1 email",
        "reading spam folder Bulk: 1 email",
        "sender history: 2 senders, 0 from the cache, 2 to look up",
        "inbox receipts_bills  model",
        "spam  spam            model",
        "Triage dry run: 2 labelled, 1 would move, 0 need the owner",
    ]
    positions = [next(i for i, line in enumerate(lines) if line.startswith(e)) for e in expected]
    assert positions == sorted(positions)
    assert "Amount due" not in out  # never a snippet


def test_triage_live_is_refused_until_moves_are_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, opened = mail_setup(tmp_path, monkeypatch, [])
    assert hugo(config, "triage", "--live")[0] == 1
    assert "allow_moves = true" in capsys.readouterr().err
    assert opened == []


def test_mail_folders_shows_what_triage_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _ = mail_setup(tmp_path, monkeypatch, [])
    code, out = hugo(config, "mail", "folders")
    assert code == 0
    assert "spam    Bulk (found by special-use flag)" in out
    assert "sent    Sent" in out
    assert "archive Archive (found by special-use flag)" in out
    assert "MOVE    offered" in out


def test_mail_export_writes_the_labelling_file_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, _ = mail_setup(tmp_path, monkeypatch, [])
    code, out = hugo(config, "mail", "export")
    assert code == 0
    assert "exported 1 inbox and 1 spam emails" in out
    assert "Labels: important, personal" in out
    assert (tmp_path / "data" / "eval" / "emails.csv").is_file()
    assert hugo(config, "mail", "export")[0] == 1
    assert "may hold your labels" in capsys.readouterr().err


def test_a_missing_env_file_is_a_clear_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, _ = mail_setup(tmp_path, monkeypatch, [])
    (tmp_path / ".env").unlink()
    assert hugo(config, "mail", "folders")[0] == 1
    assert "cannot read" in capsys.readouterr().err


def test_model_check_warns_when_a_model_thinks_with_thinking_off(tmp_path: Path) -> None:
    fake = FakeOllama(
        answers=[
            {
                "message": {
                    "content": json.dumps({"label": label}),
                    "thinking": "Let me consider.",
                },
                "prompt_eval_count": 10,
                "prompt_eval_duration": 1_000_000,
                "eval_count": 5,
                "eval_duration": 1_000_000,
            }
            for label in ["receipts_bills", "newsletter", "spam", "cold_outreach", "important"]
        ]
    )
    code, out = hugo(model_check_config(tmp_path, fake), "model", "check")
    assert code == 0
    assert "5 output tokens, reasoning 16 chars" in out
    assert "thinking  off (sent think = false)" in out
    assert "warning: thinking was off, but the model reasoned anyway on 5 of 5 probes" in out


def test_model_check_does_not_warn_when_thinking_was_asked_for(tmp_path: Path) -> None:
    labels = ["receipts_bills", "newsletter", "spam", "cold_outreach", "important"]
    answers: list[str | dict[str, object]] = [json.dumps({"label": label}) for label in labels]
    code, out = hugo(
        model_check_config(tmp_path, FakeOllama(answers=answers)), "model", "check", "--think"
    )
    assert code == 0
    assert "warning" not in out


def test_model_check_on_llama_server_reports_reasoning_tokens_and_the_switch(
    tmp_path: Path,
) -> None:
    model = tmp_path / "Inkling-2-Mini-UD-Q3_K_XL.gguf"
    with model.open("wb") as stream:
        stream.truncate(200_000_000)
    labels = ["receipts_bills", "newsletter", "spam", "cold_outreach", "important"]
    fake = FakeLlamaServer(
        str(model),
        answers=[json.dumps({"label": label}) for label in labels],
        thinking="weigh the sender then pick",
    )
    port = fake_port(fake)
    path = tmp_path / "hugo.toml"
    path.write_text(
        CONFIG.replace('backend = "ollama"', 'backend = "llama-server"')
        .replace('name = "fake-model"', f'name = "{model.stem}"')
        .replace("127.0.0.1:11434", f"127.0.0.1:{port}")
        .replace(
            "request_timeout_s = 1.0",
            'request_timeout_s = 1.0\nthinking_control = "reasoning_effort"',
        )
    )
    code, out = hugo(path, "model", "check")
    assert code == 0
    assert "thinking  off (sent reasoning_effort = 'none')" in out
    assert "reasoning 5 tokens" in out
    assert "reasoning 25 tokens in total, 5 per probe" in out
    assert "warning: thinking was off, but the model reasoned anyway on 5 of 5 probes" in out
    assert {b["chat_template_kwargs"]["reasoning_effort"] for b in fake.chats} == {"none"}


def eval_setup(tmp_path: Path, answers: list[str]) -> tuple[Path, FakeOllama]:
    fake = FakeOllama(answers=[json.dumps({"label": a}) for a in answers])
    config = model_check_config(tmp_path, fake)
    skills = tmp_path / "skills"
    skills.mkdir(exist_ok=True)
    (skills / "yahoo-triage.md").write_text(
        (Path(__file__).resolve().parents[1] / "skills" / "yahoo-triage.md").read_text()
    )
    write_eval_set(tmp_path / "data" / "eval", ROWS)
    return config, fake


def run_ids(tmp_path: Path) -> list[str]:
    runs = sorted(
        (tmp_path / "data" / "eval" / "runs").glob("*.json"), key=lambda p: p.stat().st_mtime_ns
    )
    return [p.stem for p in runs]


def test_eval_run_baseline_and_gate_from_the_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    worse = ["receipts_bills", "personal", "promo", "personal", "promo"]
    config, fake = eval_setup(tmp_path, RIGHT + RIGHT + worse)
    code, out = hugo(config, "eval", "run", "--name", "base", "--think", "off")
    assert code == 0
    assert "  1/6 ok " in out
    assert "accuracy          6/6 = 100.0%" in out
    assert "missed_important  0 of 1" in out
    assert "confusion matrix" in out
    assert "important or personal emails Hugo got wrong: 0" in out
    assert fake.chats[0]["think"] is False
    assert hugo(config, "eval", "baseline", "set", "base")[0] == 0
    assert hugo(config, "eval", "run", "--name", "same")[0] == 0
    code, out = hugo(config, "eval", "gate", "same")
    assert (code, out.splitlines()[-1]) == (0, "gate passed")
    assert hugo(config, "eval", "run", "--name", "worse")[0] == 0
    code, out = hugo(config, "eval", "gate", "worse")
    assert code == 1
    assert "FAIL  missed_important did not rise: 1 of 1 important emails missed" in out
    # The important email goes to Hugo/Promo: missed, and hidden from the owner.
    assert out.splitlines()[-1] == (
        "gate failed: accuracy did not drop; missed_important did not rise; "
        "hidden_from_owner did not rise"
    )
    code, out = hugo(config, "eval", "compare", "base", "worse")
    assert code == 0
    assert "emails whose answer changed: 1" in out
    assert "Contract due Friday" in out
    capsys.readouterr()


def test_the_gate_refuses_without_a_baseline_or_on_other_emails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config, _ = eval_setup(tmp_path, RIGHT[:-1] + RIGHT)
    write_eval_set(tmp_path / "data" / "eval", ROWS[:-1])
    assert hugo(config, "eval", "run")[0] == 0
    (first,) = run_ids(tmp_path)
    assert hugo(config, "eval", "gate", first)[0] == 1
    assert "no baseline yet" in capsys.readouterr().err
    assert hugo(config, "eval", "baseline", "set", first)[0] == 0
    # An email labelled since the baseline ran cannot be scored for it, so the gate refuses.
    write_eval_set(tmp_path / "data" / "eval", ROWS)
    assert hugo(config, "eval", "run")[0] == 0
    second = run_ids(tmp_path)[-1]
    assert hugo(config, "eval", "gate", second)[0] == 1
    assert "did not score the same labelled emails" in capsys.readouterr().err


def test_eval_run_overrides_the_model_for_one_run_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config, _ = eval_setup(tmp_path, [])
    before = config.read_text()
    assert hugo(config, "eval", "run", "--base-url", "http://192.168.1.5:11434")[0] == 1
    assert "loopback" in capsys.readouterr().err
    assert hugo(config, "eval", "run", "--model", "other-model:1b")[0] == 1
    assert "other-model:1b" in capsys.readouterr().err
    assert config.read_text() == before


def test_the_test_set_has_its_own_runs_and_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config, _ = eval_setup(tmp_path, RIGHT * 3)
    test_dir = tmp_path / "data" / "eval" / "test"
    write_eval_set(test_dir, ROWS)
    code, out = hugo(config, "eval", "run", "--set", "test", "--name", "held")
    assert code == 0
    assert "of the test set" in out
    assert "eval set  test" in out
    (saved,) = (test_dir / "runs").glob("*.json")
    assert json.loads(saved.read_text())["set"] == "test"
    assert run_ids(tmp_path) == []
    assert hugo(config, "eval", "gate", "held", "--set", "test")[0] == 1
    assert "`hugo eval baseline set RUN --set test`" in capsys.readouterr().err
    code, out = hugo(config, "eval", "baseline", "set", "held", "--set", "test")
    assert (code, out.split(" is now")[0]) == (0, "test baseline")
    assert (test_dir / "baseline.json").is_file()
    assert not (tmp_path / "data" / "eval" / "baseline.json").exists()
    assert hugo(config, "eval", "run", "--set", "test", "--name", "again")[0] == 0
    code, out = hugo(config, "eval", "gate", "again", "--set", "test")
    assert code == 0
    assert "of the test set" in out.splitlines()[0]
    # The dev set still has no baseline of its own.
    assert hugo(config, "eval", "run", "--name", "dev")[0] == 0
    assert hugo(config, "eval", "gate", "dev")[0] == 1
    assert "no baseline yet: approve a run with `hugo eval baseline set RUN`" in (
        capsys.readouterr().err
    )


def test_runs_of_different_sets_are_never_mixed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config, _ = eval_setup(tmp_path, RIGHT * 2)
    test_dir = tmp_path / "data" / "eval" / "test"
    write_eval_set(test_dir, ROWS)
    assert hugo(config, "eval", "run", "--name", "dev")[0] == 0
    assert hugo(config, "eval", "run", "--set", "test", "--name", "held")[0] == 0
    # A dev run is not found among the test runs, nor a test run among the dev runs.
    assert hugo(config, "eval", "compare", "dev", "held", "--set", "test")[0] == 1
    assert "no eval run 'dev'" in capsys.readouterr().err
    assert hugo(config, "eval", "baseline", "set", "held")[0] == 1
    assert "no eval run 'held'" in capsys.readouterr().err
    # A dev run copied into the test set's folder is refused by what it records.
    (dev_run,) = run_ids(tmp_path)
    copied = test_dir / "runs" / f"{dev_run}.json"
    copied.write_text((tmp_path / "data" / "eval" / "runs" / f"{dev_run}.json").read_text())
    assert hugo(config, "eval", "compare", dev_run, "held", "--set", "test")[0] == 1
    assert f"run {dev_run} scored the dev set, not the test set" in capsys.readouterr().err
    assert hugo(config, "eval", "baseline", "set", dev_run, "--set", "test")[0] == 1
    assert "scored the dev set" in capsys.readouterr().err


def test_a_run_saved_before_sets_existed_counts_as_dev(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config, _ = eval_setup(tmp_path, RIGHT * 2)
    assert hugo(config, "eval", "run", "--name", "old")[0] == 0
    (old,) = run_ids(tmp_path)
    path = tmp_path / "data" / "eval" / "runs" / f"{old}.json"
    record = json.loads(path.read_text())
    assert record.pop("set") == "dev"
    path.write_text(json.dumps(record))
    assert hugo(config, "eval", "baseline", "set", "old")[0] == 0
    assert hugo(config, "eval", "run", "--name", "new")[0] == 0
    code, out = hugo(config, "eval", "gate", "new")
    assert (code, out.splitlines()[-1]) == (0, "gate passed")
    code, out = hugo(config, "eval", "compare", "old", "new")
    assert code == 0
    assert "eval set             dev" in out
    capsys.readouterr()


def test_mail_export_set_test_needs_enough_new_mail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, _ = mail_setup(tmp_path, monkeypatch, [])
    assert hugo(config, "mail", "export")[0] == 0
    # The fake mailbox holds only the dev set's two emails, so nothing new has arrived.
    assert hugo(config, "mail", "export", "--set", "test")[0] == 1
    err = capsys.readouterr().err
    assert "only 0 new emails since the dev and test sets (0 inbox, 0 spam)" in err
    assert not (tmp_path / "data" / "eval" / "test").exists()
    assert hugo(config, "mail", "export", "--set", "test", "--add")[0] == 1
    assert "for the dev set only" in capsys.readouterr().err
