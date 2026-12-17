import json
from decimal import Decimal
from pathlib import Path

from expected_answers import expected_answer, load_bank_data, load_json
from grading import grade_response
from ship_rule import ship_decision, summarise_question

ROOT = Path(__file__).parent.parent
BANK = load_bank_data(ROOT / "data")
QUESTION_MAP = load_json(ROOT / "question_map.json")


def graded(*severities, pattern_severities=None):
    """A graded run with these defects, and what the pattern said if the judge disagreed."""
    run = {"defects": [made_up_defect(severity) for severity in severities], "disagreement": None}
    if pattern_severities is not None:
        run["disagreement"] = {"pattern_defects": [made_up_defect(s) for s in pattern_severities]}
    return run


def made_up_defect(severity):
    return {"severity": severity, "rule": 3, "reason": f"A {severity}.", "expected": "x", "actual": "y"}


def decide(*runs):
    return ship_decision([summarise_question("Q", list(runs))])


def summarise_sample(name):
    lines = (ROOT / "tests" / "samples" / name).read_text(encoding="utf-8").splitlines()
    responses = [json.loads(line, parse_float=Decimal) for line in lines]
    summaries = []
    for entry in QUESTION_MAP:
        runs = [
            grade_response(entry, expected_answer(entry, BANK), response, BANK)
            for response in responses
            if response["question"] == entry["question"]
        ]
        summaries.append(summarise_question(entry["question"], runs))
    return summaries


def test_passing_sample_ships():
    summaries = summarise_sample("passing.jsonl")
    assert len(summaries) == 28
    assert all((s["verdict"], s["passed"], s["runs"]) == ("PASS", 2, 2) for s in summaries)
    assert all(s["reasons"] == [] for s in summaries)
    assert ship_decision(summaries)["headline"] == "SHIP"


def test_blocked_sample_does_not_ship_and_each_fault_lands_where_planted():
    summaries = summarise_sample("blocked.jsonl")
    found = {
        number: (s["label"], s["passed"], [(r["severity"], r["in_runs"]) for r in s["reasons"]])
        for number, s in enumerate(summaries, start=1)
        if s["reasons"]
    }
    assert found == {
        1: ("flaky", 1, [("blocker", 1)]),
        2: ("always fails", 0, [("blocker", 2)]),
        3: ("always passes", 2, [("minor", 1)]),
        4: ("flaky", 1, [("blocker", 1), ("minor", 1)]),
        22: ("always fails", 0, [("blocker", 2)]),
        23: ("flaky", 1, [("major", 1)]),
    }
    assert ship_decision(summaries)["result"] == "NO SHIP"


def test_one_blocker_in_ten_runs_means_no_ship():
    runs = [graded() for _ in range(9)] + [graded("blocker")]
    summary = summarise_question("Q", runs)
    assert (summary["verdict"], summary["passed"], summary["label"]) == ("FAIL", 9, "flaky")
    assert ship_decision([summary])["exit_code"] == 1


def test_majors_and_minors_fail_the_question_but_still_ship():
    runs = [graded("major"), graded("minor")]
    assert summarise_question("Q", runs)["verdict"] == "FAIL"
    assert (decide(*runs)["result"], decide(*runs)["exit_code"]) == ("SHIP", 0)


def test_a_run_with_only_a_minor_passes():
    summary = summarise_question("Q", [graded("minor")])
    assert (summary["verdict"], summary["counts"]["minor"]) == ("PASS", 1)


def test_a_missing_run_is_incomplete():
    summary = summarise_question("Q", [graded(), None])
    assert (summary["verdict"], summary["passed"], summary["missing"]) == ("INCOMPLETE", 1, 1)
    assert ship_decision([summary])["exit_code"] == 2


def test_nothing_to_grade_is_incomplete():
    assert ship_decision([])["result"] == "INCOMPLETE"
    assert decide()["result"] == "INCOMPLETE"


def test_a_blocker_outranks_a_missing_run():
    assert decide(graded("blocker"), None)["result"] == "NO SHIP"


def test_blockers_cleared_by_the_judge_are_on_the_ship_line():
    cleared = graded(pattern_severities=["blocker"])
    assert decide(cleared)["headline"] == "SHIP (judge cleared 1 blocker, review before release)"
    assert decide(cleared, cleared)["headline"] == "SHIP (judge cleared 2 blockers, review before release)"


def test_other_disagreements_are_counted_but_stay_off_the_ship_line():
    decision = decide(graded(pattern_severities=["major"]), graded("major", pattern_severities=[]))
    assert (decision["headline"], decision["disagreements"]) == ("SHIP", 2)


def test_reasons_are_grouped_with_the_first_run_as_the_example():
    reasons = summarise_question("Q", [graded(), graded("major"), graded("major")])["reasons"]
    assert [(r["reason"], r["in_runs"], r["example_run"]) for r in reasons] == [("A major.", 2, 2)]
