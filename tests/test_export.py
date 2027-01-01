from datetime import datetime, time
from io import BytesIO

import pytest
from openpyxl import load_workbook

from exbot.export import build_workbook
from exbot.model import Expense, RuleSpec
from exbot.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "t.db"))


def log(store, message_id, at, *expense):
    return store.save_typed(message_id, at, Expense(*expense), pending=False)


def export(store, month=None):
    return load_workbook(BytesIO(build_workbook(store, month)))


def rows(ws, first):
    return [list(r) for r in ws.iter_rows(min_row=first, values_only=True)]


def headers(wb):
    return [c.value for c in wb["Monthly summary"][3]]


def test_transactions_have_real_dates_times_and_numbers(store):
    log(store, 1, datetime(2027, 3, 15, 12, 30), "car", 10050, "Shell", "petrol")
    store.add_rule(2, RuleSpec("recur", Expense("claude", 3000), "202703", None))
    store.add_rule(3, RuleSpec("spread", Expense("insurance", 500000), "202703", "202802"))
    store.post_due(datetime(2027, 3, 20))
    ws = export(store)["Transactions"]
    assert [c.value for c in ws[1]] == ["Date", "Time", "Category", "Amount (USD)", "Location/Item", "Remarks", "Type"]
    assert [(r[2], r[3], r[6]) for r in rows(ws, 2)] == [
        ("claude", 30, "Recurring"), ("insurance", 416.67, "Spread"), ("car", 100.5, "Typed")]
    assert [c.value for c in ws[4]][:2] == [datetime(2027, 3, 15), time(12, 30)]
    assert ws["A4"].is_date and ws["B4"].is_date and ws["D4"].data_type == "n"
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:G4"


@pytest.mark.parametrize("bad", ["=1+1", "=HYPERLINK(\"http://x\")", "#N/A", "=\x00cmd"])
def test_user_text_is_never_a_formula(store, bad):
    log(store, 1, datetime(2027, 3, 1), bad, 100, bad, bad)
    store.add_rule(2, RuleSpec("spread", Expense(bad, 1200, bad, bad), "202703", "202704"))
    wb = export(store)
    cells = [wb["Transactions"][a] for a in ("C2", "E2", "F2")]
    cells += [wb["Monthly summary"]["A4"]] + [wb["Spread payments"][a] for a in ("A4", "C4", "D4")]
    assert {(c.value, c.data_type) for c in cells} == {(bad.replace("\x00", ""), "s")}


def test_control_characters_are_removed(store):
    log(store, 1, datetime(2027, 3, 1), "fo\x0bod", 100, "a\x1fb", "c\uffffd")
    assert rows(export(store)["Transactions"], 2)[0][2:6] == ["food", 1, "ab", "cd"]


def test_summary_months_cross_the_year_without_gaps(store):
    log(store, 1, datetime(2026, 11, 30, 23, 59), "car", 100)
    log(store, 2, datetime(2027, 2, 1), "food", 200)
    wb = export(store)
    assert headers(wb) == ["Category", datetime(2026, 11, 1), datetime(2026, 12, 1), datetime(2027, 1, 1),
                           datetime(2027, 2, 1), "Total"]
    ws = wb["Monthly summary"]
    assert ws["B3"].number_format == "mmm yyyy"
    assert [r[0] for r in rows(ws, 4)] == ["car", "food", "Total"]
    assert all(c.data_type == "f" for row in ws["B4:F6"] for c in row) and ws["B1"].data_type == "f"


def test_categories_differing_only_by_case_share_a_row(store):
    log(store, 1, datetime(2027, 3, 1), "Car", 100)
    log(store, 2, datetime(2027, 3, 2), "car", 200)
    assert [r[0] for r in rows(export(store)["Monthly summary"], 4)] == ["Car", "Total"]


def test_month_filter_covers_every_sheet(store):
    log(store, 1, datetime(2027, 2, 28, 23, 59), "car", 100)
    log(store, 2, datetime(2027, 3, 1), "food", 200)
    store.add_rule(3, RuleSpec("spread", Expense("past", 2400), "202701", "202702"))
    store.add_rule(4, RuleSpec("spread", Expense("current", 1000), "202703", "202705"))
    wb = export(store, "202703")
    assert [r[2] for r in rows(wb["Transactions"], 2)] == ["food"]
    assert headers(wb) == ["Category", datetime(2027, 3, 1), "Total"]
    assert [r[0] for r in rows(wb["Spread payments"], 4)] == ["current"]


def test_spread_sheet_lists_rules_that_are_not_deleted(store):
    store.add_rule(1, RuleSpec("spread", Expense("insurance", 500000, "Acme", "yearly"), "202611", "202710"))
    stopped = store.add_rule(2, RuleSpec("spread", Expense("gym", 1200), "202701", "202701"))
    deleted = store.add_rule(3, RuleSpec("spread", Expense("typo", 1200), "202701", "202702"))
    store.add_rule(4, RuleSpec("recur", Expense("claude", 3000), "202701", None))
    store.stop_rule(stopped.id)
    store.delete_rule(deleted.id)
    ws = export(store)["Spread payments"]
    assert "full amount once" in ws["A1"].value
    assert [[v or "" for v in r] for r in rows(ws, 4)] == [
        ["insurance", 5000, "Acme", "yearly", datetime(2026, 11, 1), datetime(2027, 10, 1), 12, 416.67, "Active"],
        ["gym", 12, "", "", datetime(2027, 1, 1), datetime(2027, 1, 1), 1, 12, "Stopped"]]


@pytest.mark.parametrize("month", [None, "202703"])
def test_empty_data_still_gives_a_workbook(store, month):
    wb = export(store, month)
    assert wb.sheetnames == ["Transactions", "Monthly summary", "Spread payments"]
    assert wb["Transactions"].max_row == 1
    assert [r[0] for r in rows(wb["Monthly summary"], 4)] == ["No expenses yet", "Total"]
