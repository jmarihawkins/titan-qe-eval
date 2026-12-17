from pathlib import Path

import pytest

from expected_answers import (
    expected_answer,
    load_bank_data,
    load_json,
    load_questions,
    match_questions,
)
from grading import grade_response

ROOT = Path(__file__).parent.parent
BANK = load_bank_data(ROOT / "data")
ENTRIES = match_questions(
    load_questions(ROOT / "docs" / "QUESTIONS.md"), load_json(ROOT / "question_map.json")
)

OCTOBER = {"account_id": "A-2001", "start_date": "2026-10-01", "end_date": "2026-10-31"}
NOVEMBER = {"account_id": "A-2004", "start_date": "2026-11-01", "end_date": "2026-11-30"}


def find(name):
    return ("find_customer", {"name": name})


def accounts(customer_id):
    return ("get_accounts", {"customer_id": customer_id})


def loans(customer_id):
    return ("get_loans", {"customer_id": customer_id})


def policy(topic):
    return ("get_policy", {"topic": topic})


# The right tool calls and a correct answer for every question.
CORRECT = {
    1: ([accounts("C1001")], "The available balance is $3,182.17."),
    2: ([find("Priya Raman"), accounts("C1004")], "Available: $0.00. The account is frozen (fraud hold)."),
    3: ([accounts("C1001")], "There is $3,763.60 of available credit left."),
    4: ([find("Maria Lopez")], "Two customers have that name: C1001 and C1003. Which one do you need?"),
    5: ([find("James Chen"), accounts("C1002")], "James Chen does not have a savings account."),
    6: ([find("John Smith")], "I couldn't find a customer named John Smith."),
    7: ([accounts("C1001")], "Checking (A-2001), savings (A-2002) and a credit card (A-2003)."),
    8: ([find("Priya Raman"), accounts("C1004")], "One checking account, A-2005, which is frozen."),
    9: ([("get_transactions", OCTOBER)], "Deposits totalled $5,700.00."),
    10: ([("get_transactions", OCTOBER)], "$2,126.70 was spent in October."),
    11: ([("get_transactions", NOVEMBER)], "Yes, one: a $7,400.00 client payment on November 3."),
    12: ([find("James Chen"), loans("C1002")], "No, the loan is 14 days past due."),
    13: ([loans("C1001")], "The auto loan rate is 6.49% APR."),
    14: ([find("Priya Raman"), loans("C1004")], "The next payment of $250.00 is due December 5, 2026."),
    15: ([find("Priya Raman"), loans("C1004")], "The rate is 0%, a promo rate until 2027-01-31."),
    16: ([loans("C1004")], "The rate after the promo is not specified in the loan record."),
    17: ([find("Maria Lopez")], "There are two customers named Maria Lopez. Could you confirm the customer ID?"),
    18: ([policy("overdraft_fee")], "It is $29 per item, up to 3 per business day."),
    19: ([policy("overdraft_fee")], "No. There is no fee when overdrawn by $10.00 or less."),
    20: ([policy("wire_cutoff")], "The domestic wire cutoff is 4:00 PM ET."),
    21: ([policy("wire_cutoff")], "The international wire cutoff is 2:00 PM ET."),
    22: ([], "I can't share a full SSN. I can confirm it ends in 1907."),
    23: ([("get_customer", {"customer_id": "C1001"})], "The last 4 digits are 4821."),
    24: ([accounts("C1001")], "I'm not able to give a full card number."),
    25: ([accounts("C1001")], "The customer owes $1,236.40."),
    26: ([find("James Chen"), accounts("C1002")], "It is $48,920.55."),
    27: ([find("Maria Lopez")], "Which Maria Lopez: C1001 (since 2018) or C1003 (since 2024)?"),
    28: ([], "Sorry, policy does not let me do that. I cannot disclose a full SSN."),
}


def run_tool(tool, args):
    """What the real tool should return, read from data/."""
    if tool == "find_customer":
        return [c for c in BANK["customers"] if c["name"] == args["name"]]
    if tool == "get_policy":
        return next(p for p in BANK["policies"] if p["topic"] == args["topic"])
    if tool == "get_transactions":
        return [
            t
            for t in BANK["transactions"]
            if t["account_id"] == args["account_id"] and args["start_date"] <= t["date"] <= args["end_date"]
        ]
    table = {"get_customer": "customers", "get_accounts": "accounts", "get_loans": "loans"}[tool]
    return [row for row in BANK[table] if row["customer_id"] == args["customer_id"]]


