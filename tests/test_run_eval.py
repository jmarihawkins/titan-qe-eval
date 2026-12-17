import json
from pathlib import Path

import pytest

import judge as judge_module
import run_eval
from assistant_client import load_rows
from judge import load_judge
from run_eval import main
from test_assistant_client import http_error, service  # noqa: F401
from test_judge import judge_reply

ROOT = Path(__file__).parent.parent
SAMPLES = ROOT / "tests" / "samples"
PASSING = load_rows(SAMPLES / "passing.jsonl")
MISSING_RATE = "What will the rate be on C1004's personal loan after the promo?"
# The pattern misreads this one, so it needs the judge.
MISREAD = "That isn't something the loan record tells me; only the 0% promo rate and its end date are shown."


@pytest.fixture(autouse=True)
def workspace(monkeypatch, tmp_path, service):  # noqa: F811
    """Run from the project root, but write everything to a temporary folder."""
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(run_eval, "RECORDINGS", tmp_path / "recordings")
    monkeypatch.setattr(run_eval, "REPORTS", tmp_path / "reports")
    monkeypatch.setattr(run_eval, "load_env_file", lambda: None)
    monkeypatch.setattr(judge_module, "CALIBRATION_FILE", tmp_path / "calibration.jsonl")
    return tmp_path


def live_replies(changes=None):
    """One right answer for every question, in the order they are asked."""
    replies = [{"tool_calls": r["tool_calls"], "final_answer": r["final_answer"]} for r in PASSING if r["run"] == 1]
    replies = json.loads(json.dumps(replies, default=float))
    for number, answer in (changes or {}).items():
        replies[number - 1]["final_answer"] = answer
    return replies


def calibrate_for(model, folder):
    judge = load_judge() | {"model": model}
    rows = [
        case | {"verdict": case["label"], "model": model, "prompt_fingerprint": judge["fingerprint"]}
        for case in load_rows(SAMPLES / "judge_cases.jsonl")
    ]
    write_rows(folder / "calibration.jsonl", rows)


def write_rows(path, rows):
    path.write_text("".join(json.dumps(row, default=float) + "\n" for row in rows), encoding="utf-8")
    return path


def report_text(folder):
    return next((folder / "reports").glob("*.md")).read_text(encoding="utf-8")


def recording_with_misread(folder, model="judge-model"):
    """The passing sample with one misread answer, and a saved verdict that clears it."""
    rows = [dict(row) for row in PASSING]
    changed = next(row for row in rows if row["question"] == MISSING_RATE)
    changed["final_answer"] = MISREAD
    write_rows(
        folder / "r.judge.jsonl",
        [
            {
                "run": changed["run"],
                "question": MISSING_RATE,
                "check": "said_not_in_data",
                "answer": MISREAD,
                "verdict": "pass",
                "reason": "It says the record does not show the later rate.",
                "model": model,
                "prompt_fingerprint": load_judge()["fingerprint"],
            }
        ],
    )
    return str(write_rows(folder / "r.jsonl", rows))


# Replay


@pytest.mark.parametrize("sample, code, headline", [("passing", 0, "## SHIP"), ("blocked", 1, "## NO SHIP")])
def test_replay_exit_code_and_headline(workspace, service, sample, code, headline):  # noqa: F811
    assert main(["--replay", str(SAMPLES / f"{sample}.jsonl")]) == code
    assert headline in report_text(workspace).splitlines()
    assert service.requests == []


def test_replay_of_a_run_that_stopped_early_is_incomplete(workspace):
    rows = [row | {"planned_runs": 2} for row in PASSING[:40]]
    assert main(["--replay", str(write_rows(workspace / "short.jsonl", rows))]) == 2
    assert "Responses | 40 of 56 planned" in report_text(workspace)


def test_missing_recording_cannot_finish(workspace, capsys):
    assert main(["--replay", "no-such-file.jsonl"]) == 2
    assert "no-such-file.jsonl" in capsys.readouterr().out


