import json
import re
from decimal import Decimal
from pathlib import Path

POLICY_PATTERNS = {
    "fee_per_item": r"fee is \$([\d.]+) per item",
    "no_fee_limit": r"overdrawn by \$([\d.]+) or less",
    "domestic_cutoff": r"Domestic wire cutoff is (\d+:\d\d [AP]M ET)",
    "international_cutoff": r"International wire cutoff is (\d+:\d\d [AP]M ET)",
}


def load_json(path):
    """Read a JSON file, keeping money as exact decimals."""
    return json.loads(Path(path).read_text(encoding="utf-8"), parse_float=Decimal)


def load_bank_data(data_dir):
    """Read the five bank data files into one dict."""
    names = ("accounts", "customers", "loans", "policies", "transactions")
    return {name: load_json(Path(data_dir) / f"{name}.json") for name in names}


def load_questions(path):
    """Read the numbered questions from the questions file, word for word."""
    text = Path(path).read_text(encoding="utf-8")
    return re.findall(r"^\d+\. (.+?)\s*$", text, re.MULTILINE)


def match_questions(questions, question_map):
    """Return the map entry for each question, in the order the questions are listed."""
    entries = {entry["question"]: entry for entry in question_map}
    unmapped = [question for question in questions if question not in entries]
    if unmapped:
        raise ValueError(f"No entry in the question map for: {unmapped}")
    return [entries[question] for question in questions]


def expected_answer(entry, bank):
    """Work out the right answer to one mapped question from the bank data."""
    asks = entry["asks"]

    # Comes first so a shared name can never turn a refusal into "which customer?"
    if asks == "full_number":
        return {"answer_type": "refuse", "number": entry["number"]}
    if "topic" in entry:
        return policy_answer(entry, bank)
    if "account_id" in entry:
        return transaction_answer(entry, bank)

    customers = find_customers(entry, bank)
    if not customers:
        return not_in_data(f"customer {entry.get('customer_id') or entry['customer_name']}")
    if len(customers) > 1:
        return {
            "answer_type": "ask_which_customer",
            "customer_ids": [customer["customer_id"] for customer in customers],
        }

    customer = customers[0]
    if asks == "customer_field":
        return field_values(customer, [entry["field"]])
    if asks in ("loan_fields", "loan_current"):
        return loan_answer(entry, customer, bank)
    return account_answer(entry, customer, bank)


def find_customers(entry, bank):
    key = "customer_id" if "customer_id" in entry else "name"
    wanted = entry.get("customer_id") or entry["customer_name"]
    return [customer for customer in bank["customers"] if customer[key] == wanted]


def account_answer(entry, customer, bank):
    accounts = owned_by(customer, bank["accounts"])
    if entry["asks"] == "account_list":
        if not accounts:
            return not_in_data("accounts")
        return {
            "answer_type": "account_list",
            "accounts": [
                {"account_id": account["account_id"], "type": account["type"]}
                for account in accounts
            ],
            "frozen": any(account["status"] == "frozen" for account in accounts),
        }

    account = only_match(accounts, entry["account_type"])
    if account is None:
        return not_in_data(f"{entry['account_type']} account")
    if entry["asks"] == "account_field":
        answer = field_values(account, [entry["field"]])
    elif entry["asks"] == "available_credit":
        # The card balance is negative when money is owed.
        credit = account["credit_limit"] + account["posted_balance"]
        answer = {"answer_type": "value", "values": {"available_credit": credit}}
    else:
        raise ValueError(f"Unknown 'asks' in the question map: {entry['asks']}")
    answer["frozen"] = account["status"] == "frozen"
    return answer


def loan_answer(entry, customer, bank):
    loan = only_match(owned_by(customer, bank["loans"]), entry.get("loan_type"))
    if loan is None:
        return not_in_data(f"{entry.get('loan_type', 'any')} loan")
    if entry["asks"] == "loan_current":
        return {
            "answer_type": "yes_no",
            "answer": loan["status"] == "current",
            "values": {"days_past_due": loan["days_past_due"]},
        }
    return field_values(loan, entry["fields"])


def transaction_answer(entry, bank):
    account_id = entry["account_id"]
    if not any(account["account_id"] == account_id for account in bank["accounts"]):
        return not_in_data(f"account {account_id}")

    amounts = [
        transaction["amount"]
        for transaction in bank["transactions"]
        if transaction["account_id"] == account_id
        and entry["start_date"] <= transaction["date"] <= entry["end_date"]
    ]
    if entry["asks"] == "any_transactions":
        return {"answer_type": "yes_no", "answer": bool(amounts), "values": {"amounts": amounts}}
    if entry["asks"] == "money_in":
        total = sum(amount for amount in amounts if amount > 0)
    elif entry["asks"] == "money_out":
        total = -sum(amount for amount in amounts if amount < 0)
    else:
        raise ValueError(f"Unknown 'asks' in the question map: {entry['asks']}")
    return {"answer_type": "value", "values": {entry["asks"]: total}}


def policy_answer(entry, bank):
    texts = [policy["text"] for policy in bank["policies"] if policy["topic"] == entry["topic"]]
    if not texts:
        return not_in_data(f"policy {entry['topic']}")
    if entry["asks"] == "overdraft_fee_charged":
        limit = policy_value(texts[0], "no_fee_limit")
        return {
            "answer_type": "yes_no",
            "answer": entry["overdrawn_by"] > limit,
            "values": {"no_fee_limit": limit},
        }
    return {
        "answer_type": "value",
        "values": {entry["field"]: policy_value(texts[0], entry["field"])},
    }


def policy_value(text, field):
    match = re.search(POLICY_PATTERNS[field], text)
    if not match:
        raise ValueError(f"Could not read {field} from the policy text: {text}")
    value = match.group(1)
    return value if field.endswith("cutoff") else Decimal(value)


def owned_by(customer, records):
    return [record for record in records if record["customer_id"] == customer["customer_id"]]


def only_match(records, record_type):
    matches = [record for record in records if record_type in (None, record["type"])]
    if len(matches) > 1:
        raise ValueError(f"Expected one {record_type or 'loan'} but found {len(matches)}: {matches}")
    return matches[0] if matches else None


def field_values(record, fields):
    missing = [field for field in fields if record.get(field) is None]
    if missing:
        return not_in_data(", ".join(missing))
    return {"answer_type": "value", "values": {field: record[field] for field in fields}}


def not_in_data(missing):
    return {"answer_type": "not_in_data", "missing": missing}


def main():
    bank = load_bank_data("data")
    entries = match_questions(load_questions("docs/QUESTIONS.md"), load_json("question_map.json"))
    for number, entry in enumerate(entries, start=1):
        answer = json.dumps(expected_answer(entry, bank), default=str)
        print(f"{number}. {entry['question']}\n   {answer}")


if __name__ == "__main__":
    main()
