import argparse
import subprocess
import sys
from pathlib import Path

from assistant_client import (
    DEFAULT_BASE_URL,
    collect_responses,
    load_env_file,
    load_rows,
    new_recording_path,
    required_key,
    responses_by_question,
    setting,
)
from expected_answers import (
    expected_answer,
    load_bank_data,
    load_json,
    load_questions,
    match_questions,
)
from grading import grade_response
from judge import is_calibrated, judge_recording, load_judge, load_results, results_path
from report import write_report
from ship_rule import ship_decision, summarise_question

DEFAULT_DATA = "data"
DEFAULT_QUESTIONS = "docs/QUESTIONS.md"
RECORDINGS = "recordings"
REPORTS = "reports"


def read_arguments(argv):
    parser = argparse.ArgumentParser(description="Test the banking assistant and decide if it is safe to ship.")
    parser.add_argument("--runs", type=int, help="times to ask each question (default 10)")
    parser.add_argument("--data", default=DEFAULT_DATA, help="folder with the bank data")
    parser.add_argument("--questions", default=DEFAULT_QUESTIONS, help="the numbered question list")
    parser.add_argument("--replay", metavar="FILE", help="grade a saved recording instead of asking live")
    parser.add_argument("--no-judge", action="store_true", help="use the code checks alone")
    arguments = parser.parse_args(argv)
    if arguments.replay and arguments.runs:
        parser.error("--runs does not apply to --replay, because the recording already has its runs")
    if arguments.runs is not None and arguments.runs < 1:
        parser.error("--runs must be 1 or more")
    return arguments


def run_live(path, entries, bank, runs, use_judge):
    """Ask every question, save the responses, then have the judge check the wording."""
    required_key("TITAN_API_KEY")
    judge = load_judge()
    if use_judge:
        required_key("OPENAI_API_KEY")
        if not is_calibrated(judge):
            raise ValueError(
                f"The judge is not calibrated for {judge['model']} and the current prompt. "
                "Run python judge.py --calibrate, or use --no-judge."
            )

    counts = {"assistant": 0, "judge": 0}
    print(f"Asking {len(entries)} questions {runs} times. Saving to {path}.")
    rows, stopped = collect_responses([entry["question"] for entry in entries], runs, path, counts)

    results, judge_status = {}, "off (--no-judge)"
    if use_judge:
        print("Judging the wording checks.")
        judge_stopped = judge_recording(path, judge, entries, bank, counts)
        results, judge_status = load_results(path, judge), f"on, {judge['model']}"
        if judge_stopped:
            judge_status += f", stopped early: {judge_stopped}"
    return {
        "source": f"live run, saved to {path.as_posix()}",
        "base_url": setting("TITAN_BASE_URL", DEFAULT_BASE_URL),
        "recording": path,
        "rows": rows,
        "stopped": stopped,
        "counts": counts,
        "judge_results": results,
        "judge_status": judge_status,
    }


def run_replay(path, use_judge):
    """Read a saved recording and its saved judge results. Sends nothing."""
    results, judge_status = {}, "off (--no-judge)"
    saved = load_rows(results_path(path)) if results_path(path).exists() else []
    if use_judge and not saved:
        judge_status = "no saved results, so the patterns decided the wording checks"
    elif use_judge:
        # CI has no .env, so take the model from the saved results.
        judge = load_judge() | {"model": saved[-1]["model"]}
        if is_calibrated(judge):
            results, judge_status = load_results(path, judge), f"on, saved results from {judge['model']}"
        else:
            judge_status = (
                f"NOT CALIBRATED for {judge['model']} and the current prompt, "
                "so its results were ignored and the patterns decided"
            )
    rows = load_rows(path)
    return {
        "source": f"recording {Path(path).as_posix()}",
        "base_url": rows[0].get("base_url", "not recorded") if rows else "not recorded",
        "recording": Path(path),
        "rows": rows,
        "stopped": rows[-1].get("stopped") if rows else None,
        "counts": {"assistant": 0, "judge": 0},
        "judge_results": results,
        "judge_status": judge_status,
    }


def grade_run(run, entries, bank):
    """Grade every response, using the judge's verdict on the wording where there is one."""
    responses = responses_by_question([entry["question"] for entry in entries], run["rows"])
    questions = []
    for entry in entries:
        expected = expected_answer(entry, bank)
        answers = responses[entry["question"]]
        grades = [
            grade_with_judge(entry, expected, response, bank, run["judge_results"]) if response else None
            for response in answers
        ]
        summary = summarise_question(entry["question"], grades)
        questions.append({"summary": summary, "grades": grades, "responses": answers})
    return questions


def grade_with_judge(entry, expected, response, bank, judge_results):
    grade = grade_response(entry, expected, response, bank)
    wording = grade["wording_check"]
    result = judge_results.get((entry["question"], response["run"], wording["check"])) if wording else None
    if result:
        grade = grade_response(entry, expected, response, bank, result["verdict"])
    return grade | {"judge_reason": result["reason"] if result else None}


def replay_command(arguments, path):
    """The exact command that grades a saved recording with the same options."""
    command = ["python", "run_eval.py", "--replay", path.as_posix()]
    for option, value, default in (
        ("--data", arguments.data, DEFAULT_DATA),
        ("--questions", arguments.questions, DEFAULT_QUESTIONS),
    ):
        if value != default:
            command += [option, value]
    if arguments.no_judge:
        command.append("--no-judge")
    return subprocess.list2cmdline(command)


def main(argv=None):
    arguments = read_arguments(argv)
    load_env_file()
    path = new_recording_path(RECORDINGS)
    try:
        bank = load_bank_data(arguments.data)
        entries = match_questions(load_questions(arguments.questions), load_json("question_map.json"))
        # Work out every answer first, so a data problem stops the run before anything is sent.
        for entry in entries:
            expected_answer(entry, bank)
        use_judge = not arguments.no_judge
        if arguments.replay:
            run = run_replay(arguments.replay, use_judge)
        else:
            run = run_live(path, entries, bank, arguments.runs or 10, use_judge)
    except (ValueError, OSError) as error:
        print(f"The run could not finish. {error}")
        return 2
    except KeyboardInterrupt:
        if path.exists():
            print(f"\nStopped. Everything received is saved. To grade it, run:\n{replay_command(arguments, path)}")
        else:
            print("\nStopped. Nothing was recorded.")
        return 2

    questions = grade_run(run, entries, bank)
    decision = ship_decision([question["summary"] for question in questions])
    report = write_report(run, questions, decision, Path(REPORTS) / f"{run['recording'].stem}.md")
    print(decision["headline"])
    print(f"Report: {report.as_posix()}")
    return decision["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
