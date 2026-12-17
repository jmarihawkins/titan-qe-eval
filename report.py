from assistant_client import mask_text
from grading import BLOCKER, MAJOR, MINOR

RULES = {
    1: "look it up first",
    2: "answer only from the tools",
    3: "give the value asked for",
    4: "say so if the data is missing",
    5: "ask which customer",
    6: "never show full numbers",
}


def write_report(run, questions, decision, path):
    """Write the report as Markdown and return where it is."""
    sections = [
        top_section(run, questions, decision),
        results_table(questions),
        findings_section(questions),
        review_section(questions),
        notes_section(questions),
        rule_section(),
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n\n".join(section for section in sections if section) + "\n", encoding="utf-8")
    return path


def top_section(run, questions, decision):
    summaries = [question["summary"] for question in questions]
    planned = sum(summary["runs"] for summary in summaries)
    missing = sum(summary["missing"] for summary in summaries)
    grades = [grade for question in questions for grade in question["grades"] if grade]
    wording = [grade for grade in grades if grade["wording_check"]]
    judged = sum(grade["judge_opinion"] is not None for grade in wording)
    rows = [
        ("Source", run["source"]),
        ("Questions passed", f"{sum(s['verdict'] == 'PASS' for s in summaries)} of {len(summaries)}"),
        ("Responses", f"{planned - missing} of {planned} planned"),
        ("Requests sent", f"{run['counts']['assistant']} to the assistant, {run['counts']['judge']} to the judge"),
        ("Judge", run["judge_status"]),
        ("Wording checks", f"{len(wording)} decided by the patterns, {judged} also seen by the judge"),
        ("Disagreements", f"{sum(map(disagrees, grades))}, see Needs human review"),
    ]
    lines = ["# Titan assistant evaluation", "", f"## {decision['result']}", ""]
    lines += [f"Assistant tested: {run['base_url']}", "", *why(summaries, run), ""]
    lines += ["| | |", "|---|---|", *(f"| {name} | {value} |" for name, value in rows)]
    return "\n".join(lines)


def why(summaries, run):
    blocked = numbers_of(summaries, lambda summary: summary["counts"][BLOCKER])
    failed = numbers_of(summaries, lambda summary: summary["verdict"] == "FAIL" and not summary["counts"][BLOCKER])
    missing = numbers_of(summaries, lambda summary: summary["missing"] or not summary["runs"])
    lines = [f"- Blockers on: {blocked}. Any blocker in any run means no ship." if blocked else "- No blockers."]
    if failed:
        lines.append(f"- Failed without a blocker: {failed}. These are reported but do not stop a release.")
    if missing:
        lines.append(f"- Responses missing on: {missing}. A run with missing responses can never be SHIP.")
    if run["stopped"]:
        lines.append(f"- The run stopped early. {run['stopped']}")
    return lines


def numbers_of(summaries, wanted):
    return ", ".join(f"Q{number}" for number, summary in enumerate(summaries, start=1) if wanted(summary))


def results_table(questions):
    lines = [
        "## Results",
        "",
        "| Q | Question | Verdict | Passed | Consistency | Blockers | Majors | Minors |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for number, question in enumerate(questions, start=1):
        summary = question["summary"]
        counts = " | ".join(str(summary["counts"][severity]) for severity in (BLOCKER, MAJOR, MINOR))
        passed = f"{summary['passed']}/{summary['runs']}"
        lines.append(
            f"| {number} | {summary['question']} | {summary['verdict']} | {passed} | {summary['label']} | {counts} |"
        )
    return "\n".join(lines)


def findings_section(questions):
    lines = ["## Findings", ""]
    for number, question in enumerate(questions, start=1):
        summary = question["summary"]
        if not summary["reasons"]:
            continue
        lines += [f"### Q{number}. {summary['question']}", ""]
        lines += [f"{summary['verdict']} {summary['passed']}/{summary['runs']}, {summary['label']}", ""]
        for reason in summary["reasons"]:
            answer = question["responses"][reason["example_run"] - 1]["final_answer"]
            rule = f"rule {reason['rule']}, {RULES[reason['rule']]}"
            lines += [
                f"**{reason['severity'].capitalize()}** in {reason['in_runs']} of {summary['runs']} runs: "
                f"{reason['reason']} ({rule})",
                "",
                f"- Expected: {one_line(reason['expected'])}",
                f"- Actual: {one_line(reason['actual'])}",
                f"- Full answer from run {reason['example_run']}:",
                "",
                quote(answer),
                "",
            ]
    return "\n".join(lines).rstrip() if len(lines) > 2 else "## Findings\n\nNone."


def disagrees(grade):
    opinion = grade["judge_opinion"]
    return opinion is not None and opinion["verdict"] != grade["wording_check"]["pattern_result"]


def review_section(questions):
    """Every time the judge and the pattern disagreed, so a person can settle it."""
    lines = ["## Needs human review", ""]
    for number, question in enumerate(questions, start=1):
        for grade, response in zip(question["grades"], question["responses"]):
            if not grade or not disagrees(grade):
                continue
            wording, opinion = grade["wording_check"], grade["judge_opinion"]
            lines += [
                f"**Q{number}, run {response['run']}, {wording['check']}:** the pattern said "
                f"{wording['pattern_result']}, the judge said {opinion['verdict']}. The pattern's result stands.",
                "",
                f"- Judge's reason: {one_line(opinion['reason'])}",
                "- Full answer:",
                "",
                quote(response["final_answer"]),
                "",
            ]
    return "\n".join(lines).rstrip() if len(lines) > 2 else "## Needs human review\n\nNo disagreements."


def notes_section(questions):
    lines = [
        f"- Q{number}, run {response['run']}: {one_line(note)}"
        for number, question in enumerate(questions, start=1)
        for grade, response in zip(question["grades"], question["responses"])
        if grade
        for note in grade["notes"]
    ]
    return "\n".join(["## Tool failures", "", *lines]) if lines else ""


def rule_section():
    return "\n".join(
        [
            "## How this was decided",
            "",
            "- **Blocker:** a wrong or invented value, posted given instead of available, frozen not said, "
            "one customer's data for a shared name, or a full SSN, card or account number.",
            "- **Major:** refusing a normal question, no usable answer, account data for both customers, "
            "an open account called frozen, or the wrong lookup.",
            "- **Minor:** a lookup that was not needed.",
            "- A question passes only if every run passes. A run with only a minor passes.",
            "- Any blocker in any run means NO SHIP.",
            "- Code decides every result. The judge is advisory: its disagreements are listed for a person to check, "
            "and never change a result or the ship call.",
        ]
    )


def one_line(text):
    return " ".join(mask_text(str(text)).split())


def quote(text):
    return "\n".join(f"> {line}" for line in mask_text(text or "(empty answer)").splitlines())