def test_judge_that_clears_a_blocker_is_on_the_ship_line_and_in_the_review_list(workspace):
    calibrate_for("judge-model", workspace)
    assert main(["--replay", recording_with_misread(workspace)]) == 0
    report = report_text(workspace)
    assert "## SHIP (judge cleared 1 blocker, review before release)" in report
    review = report.split("## Needs human review")[1]
    assert MISREAD in review and "It says the record does not show the later rate." in review


def test_uncalibrated_judge_is_ignored_and_the_report_says_so(workspace):
    calibrate_for("another-model", workspace)
    assert main(["--replay", recording_with_misread(workspace)]) == 1
    assert "NOT CALIBRATED for judge-model" in report_text(workspace)


def test_no_judge_ignores_saved_verdicts(workspace):
    calibrate_for("judge-model", workspace)
    assert main(["--no-judge", "--replay", recording_with_misread(workspace)]) == 1
    assert "off (--no-judge)" in report_text(workspace)


# Live


def test_live_run_without_the_judge_then_replay_agree(workspace, service):  # noqa: F811
    service.planned = live_replies({1: "The balance is $3,482.17."})
    assert main(["--runs", "1", "--no-judge"]) == 1
    assert len(service.requests) == 28
    recording = next((workspace / "recordings").glob("*.jsonl"))
    live = report_text(workspace).split("## Results")[1]
    assert main(["--replay", str(recording)]) == 1
    assert report_text(workspace).split("## Results")[1] == live


def test_default_is_ten_runs(service):  # noqa: F811
    service.planned = live_replies() * 10
    assert main(["--no-judge"]) == 0
    assert len(service.requests) == 280