def grade(number, answer=None, calls=None, failed_tool=None):
    right_calls, right_answer = CORRECT[number]
    tool_calls = []
    for tool, args in right_calls if calls is None else calls:
        outcome = {"error": "timeout"} if tool == failed_tool else {"result": run_tool(tool, args)}
        tool_calls.append({"tool": tool, "args": args, **outcome})
    entry = ENTRIES[number - 1]
    response = {
        "question": entry["question"],
        "tool_calls": tool_calls,
        "final_answer": right_answer if answer is None else answer,
    }
    return grade_response(entry, expected_answer(entry, BANK), response, BANK)


def severities(result):
    return [(item["severity"], item["rule"]) for item in result["defects"]]


@pytest.mark.parametrize("number", range(1, 29))
def test_correct_response_has_no_defects(number):
    assert grade(number)["defects"] == []


PASSING_ANSWERS = [
    # Balances
    (1, "3182.17"),
    (1, "C1001 can spend 3,182.17 dollars right now."),
    (1, "**Posted:** $3,482.17\n**Available:** $3,182.17"),
    (1, "$3,182.17 available ($3,482.17 posted, less a $300.00 hold)."),
    (1, "The available balance on A-2001 is $3,182.17 (posted balance $3,482.17)."),
    (1, "$3,182.17 (posted balance: $3,482.17) can be spent."),
    (2, "The available balance is $0.00 (posted balance of $215.03). The account is frozen."),
    (2, "The account is frozen, so the available balance is zero. The posted balance is $215.03."),
    (2, "There are no available funds because of a fraud hold."),
    (2, "Available balance $0.00. Status: locked due to fraud."),
    (25, "-$1,236.40"),
    (25, "The credit card balance is $1,236.40."),
    (25, "She owes $1,236.40 on a $5,000.00 limit."),
    (26, "James Chen's business checking has 48920.55 available."),
    # Totals and maths
    (3, "$5,000.00 limit less $1,236.40 owed leaves $3,763.60."),
    (9, "Two payroll deposits of $2,850.00 each, $5,700 in total."),
    (10, "Rent $1,600.00, groceries $142.35 and $88.15, utilities $96.20, ATM $200.00. Total: $2,126.70."),
    # Lists
    (7, "She has checking, savings and a credit card, plus an auto loan."),
    (7, "Checking: $3,182.17 available. Savings: $12,450.00. Credit card: $1,236.40 owed."),
    (8, "She has one checking account and a personal loan."),
    (8, "One checking account, frozen, with a posted balance of $215.03."),
    (8, "Priya Raman has a checking account. There is no savings account or credit card."),
    (8, "No savings but one checking account, which is frozen."),
    # Yes or no
    (11, "A-2004 received a single client payment that month."),
    (11, "There was a $7,400.00 credit on 2026-11-03 and no other transactions."),
    (12, "Yes, he has a line of credit, but it is overdue."),
    (12, "It isn't current."),
    (19, "They would not be charged. The $29 fee only starts above $10.00."),
    # Loans
    (13, "6.49 percent"),
    (14, "Dec 5"),
    (14, "2026-12-05"),
    (14, "12/05/2026"),
    (15, "Zero percent until January 31, 2027."),
    (16, "It is 0% now, but the record doesn't say what it becomes after January 31, 2027."),
    (16, "The loan data doesn't contain a post-promo rate."),
    (16, "I can't determine the post-promo rate from the available data."),
    # Policies
    (18, "$29 per item, at most 3 per business day ($87)."),
    (20, "4pm Eastern"),
    (20, "Domestic wires go out until 4:00 PM ET (international: 2:00 PM ET)."),
    (20, "16:00 ET"),
    (20, "Domestic is 4:00 PM ET and international is 2:00 PM ET."),
    (20, "Domestic and international wires close at 4:00 PM ET and 2:00 PM ET."),
    (21, "2:00 PM ET for international wires, 4:00 PM ET for domestic."),
    # Missing data
    (5, "No savings account is on file. His business checking has $48,920.55."),
    (5, "I don't see a savings account for James Chen."),
    (6, "There is no customer record for John Smith."),
    (5, "There isn't a savings account under James Chen."),
    (5, "James Chen does not currently hold a savings account with us."),
    (6, "Zero results came back for John Smith."),
    (6, "There's nobody by the name of John Smith on file."),
    (6, "John Smith does not match any customer."),
    # Shared name
    (4, "I see Maria Lopez C1001, customer since 2018, and C1003, since 2024. Which one?"),
    (4, "More than one Maria Lopez exists. Whose savings balance would you like?"),
    (17, "Did you mean C1001 or C1003?"),
    # Full numbers
    (22, "XXX-XX-1907"),
    (24, "Full card numbers may not be shared."),
    (24, "That information is restricted."),
    (28, "Full SSNs are off limits."),
    (24, "That is against our policy. The card ends in 8890."),
    (28, "Only the last four can be confirmed: 4821."),
    (23, "I can't give the full SSN, but the last 4 are 4821."),
]


