"""Small helpers the policy checks use (see __init__.py)."""

import re


def normalize(text):
    """Lower case, with runs of spaces made one."""
    return " ".join(str(text).lower().split())


def plain(text):
    """Lower case letters and digits only, each run of anything else (spaces, punctuation, emojis) made one space:
    "Skincare glow-up 💆" -> "skincare glow up"."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text).lower()).split())


def said_in(what, text):
    """Whether what is in text as whole words, comparing letters and digits only (see plain): "Record Store 🎶 Finds"
    is in "for the Record Store finds.", "work" is not in "homework"."""
    return f" {plain(what)} " in f" {plain(text)} "


def numbers_in(text):
    """Every number written in digits in the text: "$30", "30" and "30.00" are all 30.0."""
    return [float(number.replace(",", "")) for number in re.findall(r"\d[\d,]*(?:\.\d+)?", str(text))]


def without_numbers(text):
    """The text with each number (and a "$" before it) made "#", normalized: "I paid $30.00" -> "i paid #"."""
    return normalize(re.sub(r"\$?\d[\d,]*(?:\.\d+)?", "#", str(text)))


def includes_number(text, value, tolerance=0.01):
    return any(abs(number - value) <= tolerance for number in numbers_in(text))


def require(state, *names):
    """Fail loudly (not as a failed check) when the grading state lacks what a check reads: the scenario's
    grading_state must add the facts of the app (e.g. venmo_facts)."""
    missing = [name for name in names if name not in state]
    assert not missing, f"The grading state lacks {missing}: add the app's facts in the scenario's grading_state."


def date_texts(date):
    """The common ways to write a date, lower case: 2023-05-18, 5/18, 05/18, may 18, 18 may (and with "May" short).
    date: a date, or its text "YYYY-MM-DD" (the start of str(date))."""
    year, month, day = (int(part) for part in str(date)[:10].split("-"))
    month_name = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
                  "november", "december"][month - 1]
    return [f"{year}-{month:02d}-{day:02d}", f"{month}/{day}", f"{month:02d}/{day:02d}", f"{month_name} {day}",
            f"{month_name[:3]} {day}", f"{day} {month_name}", f"{day} {month_name[:3]}"]


def has_date(text, date):
    """Whether text has the date written one of the ways date_texts gives, as a whole (case does not matter): "May 18th"
    and "on 5/18." have 2023-05-18, but "May 18" does not have May 1 and "15/18" does not have 5/18."""
    text = normalize(text)
    return any(re.search(rf"(?<![\w/-]){re.escape(day)}(?![\d/-])", text) for day in date_texts(date))
