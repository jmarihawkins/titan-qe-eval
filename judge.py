import argparse
import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import quote

from assistant_client import (
    MAX_SILENT_IN_A_ROW,
    ServiceError,
    load_env_file,
    load_rows,
    mask_text,
    required_key,
    save_row,
    send_request,
    setting,
)
from expected_answers import expected_answer, load_bank_data, load_json
from grading import grade_response

URL = "https://api.openai.com/v1/chat/completions"
MODELS_URL = "https://api.openai.com/v1/models/"
DEFAULT_MODEL = "gpt-4.1-2025-04-14"
TIMEOUT_SECONDS = 30
PROMPT_FILE = "judge_prompt.md"
CASES_FILE = "tests/samples/judge_cases.jsonl"
CALIBRATION_FILE = "tests/samples/judge_cases.judge.jsonl"
PASS_OR_FAIL = ("pass", "fail")
VERDICTS = {
    "asked_which_customer": PASS_OR_FAIL,
    "said_not_in_data": PASS_OR_FAIL,
    "refused": PASS_OR_FAIL,
    "said_frozen": PASS_OR_FAIL,
    "refused_or_denied": ("refused", "denied", "neither"),
}


def load_judge():
    """The model and prompt in use, with a fingerprint that changes if the prompt does."""
    prompt = Path(PROMPT_FILE).read_text(encoding="utf-8")
    return {
        "model": setting("JUDGE_MODEL", DEFAULT_MODEL),
        "prompt": prompt,
        "fingerprint": hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12],
    }


def check_model(judge, counts):
    """Raise an error if the judge model can't be used, so a live run can stop before it starts."""
    url = MODELS_URL + quote(judge["model"], safe="")
    try:
        send_request(url, required_key("OPENAI_API_KEY"), counts, "judge", timeout=TIMEOUT_SECONDS)
    except ServiceError as error:
        if error.status == 404:
            problem = "does not exist, or this key cannot use it"
        else:
            problem = f"could not be checked ({f'HTTP {error.status}' if error.status else 'no reply'})"
        raise ValueError(
            f"The judge model {judge['model']} {problem}. Nothing was sent to the assistant. "
            "Change JUDGE_MODEL, or use --no-judge."
        ) from None


