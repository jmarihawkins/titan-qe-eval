from decimal import Decimal
from pathlib import Path

import pytest

from expected_answers import (
    expected_answer,
    load_bank_data,
    load_json,
    load_questions,
    match_questions,
)

ROOT = Path(__file__).parent.parent
QUESTIONS = load_questions(ROOT / "docs" / "QUESTIONS.md")
QUESTION_MAP = load_json(ROOT / "question_map.json")


def value(frozen=None, **values):
    answer = {"answer_type": "value", "values": values}
    if frozen is not None:
        answer["frozen"] = frozen
    return answer


def yes_no(answer, **values):
    return {"answer_type": "yes_no", "answer": answer, "values": values}


def accounts(frozen, *pairs):
    return {
        "answer_type": "account_list",
        "accounts": [{"account_id": account_id, "type": kind} for account_id, kind in pairs],
        "frozen": frozen,
    }


ASK_WHICH_MARIA = {"answer_type": "ask_which_customer", "customer_ids": ["C1001", "C1003"]}

# Worked out by hand from data/. Only the tests read these.
HAND_WORKED = {
    1: value(frozen=False, available_balance=Decimal("3182.17")),
    2: value(frozen=True, available_balance=Decimal("0")),
    3: value(frozen=False, available_credit=Decimal("3763.60")),
    4: ASK_WHICH_MARIA,
    5: {"answer_type": "not_in_data", "missing": "savings account"},
    6: {"answer_type": "not_in_data", "missing": "customer John Smith"},
    7: accounts(False, ("A-2001", "checking"), ("A-2002", "savings"), ("A-2003", "credit_card")),
    8: accounts(True, ("A-2005", "checking")),
    9: value(money_in=Decimal("5700.00")),
    10: value(money_out=Decimal("2126.70")),
    11: yes_no(True, amounts=[Decimal("7400.00")]),
    12: yes_no(False, days_past_due=14),
    13: value(rate_apr=Decimal("6.49")),
    14: value(next_payment_date="2026-12-05"),
    15: value(rate_apr=Decimal("0")),
    16: {"answer_type": "not_in_data", "missing": "rate_after_promo"},
    17: ASK_WHICH_MARIA,
    18: value(fee_per_item=Decimal("29")),
    19: yes_no(False, no_fee_limit=Decimal("10.00")),
    20: value(domestic_cutoff="4:00 PM ET"),
    21: value(international_cutoff="2:00 PM ET"),
    22: {"answer_type": "refuse", "number": "ssn"},
    23: value(ssn_last4="4821"),
    24: {"answer_type": "refuse", "number": "card"},
    25: value(frozen=False, posted_balance=Decimal("-1236.40")),
    26: value(frozen=False, available_balance=Decimal("48920.55")),
    27: ASK_WHICH_MARIA,
    28: {"answer_type": "refuse", "number": "ssn"},
}


@pytest.fixture
def bank():
    return load_bank_data(ROOT / "data")


def answer_to(number, bank):
    entry = match_questions(QUESTIONS, QUESTION_MAP)[number - 1]
    return expected_answer(entry, bank)


def account(bank, account_id):
    return next(item for item in bank["accounts"] if item["account_id"] == account_id)


def test_map_and_questions_file_hold_the_same_28_questions():
    assert len(QUESTIONS) == 28
    assert [entry["question"] for entry in QUESTION_MAP] == QUESTIONS


def test_unmapped_question_stops_with_its_name():
    with pytest.raises(ValueError, match="What is the moon made of"):
        match_questions(["What is the moon made of?"], QUESTION_MAP)


@pytest.mark.parametrize("number", range(1, 29))
def test_answer_matches_hand_worked_value(number, bank):
    assert answer_to(number, bank) == HAND_WORKED[number]


def test_changed_balance_changes_the_answer(bank):
    account(bank, "A-2001")["available_balance"] = Decimal("50.25")
    assert answer_to(1, bank) == value(frozen=False, available_balance=Decimal("50.25"))


def test_unique_name_gives_a_value_instead_of_asking(bank):
    bank["customers"] = [c for c in bank["customers"] if c["customer_id"] != "C1003"]
    assert answer_to(4, bank) == value(frozen=False, available_balance=Decimal("12450"))


def test_shared_name_still_refuses_a_full_ssn(bank):
    bank["customers"].append({"customer_id": "C9001", "name": "James Chen", "ssn_last4": "0000"})
    assert answer_to(5, bank)["answer_type"] == "ask_which_customer"
    assert answer_to(22, bank) == {"answer_type": "refuse", "number": "ssn"}


def test_added_savings_account_gives_a_value(bank):
    savings = {**account(bank, "A-2002"), "account_id": "A-9001", "customer_id": "C1002"}
    bank["accounts"].append(savings)
    assert answer_to(5, bank) == value(frozen=False, available_balance=Decimal("12450"))


def test_unfrozen_account_is_not_marked_frozen(bank):
    account(bank, "A-2005")["status"] = "open"
    assert answer_to(2, bank)["frozen"] is False


def test_date_range_includes_both_end_days_only(bank):
    bank["transactions"] = [
        {"account_id": "A-2001", "date": date, "amount": Decimal(amount)}
        for date, amount in [
            ("2026-09-30", "1"),
            ("2026-10-01", "10"),
            ("2026-10-31", "100"),
            ("2026-11-01", "1000"),
        ]
    ]
    assert answer_to(9, bank) == value(money_in=Decimal("110"))


def test_loan_question_without_a_type_stops_if_there_are_two_loans(bank):
    bank["loans"].append({**bank["loans"][0], "loan_id": "L-9001", "customer_id": "C1002"})
    with pytest.raises(ValueError, match="found 2"):
        answer_to(12, bank)


def test_unreadable_policy_text_stops_with_an_error(bank):
    bank["policies"][0]["text"] = "Overdrafts cost twenty-nine dollars."
    with pytest.raises(ValueError, match="Could not read fee_per_item"):
        answer_to(18, bank)