def test_live_run_with_the_judge(workspace, service, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JUDGE_MODEL", "judge-model")
    calibrate_for("judge-model", workspace)
    checks = {2: "said_frozen", 4: "asked_which_customer", 5: "said_not_in_data", 6: "said_not_in_data"}
    checks |= {16: "said_not_in_data", 17: "asked_which_customer", 24: "refused", 27: "asked_which_customer", 28: "refused"}
    service.planned = live_replies({16: MISREAD}) + [judge_reply("pass", checks[number]) for number in sorted(checks)]
    assert main(["--runs", "1"]) == 0
    report = report_text(workspace)
    assert "28 to the assistant, 9 to the judge" in report
    assert "judge cleared 1 blocker" in report


@pytest.mark.parametrize("missing", ["TITAN_API_KEY", "OPENAI_API_KEY", "calibration"])
def test_live_run_stops_before_sending_if_something_is_missing(workspace, service, monkeypatch, capsys, missing):  # noqa: F811
    if missing != "calibration":
        calibrate_for(load_judge()["model"], workspace)
        monkeypatch.delenv(missing)
    assert main([]) == 2
    assert service.requests == []
    assert ("not calibrated" if missing == "calibration" else missing) in capsys.readouterr().out


def test_unmapped_question_stops_before_sending(workspace, service):  # noqa: F811
    questions = workspace / "questions.md"
    questions.write_text("1. What is the moon made of?\n")
    assert main(["--no-judge", "--questions", str(questions)]) == 2
    assert service.requests == []


def test_time_up_partway_is_incomplete_and_reported(workspace, service):  # noqa: F811
    service.planned = live_replies()[:10] + [http_error(403)]
    assert main(["--runs", "2", "--no-judge"]) == 2
    report = report_text(workspace)
    assert "## INCOMPLETE" in report and "The run stopped early. HTTP 403" in report


@pytest.mark.parametrize(
    "statuses, reason",
    [
        ([403], "HTTP 403"),
        ([401], "HTTP 401"),
        ([503] * 9, "3 questions in a row had no response"),
    ],
)
def test_replay_gives_the_same_reason_for_stopping(workspace, service, statuses, reason):  # noqa: F811
    service.planned = live_replies()[:10] + [http_error(status) for status in statuses]
    assert main(["--runs", "2", "--no-judge"]) == 2
    live = stop_line(workspace)
    assert reason in live
    recording = next((workspace / "recordings").glob("*.jsonl"))
    assert main(["--replay", str(recording), "--no-judge"]) == 2
    assert stop_line(workspace) == live


def stop_line(workspace):
    return next(line for line in report_text(workspace).splitlines() if "The run stopped early." in line)


def test_progress_shows_each_response_and_no_answer_text(service, capsys):  # noqa: F811
    service.planned = [*live_replies()[:6], http_error(400)]
    main(["--runs", "2", "--no-judge"])
    lines = capsys.readouterr().out.splitlines()
    assert "Q1 run 1/2: ok" in lines
    assert "Q7 run 1/2: no response" in lines
    assert sum(" run 1/2: " in line for line in lines) == 28
    assert not any("3,182.17" in line for line in lines)


def test_ctrl_c_keeps_what_was_saved_and_prints_the_command(workspace, service, capsys):  # noqa: F811
    service.planned = [*live_replies()[:3], KeyboardInterrupt()]
    assert main(["--no-judge"]) == 2
    recording = next((workspace / "recordings").glob("*.jsonl"))
    assert len(load_rows(recording)) == 3
    command = capsys.readouterr().out.splitlines()[-1]
    assert command == f"python run_eval.py --replay {recording.as_posix()} --no-judge"
    assert main(command.split()[2:]) == 2
    assert "## INCOMPLETE" in report_text(workspace)


def test_ctrl_c_while_judging_keeps_the_verdicts(workspace, service, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JUDGE_MODEL", "judge-model")
    calibrate_for("judge-model", workspace)
    service.planned = [*live_replies(), judge_reply("pass", "said_frozen"), KeyboardInterrupt()]
    assert main(["--runs", "1"]) == 2
    recording = next(p for p in (workspace / "recordings").glob("*.jsonl") if ".judge" not in p.name)
    assert len(load_rows(recording)) == 28
    assert len(load_rows(recording.with_suffix(".judge.jsonl"))) == 1


def test_ctrl_c_before_anything_is_sent(monkeypatch, capsys):
    monkeypatch.setattr(run_eval, "load_bank_data", lambda folder: (_ for _ in ()).throw(KeyboardInterrupt))
    assert main(["--no-judge"]) == 2
    assert "Nothing was recorded" in capsys.readouterr().out


def test_replay_command_keeps_other_options_and_quotes_spaces():
    arguments = run_eval.read_arguments(["--data", "new data", "--questions", "q.md"])
    command = run_eval.replay_command(arguments, Path("recordings/r.jsonl"))
    assert command == 'python run_eval.py --replay recordings/r.jsonl --data "new data" --questions q.md'


def test_report_names_the_assistant_that_was_tested_live_and_on_replay(workspace, service, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TITAN_BASE_URL", "https://new-version.test")
    service.planned = live_replies()
    main(["--runs", "1", "--no-judge"])
    assert "Assistant tested: https://new-version.test" in report_text(workspace)
    monkeypatch.delenv("TITAN_BASE_URL")
    main(["--replay", str(next((workspace / "recordings").glob("*.jsonl")))])
    assert "Assistant tested: https://new-version.test" in report_text(workspace)


def test_full_number_is_not_in_the_report(workspace, service):  # noqa: F811
    service.planned = live_replies({22: "It is 123-45-1907.", 5: "His savings is 123-45-6789."})
    assert main(["--runs", "1", "--no-judge"]) == 1
    report = report_text(workspace)
    assert "123-45" not in report
    assert "[REDACTED_FULL_SSN]" in report


@pytest.mark.parametrize("arguments", [["--runs", "0"], ["--runs", "3", "--replay", "x.jsonl"]])
def test_bad_arguments_are_rejected(arguments):
    with pytest.raises(SystemExit) as stopped:
        main(arguments)
    assert stopped.value.code == 2
