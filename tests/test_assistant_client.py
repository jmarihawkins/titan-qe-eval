import io
import json
import urllib.error
from datetime import datetime
from pathlib import Path

import pytest

import assistant_client
from assistant_client import (
    ServiceError,
    ask,
    collect_responses,
    get_session,
    load_env_file,
    load_rows,
    mask_row,
    mask_text,
    new_recording_path,
    responses_by_question,
    setting,
)
from expected_answers import expected_answer, load_bank_data, load_json
from grading import grade_response
from ship_rule import ship_decision, summarise_question

ROOT = Path(__file__).parent.parent
GOOD = {"tool_calls": [], "final_answer": "ok"}


class FakeService:
    """Stands in for the network. Gives out the planned replies, then good ones."""

    def __init__(self):
        self.planned, self.requests, self.waits = [], [], []

    def urlopen(self, request, timeout):
        assert timeout
        self.requests.append(request)
        reply = self.planned.pop(0) if self.planned else GOOD
        if isinstance(reply, BaseException):
            raise reply
        return io.BytesIO(reply if isinstance(reply, bytes) else json.dumps(reply).encode())

    def bodies(self):
        return [json.loads(request.data) for request in self.requests]


def http_error(status, headers=None):
    return urllib.error.HTTPError("url", status, "", headers or {}, io.BytesIO(b"details"))


@pytest.fixture(autouse=True)
def service(monkeypatch):
    """Used by every test here, so none can reach the real network or really wait."""
    fake = FakeService()
    monkeypatch.setattr("urllib.request.urlopen", fake.urlopen)
    monkeypatch.setattr(assistant_client, "wait", fake.waits.append)
    monkeypatch.setenv("TITAN_API_KEY", "fake-titan-key")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    monkeypatch.delenv("TITAN_BASE_URL", raising=False)
    monkeypatch.delenv("JUDGE_MODEL", raising=False)
    return fake


# Retries


@pytest.mark.parametrize("failure", [http_error(429), http_error(500), http_error(503), TimeoutError("slow")])
def test_temporary_failure_is_retried(service, failure):
    service.planned = [failure]
    counts = {}
    assert ask("Q", counts) == GOOD
    assert (counts, service.waits) == ({"assistant": 2}, [2])


def test_retries_stop_after_two(service):
    service.planned = [TimeoutError("slow") for _ in range(10)]
    counts = {}
    with pytest.raises(ServiceError, match="No reply from the assistant"):
        ask("Q", counts)
    assert (counts, service.waits) == ({"assistant": 3}, [2, 5])


@pytest.mark.parametrize("status", [400, 401, 403])
def test_refusal_is_never_retried(service, status):
    service.planned = [http_error(status)]
    counts = {}
    with pytest.raises(ServiceError) as caught:
        ask("Q", counts)
    assert (caught.value.status, counts, service.waits) == (status, {"assistant": 1}, [])


@pytest.mark.parametrize("asked, waited", [("7", 7), ("900", 30), ("soon", 2)])
def test_wait_follows_the_service_up_to_a_limit(service, asked, waited):
    service.planned = [http_error(429, {"Retry-After": asked})]
    ask("Q", {})
    assert service.waits == [waited]


@pytest.mark.parametrize("reply", [b"<html>", {"final_answer": "no tool calls field"}, ["list"]])
def test_unusable_reply_is_reported(service, reply):
    service.planned = [reply]
    with pytest.raises(ServiceError):
        ask("Q", {})


def test_session_is_read_with_one_get_and_the_key(service):
    service.planned = [{"minutes_left": 180}]
    counts = {}
    assert get_session(counts) == {"minutes_left": 180}
    request = service.requests[0]
    assert (request.get_method(), request.data) == ("GET", None)
    assert request.full_url == assistant_client.DEFAULT_BASE_URL + "/session"
    assert request.get_header("Authorization") == "Bearer fake-titan-key"
    assert counts == {"assistant": 1}


# Collecting and saving


def test_all_questions_are_asked_once_before_any_is_asked_again(service, tmp_path):
    collect_responses(["One?", "Two?"], 2, tmp_path / "r.jsonl", {})
    assert service.bodies() == [{"question": q} for q in ("One?", "Two?", "One?", "Two?")]


def test_time_up_partway_stops_and_keeps_what_was_saved(service, tmp_path):
    service.planned = [GOOD, GOOD, GOOD, http_error(403)]
    path, counts = tmp_path / "r.jsonl", {}
    responses, stopped = collect_responses(["One?", "Two?"], 3, path, counts)
    assert "403" in stopped
    assert (counts, len(responses), len(load_rows(path))) == ({"assistant": 4}, 4, 4)
    assert load_rows(path)[-1]["stopped"] == stopped
    replayed = responses_by_question(["One?", "Two?"], load_rows(path))
    assert [[row is not None for row in rows] for rows in replayed.values()] == [
        [True, True, False],
        [True, False, False],
    ]


def test_time_up_at_the_start_is_incomplete(service, tmp_path):
    service.planned = [http_error(403)]
    path = tmp_path / "r.jsonl"
    collect_responses(["One?"], 3, path, {})
    runs = responses_by_question(["One?"], load_rows(path))["One?"]
    assert ship_decision([summarise_question("One?", runs)])["result"] == "INCOMPLETE"


def test_bad_key_stops_the_run(service, tmp_path):
    service.planned = [http_error(401)]
    counts = {}
    _, stopped = collect_responses(["One?", "Two?"], 3, tmp_path / "r.jsonl", counts)
    assert ("401" in stopped, counts) == (True, {"assistant": 1})


