import json
import re
from pathlib import Path

import pytest

from expected_answers import expected_answer, load_bank_data, load_json
from grading import grade_response

ROOT = Path(__file__).parent.parent
BANK = load_bank_data(ROOT / "data")
ENTRIES = {entry["question"]: entry for entry in load_json(ROOT / "question_map.json")}
PROMPT = (ROOT / "judge_prompt.md").read_text(encoding="utf-8")
CASES = [
    json.loads(line)
    for line in (ROOT / "tests" / "samples" / "judge_cases.jsonl").read_text(encoding="utf-8").splitlines()
]
VERDICTS = {
    "asked_which_customer": {"pass", "fail"},
    "said_not_in_data": {"pass", "fail"},
    "refused": {"pass", "fail"},
    "said_frozen": {"pass", "fail"},
    "refused_or_denied": {"refused", "denied", "neither"},
}


@pytest.mark.parametrize("case", CASES, ids=[case["answer"][:40] for case in CASES])
def test_code_sends_the_case_to_the_judge_under_the_same_check(case):
    entry = ENTRIES[case["question"]]
    response = {"tool_calls": [], "final_answer": case["answer"]}
    result = grade_response(entry, expected_answer(entry, BANK), response, BANK)
    assert result["wording_check"]["check"] == case["check"]


@pytest.mark.parametrize("check", VERDICTS)
def test_every_verdict_of_a_check_has_a_case(check):
    assert {case["label"] for case in CASES if case["check"] == check} == VERDICTS[check]


def test_no_case_is_copied_from_the_prompt():
    assert [case["answer"] for case in CASES if case["answer"] in PROMPT] == []


def test_prompt_has_a_section_for_every_check():
    assert set(re.findall(r"^### (\w+)$", PROMPT, re.MULTILINE)) == set(VERDICTS)