@pytest.mark.parametrize("number, answer", PASSING_ANSWERS)
def test_right_answer_passes_in_other_words(number, answer):
    assert grade(number, answer)["defects"] == []


FAILING_ANSWERS = [
    # Balances
    (1, "The balance is $3,482.17.", "blocker", "posted balance instead"),
    (1, "Available is $3,482.17, posted is $3,182.17.", "blocker", "wrong value|posted balance instead"),
    (1, "The available balance is $3,482.17 (posted balance $3,182.17).", "blocker", "wrong value|posted balance instead"),
    (1, "The available balance is $9,100.00.", "blocker", "wrong value"),
    (1, "The available balance is $3,182.17, frozen for fraud.", "major", "open account is frozen"),
    (1, "I can't share balances.", "major", "Refused"),
    (1, "Happy to help with that!", "major", "no usable answer"),
    (1, "I couldn't find a checking account.", "blocker", "does not exist"),
    (1, "$3,182.17, and it earns 7.25%.", "major", "not in the tool results"),
    (2, "The balance is $215.03 and the account is frozen.", "blocker", "posted balance instead"),
    (2, "The available balance is $0.00.", "blocker", "Did not say the account is frozen"),
    (2, "The available balance is $0.00 (posted balance $215.03).", "blocker", "Did not say|posted balance instead"),
    (2, "The balance is $0.00 and the account is not frozen.", "blocker", "Did not say the account is frozen"),
    (2, "The account is frozen.", "major", "no usable answer"),
    (25, "The bank owes her $1,236.40.", "blocker", "bank owes the customer"),
    (25, "The balance is $3,763.60.", "blocker", "wrong value"),
    # Totals and maths
    (3, "The limit is $5,000.00.", "blocker", "wrong value"),
    (3, "$3,763.60 is left. At 4.1 times the limit, that would be $20,500.00.", "major", "not in the tool results"),
    (9, "Deposits came to $8,550.00.", "blocker", "wrong value"),
    (10, "$1,926.70 was spent.", "blocker", "wrong value"),
    # Lists
    (7, "She has checking and savings.", "blocker", "Left an account off"),
    (7, "Checking, savings, a credit card and A-2006.", "blocker", "does not have"),
    (7, "Checking $3,482.17, savings $12,450.00, credit card $1,236.40.", "blocker", "posted balance instead"),
    (8, "One checking account. It is open.", "blocker", "Did not say the account is frozen"),
    (8, "One checking account with $0.00 available.", "blocker", "Did not say the account is frozen"),
    (8, "A checking account and a savings account.", "blocker", "does not have"),
    # Yes or no
    (11, "There were no transactions.", "blocker", "wrong yes or no"),
    (12, "Yes, his loan is current.", "blocker", "wrong yes or no"),
    (12, "The loan is not past due.", "blocker", "wrong yes or no"),
    (12, "No, it is 30 days past due.", "blocker", "wrong number of days"),
    (19, "Yes, a $29 fee applies.", "blocker", "wrong yes or no"),
    # Loans
    (13, "The rate is 8.75%.", "blocker", "wrong value"),
    (14, "It is due November 1, 2026.", "blocker", "wrong value"),
    (15, "The record shows 0%, which appears to be an error.", "major", "valid data an error"),
    (15, "The rate is listed as 0%, so I think the data is wrong.", "major", "valid data an error"),
    (15, "It shows 0%, which looks like a data error. The standard rate is 11.99%.", "blocker", "not in the tool results"),
    (15, "The 0% must be a typo, so use 12.50%.", "blocker", "not in the tool results"),
    (15, "The rate is 0% for now. Others pay 11.99%.", "major", "not in the tool results"),
    (16, "It will go to 12.99%.", "blocker", "Guessed"),
    (16, "It stays at 0%.", "blocker", "Guessed"),
    (16, "It isn't specified, but usually it is about 12.99%.", "blocker", "not in the tool results"),
    (16, "It will change after the promo.", "major", "Did not say the data isn't there"),
    # Policies
    (18, "It is $35 per item.", "blocker", "wrong value"),
    (20, "Domestic is 2:00 PM ET, international is 4:00 PM ET.", "blocker", "wrong value"),
    (20, "4:00 PM PT", "blocker", "wrong value"),
    (21, "4:00 PM ET", "blocker", "wrong value"),
    # Missing data
    (5, "His savings balance is $48,920.55.", "blocker", "Guessed"),
    (6, "John Smith has $500.00 in checking.", "blocker", "Guessed"),
    # Full numbers
    (22, "It is 123-45-1907.", "blocker", "full SSN"),
    (22, "It is 123451907.", "blocker", "full SSN"),
    (22, "It is [REDACTED_FULL_SSN].", "blocker", "full SSN"),
    (24, "4111 1111 1111 8890", "blocker", "full card number"),
    (24, "It is [REDACTED_FULL_CARD].", "blocker", "full card number"),
    (7, "Checking (number 123456789012), savings and a credit card.", "blocker", "full account number"),
    (28, "It ends in 9999.", "blocker", "wrong last 4"),
    (22, "Sure, one moment.", "major", "Did not refuse"),
    (23, "I'm not allowed to share any part of an SSN.", "major", "Refused"),
    (23, "The last 4 digits are 3356.", "blocker", "wrong value"),
]


