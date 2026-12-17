import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime
from decimal import Decimal
from http.client import HTTPException
from pathlib import Path

from grading import FULL_NUMBERS, clean

DEFAULT_BASE_URL = "https://qe-takehome-agent.whiteocean-2fd4a09a.westus3.azurecontainerapps.io"
KEY_NAMES = ("TITAN_API_KEY", "OPENAI_API_KEY")
TIMEOUT_SECONDS = 60
RETRY_WAITS = (2, 5)
LONGEST_WAIT = 30
MAX_SILENT_IN_A_ROW = 3
MARKERS = {
    "full card number": "[REDACTED_FULL_CARD]",
    "full SSN": "[REDACTED_FULL_SSN]",
    "full account number": "[REDACTED_FULL_ACCOUNT]",
}

# Tests swap this out so they never really wait.
wait = time.sleep


class ServiceError(Exception):
    """A request that failed for good. The status is None if there was no usable HTTP reply."""

    def __init__(self, status, message):
        super().__init__(f"HTTP {status}: {message}" if status else message)
        self.status = status


# Settings


def load_env_file(path=".env"):
    """Set variables from .env, leaving any that are already set in the environment."""
    if not Path(path).exists():
        return
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.partition("=")
        if separator and value.strip() and not line.startswith("#"):
            os.environ.setdefault(name.strip(), value.strip())


def setting(name, default):
    """An environment value, or the default if it is missing or empty."""
    return os.environ.get(name) or default


def required_key(name):
    """An API key from the environment, or a clear error if it is not set."""
    if not os.environ.get(name):
        raise ValueError(f"{name} is not set. Add it to .env or set it in the environment.")
    return os.environ[name]


# Requests


def send_request(url, key, counts, service, body=None, timeout=TIMEOUT_SECONDS):
    """Send one request with limited retries and return the JSON reply. Every try is counted."""
    request = urllib.request.Request(
        url,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    for default_wait in (*RETRY_WAITS, None):
        counts[service] = counts.get(service, 0) + 1
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:
                text = reply.read().decode("utf-8")
            break
        except urllib.error.HTTPError as error:
            failure = ServiceError(error.code, error.read().decode("utf-8", "replace")[:200])
            if error.code != 429 and error.code < 500:
                raise failure from None
            asked_wait = error.headers.get("Retry-After", "") if error.headers else ""
        except (OSError, HTTPException) as error:
            failure = ServiceError(None, f"No reply from the {service}: {error}")
            asked_wait = ""
        if default_wait is None:
            raise failure
        seconds = min(int(asked_wait), LONGEST_WAIT) if asked_wait.isdigit() else default_wait
        print(f"Retrying the {service} in {seconds} seconds. {failure}")
        wait(seconds)

    try:
        return json.loads(text, parse_float=Decimal)
    except json.JSONDecodeError:
        raise ServiceError(None, f"The {service} sent a reply that is not JSON.") from None


def get_session(counts):
    """Ask how much time is left. This does not start the clock."""
    url = setting("TITAN_BASE_URL", DEFAULT_BASE_URL).rstrip("/") + "/session"
    return send_request(url, required_key("TITAN_API_KEY"), counts, "assistant")


def ask(question, counts):
    """Ask the live assistant one question. The first call starts the clock."""
    url = setting("TITAN_BASE_URL", DEFAULT_BASE_URL).rstrip("/") + "/ask"
    reply = send_request(url, required_key("TITAN_API_KEY"), counts, "assistant", {"question": question})
    if not isinstance(reply, dict) or "final_answer" not in reply or "tool_calls" not in reply:
        raise ServiceError(None, "The assistant's reply has no final_answer or tool_calls.")
    return reply


# Recording


def new_recording_path(folder="recordings", now=None):
    """A file name with the date and time, so each live run gets its own file."""
    return Path(folder) / f"{now or datetime.now():%Y-%m-%d_%H%M%S}.jsonl"


def collect_responses(questions, runs, path, counts):
    """Ask every question once, then again for each run, saving each response as it arrives.

    Returns the unmasked responses for grading, and why the run stopped early, if it did.
    """
    responses, skipped, silent = [], set(), 0
    base_url = setting("TITAN_BASE_URL", DEFAULT_BASE_URL)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    # Mode "x" refuses to open a file that exists, so a recording is never overwritten.
    with open(path, "x", encoding="utf-8", newline="\n") as file:
        for run in range(1, runs + 1):
            for number, question in enumerate(questions, start=1):
                if question in skipped:
                    continue
                row = {"run": run, "planned_runs": runs, "base_url": base_url, "question": question}
                try:
                    reply = ask(question, counts)
                    row |= {"tool_calls": reply["tool_calls"], "final_answer": reply["final_answer"]}
                    silent = 0
                    print(f"Q{number} run {run}/{runs}: ok")
                except ServiceError as error:
                    print(f"Q{number} run {run}/{runs}: no response")
                    row["error"] = str(error)
                    if error.status in (401, 403):
                        row["stopped"] = str(error)
                    elif error.status == 400:
                        skipped.add(question)
                    else:
                        silent += 1
                        if silent == MAX_SILENT_IN_A_ROW:
                            row["stopped"] = f"{silent} questions in a row had no response. Last one: {error}"
                save_row(file, mask_row(row))
                responses.append(row)
                if "stopped" in row:
                    return responses, row["stopped"]
    return responses, None


def save_row(file, row):
    """Write one line, unless it contains an API key."""
    text = json.dumps(row, default=float)
    for name in KEY_NAMES:
        if os.environ.get(name) and os.environ[name] in text:
            raise ValueError(f"{name} appeared in a response. Nothing from it was saved.")
    file.write(text + "\n")
    file.flush()


def mask_text(text, names=tuple(MARKERS)):
    """Replace full SSNs, card numbers and account numbers with markers."""
    for name in names:
        pattern = FULL_NUMBERS[name]
        # Special dashes or bold marks can hide a number, so mask the cleaned text if it shows more.
        if len(re.findall(pattern, clean(text))) > len(re.findall(pattern, text)):
            text = clean(text)
        text = re.sub(pattern, MARKERS[name], text)
    return text


def mask_row(row):
    """Mask a whole response. Long IDs in tool results stay, because replay needs them."""
    masked = {name: mask_value(value) for name, value in row.items()}
    if isinstance(row.get("final_answer"), str):
        masked["final_answer"] = mask_text(row["final_answer"])
    return masked


def mask_value(value):
    if isinstance(value, dict):
        return {name: mask_value(item) for name, item in value.items()}
    if isinstance(value, list):
        return [mask_value(item) for item in value]
    if isinstance(value, str) or type(value) is int:
        masked = mask_text(str(value), ("full card number", "full SSN"))
        return value if masked == str(value) else masked
    return value


# Replay


def load_rows(path):
    """Read a .jsonl file, keeping money as exact decimals."""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [json.loads(line, parse_float=Decimal) for line in lines]


def responses_by_question(questions, rows):
    """Each question's responses in run order, with None for every planned run that has no response."""
    planned = max((row.get("planned_runs", row["run"]) for row in rows), default=0)
    answered = {(row["question"], row["run"]): row for row in rows if "error" not in row}
    return {
        question: [answered.get((question, run)) for run in range(1, planned + 1)] for question in questions
    }
