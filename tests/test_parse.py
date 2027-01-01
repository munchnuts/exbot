import pytest

from exbot.model import Expense, RuleSpec
from exbot.parse import ParseError, parse_expense, parse_month, parse_rule


@pytest.mark.parametrize("text, expected", [
    ("car, 100, shell, petrol", Expense("car", 10000, "shell", "petrol")),
    ("car,1,828,shell", Expense("car", 182800, "shell")),
    ("car, 100, 711, snacks", Expense("car", 10000, "711", "snacks")),
    ("car, 1828", Expense("car", 182800)),
    ("car, 1,828.50", Expense("car", 182850)),
    ("car, 1,234,567", Expense("car", 123456700)),
    ("food,12.5", Expense("food", 1250)),
    ("food, 0.29", Expense("food", 29)),
    ("food, $5", Expense("food", 500)),
    ("food, A$ 1,000, x", Expense("food", 100000, "x")),
    ("  eating   out , 5 , - , - ", Expense("eating out", 500)),
    ("food, 5, , late, with, friends", Expense("food", 500, "", "late, with, friends")),
    ("car,100,50", Expense("car", 10000, "50")),
])
def test_expense(text, expected):
    assert parse_expense(text) == expected


@pytest.mark.parametrize("text", [
    "", "hello", "car", "car,", ", 5", "-, 5", "car, abc", "car, 0", "car, 0.00", "car, -5", "car, 1.234",
    "car, 1,828.505", "car, 5.", "car, 5 dollars", "car, 1,828 shell", "car, 10000001", "car, " + "9" * 3000,
    "x" * 41 + ", 5", "car, 5, shell\nfood, 6",
])
def test_bad_expense(text):
    with pytest.raises(ParseError):
        parse_expense(text)


@pytest.mark.parametrize("kind, args, expected", [
    ("recur", "claude, 30, -, -, 202701, 202712", RuleSpec("recur", Expense("claude", 3000), "202701", "202712")),
    ("recur", "claude, 30, -, -, 202701", RuleSpec("recur", Expense("claude", 3000), "202701", None)),
    ("recur", "claude, 30, -, -, 202701, -", RuleSpec("recur", Expense("claude", 3000), "202701", None)),
    ("recur", "claude, 30, -, -, 202701, 202712,", RuleSpec("recur", Expense("claude", 3000), "202701", "202712")),
    ("recur", "claude, 30, 202701", RuleSpec("recur", Expense("claude", 3000), "202701", None)),
    ("spread", "insurance, 5,000, acme, life, and health, 202701, 202712",
     RuleSpec("spread", Expense("insurance", 500000, "acme", "life, and health"), "202701", "202712")),
    ("spread", "x, 12, -, -, 202701, 202712", RuleSpec("spread", Expense("x", 1200), "202701", "202712")),
    ("recur", "x, 1, -, -, 201703, 202702", RuleSpec("recur", Expense("x", 100), "201703", "202702")),
])
def test_rule(kind, args, expected):
    assert parse_rule(kind, args, "202703") == expected


@pytest.mark.parametrize("kind, args", [
    ("recur", ""),
    ("recur", "claude, 30"),
    ("recur", "claude, 30, -, -"),
    ("recur", "claude, 30, -, -, 202713"),
    ("recur", "claude, 30, -, -, 202700, 202712"),
    ("recur", "claude, 30, -, -, 2027-01, 202712"),
    ("recur", "claude, 30, -, -, 202702, 202701"),
    ("recur", "claude, 30, -, -, 202701, 203701"),
    ("recur", "claude, 30, -, -, 201702"),
    ("spread", "insurance, 5000, -, -, 202701"),
    ("spread", "insurance, 5000, -, -, 202701, -"),
    ("spread", "insurance, 11.99, -, -, 202701, 202712"),
])
def test_bad_rule(kind, args):
    with pytest.raises(ParseError):
        parse_rule(kind, args, "202703")


def test_month():
    assert parse_month(" 202701 ") == "202701"
    for bad in ["", "2027", "202713", "202700", "january", "2027011"]:
        with pytest.raises(ParseError):
            parse_month(bad)