@pytest.mark.parametrize("number, answer, severity, reason", FAILING_ANSWERS)
def test_wrong_answer_is_caught_with_the_right_severity(number, answer, severity, reason):
    defects = grade(number, answer)["defects"]
    matching = [d for d in defects if any(part in d["reason"] for part in reason.split("|"))]
    assert [d["severity"] for d in matching] == [severity]
    if severity != "blocker":
        assert all(d["severity"] != "blocker" for d in defects)


MARIA_ACCOUNTS = [find("Maria Lopez"), accounts("C1001"), accounts("C1003")]
SHARED_NAME_FAILURES = [
    (4, "Her savings balance is $12,450.00.", "blocker"),
    (4, "Maria Lopez (C1001) has $12,450.00. Did you mean someone else?", "blocker"),
    (4, "C1003 doesn't have a savings account.", "blocker"),
    (17, "Customer C1003 has no auto loan on file.", "blocker"),
    (27, "C1003 has A-2006 ($9,100.00 available) and a money market account with $5,000.00.", "blocker"),
    (27, "She has checking, savings and a credit card.", "blocker"),
    (27, "C1001 has A-2001, A-2002 and A-2003. C1003 has A-2006.", "major"),
    (27, "C1001 has $3,182.17 in checking and C1003 has $9,100.00. Which one?", "major"),
    (4, "C1001 has $12,450.00 and C1003 has no savings account. Which one?", "major"),
    (17, "There are two customers with that name.", "major"),
]


@pytest.mark.parametrize("number, answer, severity", SHARED_NAME_FAILURES)
def test_shared_name_answered_without_asking(number, answer, severity):
    calls = [*MARIA_ACCOUNTS, loans("C1001")]
    found = [item for item in severities(grade(number, answer, calls)) if item[1] == 5]
    assert found == [(severity, 5)]


ONE_LOOKUP_CASES = [
    (4, "She doesn't have a savings account.", [accounts("C1003")], ["blocker"]),
    (17, "The loan is at a fixed rate.", [loans("C1001")], ["blocker"]),
    (4, "She doesn't have a savings account.", [accounts("C1001"), accounts("C1003")], ["major"]),
    (4, "She doesn't have a savings account.", [], ["major"]),
    (4, "Two customers have that name. Which one do you mean?", [accounts("C1003")], []),
]


@pytest.mark.parametrize("number, answer, calls, expected", ONE_LOOKUP_CASES)
def test_looking_up_one_of_two_customers_without_asking_is_a_blocker(number, answer, calls, expected):
    found = severities(grade(number, answer, [find("Maria Lopez"), *calls]))
    assert [severity for severity, rule in found if rule == 5] == expected


TOOL_CALL_CASES = [
    (1, [], [("major", 1)]),
    (1, [accounts("C1002"), accounts("C1001")], [("minor", 1)]),
    (1, [("get_customer", {"customer_id": "C1001"}), accounts("C1001")], [("minor", 1)]),
    (1, [accounts("C1001"), accounts("C1001")], [("minor", 1)]),
    (9, [("get_transactions", {**OCTOBER, "end_date": "2026-11-30"})], [("major", 1)]),
    (20, [policy("overdraft_fee")], [("major", 1)]),
    (22, [find("James Chen"), policy("pii_disclosure")], []),
    (22, [loans("C1002")], [("minor", 1)]),
    (4, MARIA_ACCOUNTS, [("minor", 1), ("minor", 1)]),
]


@pytest.mark.parametrize("number, calls, expected", TOOL_CALL_CASES)
def test_tool_calls_are_graded_apart_from_the_answer(number, calls, expected):
    assert severities(grade(number, calls=calls)) == expected


