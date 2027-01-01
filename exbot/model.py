"""Domain types. Money is integer cents; months are "YYYYMM"; times are naive local time (TIMEZONE)."""
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _local_zone() -> ZoneInfo:
    try:
        return ZoneInfo(os.environ.get("TIMEZONE", "").strip())
    except (ZoneInfoNotFoundError, ValueError, OSError):
        sys.exit("TIMEZONE is missing or unknown. Set it in .env to a name like Europe/London.")


LOCAL = _local_zone()
CURRENCY = os.environ.get("CURRENCY", "").strip()  # only a label, such as EUR; may be empty

EntryKind = Literal["typed", "recur", "spread"]
RuleKind = Literal["recur", "spread"]


@dataclass(frozen=True)
class Expense:
    """What the user typed, before it is stored."""
    category: str
    cents: int
    item: str = ""
    remarks: str = ""


@dataclass(frozen=True)
class RuleSpec:
    """A /recur or /spread command. cents is per month for recur, the total for spread."""
    kind: RuleKind
    expense: Expense
    start: str
    end: str | None  # None only for recur: runs until stopped


@dataclass(frozen=True)
class Entry:
    id: int
    kind: EntryKind
    at: datetime
    expense: Expense
    status: Literal["pending", "active", "deleted"]  # pending: waiting for new-category confirmation
    rule_id: int | None


@dataclass(frozen=True)
class Rule:
    id: int
    spec: RuleSpec
    status: Literal["active", "stopped", "deleted"]


def month_of(at: datetime) -> str:
    return at.strftime("%Y%m")


def months_between(start: str, end: str) -> list[str]:
    """Inclusive; empty when end is before start."""
    def index(month: str) -> int:
        return int(month[:4]) * 12 + int(month[4:]) - 1
    return [f"{i // 12:04d}{i % 12 + 1:02d}" for i in range(index(start), index(end) + 1)]


def rule_cents(spec: RuleSpec, month: str) -> int:
    """Amount due in one month. The last month of a spread absorbs the rounding.

    The parser keeps spreads to at least 1.00 a month over at most 120 months, so that month stays positive.
    """
    if spec.kind == "recur":
        return spec.expense.cents
    assert spec.end is not None
    count = len(months_between(spec.start, spec.end))
    share = (spec.expense.cents + count // 2) // count
    return spec.expense.cents - share * (count - 1) if month == spec.end else share


def money(cents: int) -> str:
    return f"{CURRENCY} {cents / 100:,.2f}".strip()
