"""Turns message text into domain types. ParseError messages are shown to the user as they are."""
import re
from decimal import Decimal

from .model import Expense, RuleKind, RuleSpec, money, months_between

EXPENSE_HELP = "Send: category, amount, item, remarks\nExample: car, 100, shell, petrol"
RULE_HELP = {
    "recur": "Send: /recur category, amount, item, remarks, start month, end month\n"
             "Example: /recur claude, 30, -, -, 202701, 202712\n"
             "Leave out the end month to keep it going.",
    "spread": "Send: /spread category, total, item, remarks, start month, end month\n"
              "Example: /spread insurance, 5000, -, -, 202701, 202712",
}
MAX_DOLLARS = 10_000_000
MAX_MONTHS = 120
MAX_CATEGORY = 40

# The atomic group (?>...) stops "1,828 shell" from being re-read as amount 1 and item "828 shell".
AMOUNT = re.compile(r"\s*(?:[A-Z]{0,2}\$\s*)?((?>[0-9]{1,3}(?:,[0-9]{3})+(?![0-9])|[0-9]+)(?:\.[0-9]+)?)\s*(?:,|$)",
                    re.IGNORECASE)
MONTH = re.compile(r"20[0-9]{2}(?:0[1-9]|1[0-2])")
# Digits that were probably meant as a month, so that a typo is an error and not a remark.
MONTH_ATTEMPT = re.compile(r"[0-9]{5,7}|[0-9]{4}\s*[-/]\s*[0-9]{1,2}")


class ParseError(ValueError):
    pass


def _blank(text: str) -> str:
    text = text.strip()
    return "" if text == "-" else text


def _head(text: str, usage: str) -> tuple[str, int, str]:
    """Category, cents, and everything after the amount."""
    if "\n" in text.strip():
        raise ParseError(f"Please send one entry per message, on one line.\n\n{usage}")
    category, comma, rest = text.partition(",")
    category = " ".join(_blank(category).split())
    if not comma or not category:
        raise ParseError(f"I need at least a category and an amount.\n\n{usage}")
    if len(category) > MAX_CATEGORY:
        raise ParseError(f"That category is too long. Keep it to {MAX_CATEGORY} characters.")
    match = AMOUNT.match(rest)
    if not match:
        raise ParseError("I couldn't read the amount. Use a number like 1828, 1,828 or 12.50, "
                         f"followed by a comma.\n\n{usage}")
    amount = Decimal(match[1].replace(",", ""))
    if amount <= 0:
        raise ParseError("The amount must be more than zero.")
    if amount > MAX_DOLLARS:
        raise ParseError(f"That amount is too large. The most I accept is {money(MAX_DOLLARS * 100)}.")
    if len(match[1].partition(".")[2]) > 2:
        raise ParseError("The amount can have at most 2 decimals.")
    return category, int(amount * 100), rest[match.end():]


def parse_expense(text: str) -> Expense:
    category, cents, rest = _head(text, EXPENSE_HELP)
    item, _, remarks = rest.partition(",")
    return Expense(category, cents, _blank(item), _blank(remarks))


def parse_month(text: str) -> str:
    text = text.strip()
    if not MONTH.fullmatch(text):
        raise ParseError(f'"{text[:20]}" is not a month. Write it as year and month, like 202701.')
    return text


def parse_rule(kind: RuleKind, args: str, this_month: str) -> RuleSpec:
    usage = RULE_HELP[kind]
    category, cents, rest = _head(args, usage)
    fields = rest.split(",")
    if len(fields) > 1 and not _blank(fields[-1]):
        fields.pop()  # a "-" end month, or a trailing comma
    last = fields.pop().strip()
    if not MONTH_ATTEMPT.fullmatch(last):
        raise ParseError(f"Put the start month{' and end month' if kind == 'spread' else ''} last, "
                         f"like 202701.\n\n{usage}")
    start, end = last, None
    if fields and MONTH_ATTEMPT.fullmatch(fields[-1].strip()):
        start, end = fields.pop(), parse_month(last)
    elif kind == "spread":
        raise ParseError(f"A spread needs a start month and an end month.\n\n{usage}")
    start = parse_month(start)

    if len(months_between(start, this_month)) > MAX_MONTHS + 1:
        raise ParseError(f"The start month can be at most {MAX_MONTHS} months ago.")
    if end is not None:
        count = len(months_between(start, end))
        if count == 0:
            raise ParseError("The end month is before the start month.")
        if count > MAX_MONTHS:
            raise ParseError(f"That is {count} months. The most I accept is {MAX_MONTHS}.")
        if kind == "spread" and cents < count * 100:
            raise ParseError(f"Spread over {count} months, that is less than {money(100)} a month.")
    item, remarks = (fields + [""])[0], ",".join(fields[1:])
    return RuleSpec(kind, Expense(category, cents, _blank(item), _blank(remarks)), start, end)
