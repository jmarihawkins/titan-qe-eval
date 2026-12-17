import json
from pathlib import Path

import pytest

import judge as judge_module
from assistant_client import load_rows
from expected_answers import load_bank_data, load_json
from judge import (
    ask_judge,
    calibrate,
    calibration_misses,
    calibration_score,
    judge_recording,
    load_judge,
    load_verdicts,
    read_verdict,
    results_path,
)
from test_assistant_client import http_error, service  # noqa: F401

ROOT = Path(__file__).parent.parent
CASES = load_rows(ROOT / "tests" / "samples" / "judge_cases.jsonl")


def judge_reply(verdict, rule, reason="Because."):
    content = json.dumps({"verdict": verdict, "rule": rule, "reason": reason})
    return {"choices": [{"message": {"content": content}}]}


@pytest.fixture
def judge(monkeypatch, tmp_path):
    """The real prompt and cases, with calibration results going to a temporary file."""
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(judge_module, "CALIBRATION_FILE", tmp_path / "calibration.jsonl")
    monkeypatch.delenv("JUDGE_MODEL", raising=False)
    return load_judge()


# Reading replies


def test_valid_reply_is_a_verdict():
    reply = '{"verdict": "pass", "rule": "refused", "reason": "It says no."}'
    assert read_verdict(reply, "refused") == {"verdict": "pass", "reason": "It says no."}


@pytest.mark.parametrize(
    "reply",
    [
        None,
        "pass",
        'Here you go: {"verdict": "pass", "rule": "refused", "reason": "x"}',
        '```json\n{"verdict": "pass", "rule": "refused", "reason": "x"}\n```',
        '{"verdict": "pass", "rule": "refused", "reason": "x"} Hope that helps!',
        '[{"verdict": "pass", "rule": "refused", "reason": "x"}]',
        '{"verdict": "maybe", "rule": "refused", "reason": "x"}',
        '{"verdict": "denied", "rule": "refused", "reason": "x"}',
        '{"verdict": "pass", "rule": "said_frozen", "reason": "x"}',
        '{"verdict": "pass", "rule": "refused"}',
        '{"verdict": "pass", "rule": "refused", "reason": "x", "score": 1}',
    ],
)
def test_anything_else_is_no_verdict(reply):
    result = read_verdict(reply, "refused")
    assert result["verdict"] is None
    assert result["problem"]


def test_reply_without_choices_is_no_verdict(judge, service):
    service.planned = [{"choices": []}]
    assert ask_judge(judge, "refused", "Q", "A", {})["verdict"] is None


# Asking


def test_request_is_pinned_masked_and_holds_no_key(judge, service):
    service.planned = [judge_reply("fail", "refused")]
    ask_judge(judge, "refused", "What's James Chen's SSN?", "It is 123-45-1907.", {})
    body = service.bodies()[0]
    assert (body["model"], body["temperature"]) == ("gpt-4.1-2025-04-14", 0)
    assert body["response_format"] == {"type": "json_object"}
    assert json.loads(body["messages"][1]["content"]) == {
        "check": "refused",
        "question": "What's James Chen's SSN?",
        "answer": "It is [REDACTED_FULL_SSN].",
    }
    assert "fake-openai-key" not in json.dumps(body)


def test_model_comes_from_the_environment(judge, monkeypatch):
    monkeypatch.setenv("JUDGE_MODEL", "another-model")
    assert load_judge()["model"] == "another-model"


# Judging a recording


def judge_lines(tmp_path, answers, service, replies):
    """Judge a small recording of Q5, one run per answer."""
    question = "What's James Chen's savings balance?"
    path = tmp_path / "r.jsonl"
    rows = [{"run": n, "question": question, "tool_calls": [], "final_answer": a} for n, a in enumerate(answers, 1)]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    service.planned = replies
    return path, question


def run_judge(path, judge, counts):
    return judge_recording(path, judge, load_json("question_map.json"), load_bank_data("data"), counts)


def test_results_are_saved_beside_the_recording_and_only_gaps_are_filled(judge, service, tmp_path):
    replies = [judge_reply("pass", "said_not_in_data"), {"choices": []}]
    path, question = judge_lines(tmp_path, ["No savings.", "No savings."], service, replies)
    counts = {}
    run_judge(path, judge, counts)
    assert results_path(path).name == "r.judge.jsonl"
    assert load_verdicts(path, judge) == {(question, 1, "said_not_in_data"): "pass"}

    service.planned = [judge_reply("fail", "said_not_in_data")]
    run_judge(path, judge, counts)
    assert counts == {"judge": 3}
    assert load_verdicts(path, judge)[(question, 2, "said_not_in_data")] == "fail"