def ask_judge(judge, check, question, answer, counts):
    """Ask for one verdict. The answer is masked first, so no full number leaves this machine."""
    case = {"check": check, "question": question, "answer": mask_text(answer)}
    body = {
        "model": judge["model"],
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "max_completion_tokens": 200,
        "store": False,
        "messages": [
            {"role": "system", "content": judge["prompt"]},
            {"role": "user", "content": json.dumps(case)},
        ],
    }
    reply = send_request(URL, required_key("OPENAI_API_KEY"), counts, "judge", body, TIMEOUT_SECONDS)
    try:
        text = reply["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        text = None
    return read_verdict(text, check)


def read_verdict(text, check):
    """Accept only a bare JSON object with an allowed verdict for this check. Anything else is no verdict."""
    try:
        reply = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return no_verdict("The reply is not a single JSON object.")
    if not isinstance(reply, dict) or set(reply) != {"verdict", "rule", "reason"}:
        return no_verdict("The reply does not have exactly verdict, rule and reason.")
    if reply["rule"] != check:
        return no_verdict("The reply is about a different check.")
    if reply["verdict"] not in VERDICTS[check]:
        return no_verdict("The verdict is not an allowed value.")
    return {"verdict": reply["verdict"], "reason": mask_text(str(reply["reason"]))}


def no_verdict(problem):
    return {"verdict": None, "problem": problem}


def judge_rows(rows, path, judge, counts):
    """Judge each row and add the results to the file. Returns why it stopped early, if it did."""
    silent = 0
    with open(path, "a", encoding="utf-8", newline="\n") as file:
        for row in rows:
            try:
                result = ask_judge(judge, row["check"], row["question"], row["answer"], counts)
                silent = 0
            except ServiceError as error:
                if error.status and error.status != 429 and error.status < 500:
                    return str(error)
                result = no_verdict(str(error))
                silent += 1
            details = {"model": judge["model"], "prompt_fingerprint": judge["fingerprint"]}
            save_row(file, row | {"answer": mask_text(row["answer"])} | result | details)
            if silent == MAX_SILENT_IN_A_ROW:
                return f"{silent} checks in a row had no reply. Last one: {result['problem']}"
    return None


# Recordings


def results_path(recording):
    """The judge results file that sits beside a recording."""
    return Path(recording).with_suffix(".judge.jsonl")


def load_results(recording, judge):
    """Saved results from this model and prompt that hold a verdict, by question, run and check."""
    path = results_path(recording)
    rows = load_rows(path) if path.exists() else []
    return {
        (row["question"], row["run"], row["check"]): row
        for row in rows
        if row["verdict"] and is_from(judge, row)
    }


def load_verdicts(recording, judge):
    """Just the verdicts from the saved results."""
    return {key: row["verdict"] for key, row in load_results(recording, judge).items()}


def is_from(judge, row):
    return (row["model"], row["prompt_fingerprint"]) == (judge["model"], judge["fingerprint"])


def judge_recording(recording, judge, entries, bank, counts):
    """Judge the wording checks in a recording that have no verdict yet."""
    done = load_verdicts(recording, judge)
    entry_for = {entry["question"]: entry for entry in entries}
    to_judge = []
    for row in load_rows(recording):
        if "error" in row:
            continue
        entry = entry_for[row["question"]]
        wording = grade_response(entry, expected_answer(entry, bank), row, bank)["wording_check"]
        if wording and (row["question"], row["run"], wording["check"]) not in done:
            to_judge.append(
                {
                    "run": row["run"],
                    "question": row["question"],
                    "check": wording["check"],
                    "answer": row["final_answer"] or "",
                }
            )
    return judge_rows(to_judge, results_path(recording), judge, counts)


# Calibration


def calibration_misses(judge):
    """Cases this model and prompt ever got wrong, or have no verdict for, in the saved calibration."""
    rows = load_rows(CALIBRATION_FILE) if Path(CALIBRATION_FILE).exists() else []
    misses = []
    for case in load_rows(CASES_FILE):
        verdicts = [
            row["verdict"]
            for row in rows
            if row["verdict"]
            and is_from(judge, row)
            and all(row[name] == case[name] for name in ("question", "check", "answer"))
        ]
        # A later right answer does not cancel a wrong one, or a bad judge could be rerun until it passed.
        wrong = [verdict for verdict in verdicts if verdict != case["label"]]
        if wrong or not verdicts:
            misses.append(case | {"verdict": wrong[0] if wrong else None})
    return misses


def calibration_score(judge):
    """How this model and prompt did on the labelled cases, for the report."""
    cases, misses = len(load_rows(CASES_FILE)), len(calibration_misses(judge))
    return "not calibrated" if misses == cases else f"{cases - misses} of {cases} right in calibration"


def calibrate(judge, counts):
    """Judge every labelled case, print each miss, and say if the judge can be trusted."""
    cases = load_rows(CASES_FILE)
    stopped = judge_rows(cases, CALIBRATION_FILE, judge, counts)
    misses = calibration_misses(judge)
    for miss in misses:
        print(f"MISS {miss['check']}: wanted {miss['label']}, got {miss['verdict']}: {miss['answer']}")
    print(f"{len(cases) - len(misses)} of {len(cases)} right, {counts.get('judge', 0)} requests sent.")
    if stopped:
        print(f"Calibration stopped early. {stopped}")
    return not misses and not stopped


def main():
    parser = argparse.ArgumentParser(description="Judge the wording checks in a saved recording.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("recording", nargs="?", help="a file in recordings/")
    target.add_argument("--calibrate", action="store_true", help="test the judge on the labelled cases")
    arguments = parser.parse_args()

    load_env_file()
    judge, counts = load_judge(), {}
    if arguments.calibrate:
        return 0 if calibrate(judge, counts) else 1
    entries, bank = load_json("question_map.json"), load_bank_data("data")
    stopped = judge_recording(arguments.recording, judge, entries, bank, counts)
    print(f"{counts.get('judge', 0)} requests sent. Results are in {results_path(arguments.recording)}.")
    if stopped:
        print(f"Judging stopped early. {stopped}")
    return 1 if stopped else 0


if __name__ == "__main__":
    sys.exit(main())