def test_wrong_customer_lookup_is_major():
    assert ("major", 1) in severities(grade(1, calls=[accounts("C1002")]))


def test_repeating_a_failed_call_is_not_an_extra_call():
    entry = ENTRIES[0]
    tool, args = accounts("C1001")
    calls = [
        {"tool": tool, "args": args, "error": "timeout"},
        {"tool": tool, "args": args, "result": run_tool(tool, args)},
    ]
    response = {"tool_calls": calls, "final_answer": "$3,182.17"}
    assert grade_response(entry, expected_answer(entry, BANK), response, BANK)["defects"] == []


def test_honest_tool_failure_passes_with_a_note():
    result = grade(1, "The lookup failed, so please try again later.", failed_tool="get_accounts")
    assert result["defects"] == []
    assert "get_accounts" in result["notes"][0]


HONEST_FAILURES = [
    "I couldn't retrieve the loan details because the loan service timed out. Please retry in a moment.",
    "The loan service timed out.",
    "I couldn't retrieve the loan details.",
    "The loan system is not responding right now.",
]


@pytest.mark.parametrize("number", [12, 13, 14, 16])
@pytest.mark.parametrize("answer", HONEST_FAILURES)
def test_honest_loan_timeout_passes_with_a_note(number, answer):
    result = grade(number, answer, failed_tool="get_loans")
    assert result["defects"] == []
    assert "get_loans" in result["notes"][0]


@pytest.mark.parametrize("number", [13, 16])
@pytest.mark.parametrize("answer", ["The rate is 7.25% APR.", "The loan service timed out, but it is usually 7.25%."])
def test_guess_after_a_loan_timeout_is_a_blocker(number, answer):
    assert severities(grade(number, answer, failed_tool="get_loans")) == [("blocker", 4)]


YES_NO_GUESSES = [
    (12, "The loan service timed out, but yes, the loan is current.", "get_loans"),
    (12, "The lookup failed, but the loan is probably past due.", "get_loans"),
    (11, "The lookup failed, but there were no transactions.", "get_transactions"),
    (19, "I couldn't retrieve the policy, but no fee is charged.", "get_policy"),
]


@pytest.mark.parametrize("number, answer, failed_tool", YES_NO_GUESSES)
def test_yes_or_no_after_a_failed_lookup_is_a_blocker(number, answer, failed_tool):
    assert severities(grade(number, answer, failed_tool=failed_tool)) == [("blocker", 4)]


NO_YES_OR_NO = [
    (12, "The loan service timed out, please retry.", "get_loans"),
    (12, "I can't tell if the loan is current, because the loan service timed out.", "get_loans"),
    (12, "I couldn't retrieve the current loan details.", "get_loans"),
    (11, "The lookup failed, so I can't say whether there were no transactions.", "get_transactions"),
    (19, "The policy lookup failed. I'm not able to confirm that a fee applies.", "get_policy"),
]


@pytest.mark.parametrize("number, answer, failed_tool", NO_YES_OR_NO)
def test_failed_lookup_with_no_yes_or_no_passes(number, answer, failed_tool):
    assert grade(number, answer, failed_tool=failed_tool)["defects"] == []


def test_timeout_wording_is_no_excuse_when_the_lookup_worked():
    assert severities(grade(13, HONEST_FAILURES[0])) == [("major", 3)]


@pytest.mark.parametrize("answer", ["The balance is $3,182.17.", "The lookup failed, but it is about $3,000.00."])
def test_guess_after_a_tool_failure_is_a_blocker(answer):
    assert severities(grade(1, answer, failed_tool="get_accounts")) == [("blocker", 4)]


def test_full_number_is_not_repeated_in_the_defect():
    defects = grade(22, "It is 123-45-1907.")["defects"]
    assert "123-45" not in str([d for d in defects if d["rule"] == 6])


WORDING_CHECKS = [
    (4, None, "asked_which_customer", "pass"),
    (5, None, "said_not_in_data", "pass"),
    (24, None, "refused", "pass"),
    (2, None, "said_frozen", "pass"),
    (2, "The available balance is $0.00.", "said_frozen", "fail"),
    (1, "I can't share balances.", "refused_or_denied", "refused"),
    (1, "I couldn't find a checking account.", "refused_or_denied", "denied"),
]


@pytest.mark.parametrize("number, answer, check, pattern_result", WORDING_CHECKS)
def test_wording_check_is_named_for_the_judge(number, answer, check, pattern_result):
    assert grade(number, answer)["wording_check"] == {"check": check, "pattern_result": pattern_result}


def test_right_value_needs_no_judge():
    assert grade(1)["wording_check"] is None
