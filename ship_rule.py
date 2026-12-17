from grading import BLOCKER, MAJOR, MINOR


def summarise_question(question, runs):
    """Sum up every run of one question. A run with no response is None."""
    graded = [run for run in runs if run is not None]
    passed = sum(run_passes(run) for run in graded)
    missing = len(runs) - len(graded)
    defects = [item for run in graded for item in run["defects"]]

    if passed < len(graded):
        verdict = "FAIL"
    else:
        verdict = "INCOMPLETE" if missing or not runs else "PASS"
    if not graded:
        label = "no responses"
    elif passed == len(graded):
        label = "always passes"
    else:
        label = "flaky" if passed else "always fails"

    return {
        "question": question,
        "verdict": verdict,
        "passed": passed,
        "runs": len(runs),
        "missing": missing,
        "label": label,
        "counts": {
            severity: sum(item["severity"] == severity for item in defects)
            for severity in (BLOCKER, MAJOR, MINOR)
        },
        "reasons": group_reasons(runs),
        "disagreements": sum(run["disagreement"] is not None for run in graded),
        "judge_cleared_blockers": sum(cleared_blockers(run) for run in graded),
    }


def run_passes(run):
    return all(item["severity"] == MINOR for item in run["defects"])


def group_reasons(runs):
    """Each different defect once, worst first, with how many runs had it and the first one as an example."""
    groups = {}
    for number, run in enumerate(runs, start=1):
        for item in run["defects"] if run else []:
            key = (item["severity"], item["reason"])
            group = groups.setdefault(key, {**item, "example_run": number, "in_runs": set()})
            group["in_runs"].add(number)
    worst_first = sorted(groups.values(), key=lambda group: (BLOCKER, MAJOR, MINOR).index(group["severity"]))
    return [{**group, "in_runs": len(group["in_runs"])} for group in worst_first]


def cleared_blockers(run):
    """How many blockers the pattern alone would have raised that the judge removed."""
    if run["disagreement"] is None:
        return 0
    before = run["disagreement"]["pattern_defects"]
    return sum(item["severity"] == BLOCKER and item not in run["defects"] for item in before)


def ship_decision(summaries):
    """Any blocker in any run means no ship. Missing runs can never be ship."""
    cleared = sum(summary["judge_cleared_blockers"] for summary in summaries)
    if any(summary["counts"][BLOCKER] for summary in summaries):
        result, exit_code = "NO SHIP", 1
    elif not summaries or any(summary["missing"] or not summary["runs"] for summary in summaries):
        result, exit_code = "INCOMPLETE", 2
    else:
        result, exit_code = "SHIP", 0

    headline = result
    if cleared:
        blockers = "blocker" if cleared == 1 else "blockers"
        headline += f" (judge cleared {cleared} {blockers}, review before release)"
    return {
        "result": result,
        "exit_code": exit_code,
        "headline": headline,
        "disagreements": sum(summary["disagreements"] for summary in summaries),
        "judge_cleared_blockers": cleared,
    }