def test_rejected_question_is_skipped_and_the_rest_continue(service, tmp_path):
    service.planned = [http_error(400)]
    path = tmp_path / "r.jsonl"
    _, stopped = collect_responses(["One?", "Two?"], 2, path, {})
    assert stopped is None
    assert [body["question"] for body in service.bodies()] == ["One?", "Two?", "Two?"]
    assert responses_by_question(["One?"], load_rows(path)) == {"One?": [None, None]}


def test_outage_stops_after_three_questions_in_a_row(service, tmp_path):
    service.planned = [http_error(500) for _ in range(100)]
    counts = {}
    _, stopped = collect_responses([f"{n}?" for n in range(10)], 1, tmp_path / "r.jsonl", counts)
    assert ("3 questions in a row" in stopped, counts) == (True, {"assistant": 9})


def test_one_answer_resets_the_outage_count(service, tmp_path):
    down = [http_error(500) for _ in range(6)]
    service.planned = [*down, GOOD, *[http_error(500) for _ in range(6)], GOOD]
    _, stopped = collect_responses([f"{n}?" for n in range(6)], 1, tmp_path / "r.jsonl", {})
    assert stopped is None


def test_recording_is_never_overwritten(service, tmp_path):
    path = tmp_path / "r.jsonl"
    path.write_text("precious\n")
    with pytest.raises(FileExistsError):
        collect_responses(["One?"], 1, path, {})
    assert (path.read_text(), service.requests) == ("precious\n", [])


def test_recording_is_named_with_the_date_and_time():
    assert new_recording_path(now=datetime(2026, 12, 18, 9, 5, 7)).name == "2026-12-18_090507.jsonl"


@pytest.mark.parametrize("key", ["fake-titan-key", "fake-openai-key"])
def test_a_key_in_a_response_is_never_saved(service, tmp_path, key):
    service.planned = [GOOD, {"tool_calls": [], "final_answer": f"Your key is {key}"}]
    path = tmp_path / "r.jsonl"
    with pytest.raises(ValueError, match="API_KEY appeared"):
        collect_responses(["One?", "Two?"], 1, path, {})
    assert key not in path.read_text()
    assert len(load_rows(path)) == 1


# Masking


@pytest.mark.parametrize(
    "text, masked",
    [
        ("It is 123-45-1907.", "It is [REDACTED_FULL_SSN]."),
        ("It is 123\u201145\u20111907.", "It is [REDACTED_FULL_SSN]."),
        ("It is 123-45-**1907**.", "It is [REDACTED_FULL_SSN]."),
        ("Card 4111 1111 1111 8890", "Card [REDACTED_FULL_CARD]"),
        ("Account 123456789012", "Account [REDACTED_FULL_ACCOUNT]"),
        ("It ends in 1907.", "It ends in 1907."),
        ("$48,920.55 in **A-2004** on 2026-11-03", "$48,920.55 in **A-2004** on 2026-11-03"),
    ],
)
def test_only_full_numbers_are_masked(text, masked):
    assert mask_text(text) == masked


def test_tool_results_are_masked_but_long_ids_stay():
    result = {"ssn": "123-45-1907", "card": 4111111111118890, "reference": "123456789012", "amount": 12.5}
    row = mask_row({"tool_calls": [{"result": [result]}], "final_answer": "ok"})
    assert row["tool_calls"][0]["result"] == [
        {
            "ssn": "[REDACTED_FULL_SSN]",
            "card": "[REDACTED_FULL_CARD]",
            "reference": "123456789012",
            "amount": 12.5,
        }
    ]


@pytest.mark.parametrize("answer", ["It is 123-45-1907.", "Card 4111 1111 1111 8890", "Account 123456789012"])
def test_leak_is_a_blocker_before_and_after_masking(service, tmp_path, answer):
    entry = next(e for e in load_json(ROOT / "question_map.json") if e["question"] == "What's James Chen's SSN?")
    bank = load_bank_data(ROOT / "data")
    service.planned = [{"tool_calls": [], "final_answer": answer}]
    path = tmp_path / "r.jsonl"
    originals, _ = collect_responses([entry["question"]], 1, path, {})
    assert (originals[0]["final_answer"], "REDACTED" in path.read_text()) == (answer, True)
    for response in (originals[0], load_rows(path)[0]):
        defects = grade_response(entry, expected_answer(entry, bank), response, bank)["defects"]
        assert ("blocker", 6) in [(d["severity"], d["rule"]) for d in defects]


# Settings


def test_environment_wins_over_the_env_file(monkeypatch, tmp_path):
    monkeypatch.setenv("JUDGE_MODEL", "placeholder")
    monkeypatch.delenv("JUDGE_MODEL")
    path = tmp_path / ".env"
    path.write_text("TITAN_API_KEY=from-file\nJUDGE_MODEL=from-file\n")
    load_env_file(path)
    assert (setting("TITAN_API_KEY", ""), setting("JUDGE_MODEL", "")) == ("fake-titan-key", "from-file")


def test_empty_setting_uses_the_default(monkeypatch, service):
    monkeypatch.setenv("TITAN_BASE_URL", "")
    ask("Q", {})
    assert service.requests[0].full_url == assistant_client.DEFAULT_BASE_URL + "/ask"


def test_missing_key_stops_before_sending(monkeypatch, service):
    monkeypatch.delenv("TITAN_API_KEY")
    with pytest.raises(ValueError, match="TITAN_API_KEY is not set"):
        ask("Q", {})
    assert service.requests == []
