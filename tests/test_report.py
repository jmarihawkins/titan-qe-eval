from pathlib import Path

from report import write_report


def defect(severity, reason):
    return {"severity": severity, "rule": 3, "reason": reason, "expected": "x", "actual": "y"}


def test_report_shows_tool_failures_missing_answers_and_several_lines(tmp_path):
    grade = {
        "defects": [],
        "notes": ["Tool failed: get_accounts"],
        "wording_check": None,
        "disagreement": None,
        "judge_reason": None,
    }
    reason = defect("major", "Gave no usable answer.") | {"example_run": 1, "in_runs": 1}
    summary = {
        "question": "Q?",
        "verdict": "FAIL",
        "passed": 0,
        "runs": 2,
        "missing": 1,
        "label": "always fails",
        "counts": {"blocker": 0, "major": 1, "minor": 0},
        "reasons": [reason],
        "disagreements": 0,
        "judge_cleared_blockers": 0,
    }
    question = {
        "summary": summary,
        "grades": [grade, None],
        "responses": [{"run": 1, "final_answer": "Line one\nLine two"}, None],
    }
    run = {
        "source": "test",
        "base_url": "https://example.test",
        "stopped": "HTTP 403: time is up",
        "counts": {"assistant": 2, "judge": 0},
        "judge_status": "off",
    }
    decision = {"headline": "INCOMPLETE", "disagreements": 0, "judge_cleared_blockers": 0}
    text = write_report(run, [question], decision, Path(tmp_path) / "new" / "r.md").read_text(encoding="utf-8")
    assert "- Q1, run 1: Tool failed: get_accounts" in text
    assert "Responses missing on: Q1" in text
    assert "> Line one\n> Line two" in text
    assert "Failed without a blocker: Q1" in text