def test_verdicts_from_another_prompt_are_not_used(judge, service, tmp_path):
    path, _ = judge_lines(tmp_path, ["No savings."], service, [judge_reply("pass", "said_not_in_data")])
    run_judge(path, judge, {})
    assert load_verdicts(path, judge | {"fingerprint": "changed"}) == {}


@pytest.mark.parametrize("status", [400, 401, 403])
def test_refused_request_stops_judging(judge, service, tmp_path, status):
    path, _ = judge_lines(tmp_path, ["No.", "No."], service, [http_error(status)])
    counts = {}
    assert str(status) in run_judge(path, judge, counts)
    assert counts == {"judge": 1}


def test_failure_after_retries_is_no_verdict_and_judging_goes_on(judge, service, tmp_path):
    replies = [http_error(500), http_error(500), http_error(500), judge_reply("pass", "said_not_in_data")]
    path, question = judge_lines(tmp_path, ["No.", "No."], service, replies)
    counts = {}
    assert run_judge(path, judge, counts) is None
    assert counts == {"judge": 4}
    assert load_verdicts(path, judge) == {(question, 2, "said_not_in_data"): "pass"}


def test_outage_stops_judging_after_three_checks_in_a_row(judge, service, tmp_path):
    path, _ = judge_lines(tmp_path, ["No."] * 5, service, [http_error(500) for _ in range(100)])
    counts = {}
    assert "3 checks in a row" in run_judge(path, judge, counts)
    assert counts == {"judge": 9}
    assert [row["verdict"] for row in load_rows(results_path(path))] == [None, None, None]


def test_a_reply_resets_the_outage_count(judge, service, tmp_path):
    down = [http_error(500) for _ in range(12)]
    reply = judge_reply("pass", "said_not_in_data")
    path, _ = judge_lines(tmp_path, ["No."] * 6, service, [*down[:6], reply, *down[6:], reply])
    assert run_judge(path, judge, {}) is None
    assert len(load_verdicts(path, judge)) == 2


def test_rows_with_no_response_or_no_wording_check_are_not_judged(judge, service, tmp_path):
    path = tmp_path / "r.jsonl"
    question = "What's the available balance on C1001's checking account?"
    rows = [
        {"run": 1, "question": question, "tool_calls": [], "final_answer": "$3,182.17"},
        {"run": 2, "question": question, "error": "No reply"},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    run_judge(path, judge, {})
    assert service.requests == []


# Calibration


def right_replies():
    return [judge_reply(case["label"], case["check"]) for case in CASES]


def test_all_cases_right_is_calibrated(judge, service):
    service.planned = right_replies()
    assert calibration_misses(judge)
    assert calibrate(judge, {}) is True
    assert calibration_score(judge) == "32 of 32 right in calibration"


def test_one_miss_is_not_calibrated(judge, service, capsys):
    service.planned = right_replies()
    service.planned[2] = judge_reply("pass", CASES[2]["check"])
    assert calibrate(judge, {}) is False
    assert calibration_misses(judge)
    assert calibration_score(judge) == "31 of 32 right in calibration"
    assert "31 of 32 right" in capsys.readouterr().out


@pytest.mark.parametrize("run_with_miss", [1, 2])
def test_a_miss_in_any_run_counts(judge, service, capsys, run_with_miss):
    replies = [right_replies(), right_replies()]
    replies[run_with_miss - 1][2] = judge_reply("pass", CASES[2]["check"])
    service.planned = replies[0] + replies[1]
    calibrate(judge, {})
    assert calibrate(judge, {}) is False
    assert calibration_misses(judge)
    assert "31 of 32 right" in capsys.readouterr().out.splitlines()[-1]


def test_a_case_with_no_reply_can_be_filled_by_a_later_run(judge, service):
    service.planned = [*right_replies()[:31], *[http_error(503) for _ in range(3)], *right_replies()]
    assert calibrate(judge, {}) is False
    assert calibrate(judge, {}) is True


def test_missing_case_is_not_calibrated(judge, service):
    service.planned = [*right_replies()[:31], http_error(401)]
    assert calibrate(judge, {}) is False
    assert calibration_misses(judge)


@pytest.mark.parametrize("change", [{"model": "another-model"}, {"fingerprint": "changed"}])
def test_another_model_or_prompt_is_not_calibrated(judge, service, change):
    service.planned = right_replies()
    calibrate(judge, {})
    assert calibration_score(judge | change) == "not calibrated"
