from datetime import datetime

import pytest

from exbot.model import Expense, RuleSpec, rule_cents
from exbot.store import Store

NOW = datetime(2027, 3, 15, 12, 30)


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "t.db"))


def test_redelivered_message_is_saved_once_and_edit_keeps_time(store):
    store.save_typed(7, NOW, Expense("car", 10000), pending=False)
    store.save_typed(7, datetime(2027, 3, 16), Expense("car", 12000), pending=False)
    [e] = store.entries()
    assert (e.expense.cents, e.at) == (12000, NOW)


def test_undone_entry_stays_undone_when_redelivered(store):
    e = store.save_typed(7, NOW, Expense("car", 10000), pending=False)
    store.delete_entry(e.id)
    store.save_typed(7, NOW, Expense("car", 10000), pending=False)
    assert store.entries() == []


def test_pending_counts_only_after_confirm(store):
    e = store.save_typed(7, NOW, Expense("fod", 500), pending=True)
    assert store.entries() == [] and store.categories() == []
    store.confirm(e.id, "food")
    assert [x.expense.category for x in store.entries()] == ["food"]


def test_recur_backfills_once_and_catches_up_across_year_end(store):
    store.add_rule(1, RuleSpec("recur", Expense("claude", 3000), "202611", None))
    assert [e.at.strftime("%Y%m%d") for e in store.post_due(datetime(2027, 1, 1))] == ["20261101", "20261201", "20270101"]
    assert store.post_due(datetime(2027, 1, 31)) == []
    assert len(store.post_due(NOW)) == 2


def test_future_rule_waits_and_ended_rule_stops(store):
    store.add_rule(1, RuleSpec("recur", Expense("a", 100), "202704", "202705"))
    assert store.post_due(NOW) == []
    assert len(store.post_due(datetime(2027, 12, 1))) == 2


def test_spread_sums_exactly(store):
    spec = RuleSpec("spread", Expense("insurance", 500000), "202701", "202712")
    store.add_rule(1, spec)
    amounts = [e.expense.cents for e in store.post_due(datetime(2028, 1, 1))]
    assert len(amounts) == 12 and amounts[0] == 41667 and sum(amounts) == 500000


@pytest.mark.parametrize("total", [1200, 1205, 1206, 99999])
def test_spread_sums_exactly_for_awkward_totals(total):
    from exbot.model import months_between
    spec = RuleSpec("spread", Expense("x", total), "202701", "202712")
    amounts = [rule_cents(spec, m) for m in months_between("202701", "202712")]
    assert sum(amounts) == total and min(amounts) > 0


def test_undone_month_is_not_logged_again_and_stop_and_delete(store):
    rule = store.add_rule(1, RuleSpec("recur", Expense("a", 100), "202701", None))
    jan, *_ = store.post_due(NOW)
    store.delete_entry(jan.id)
    assert store.post_due(NOW) == [] and len(store.entries()) == 2
    store.stop_rule(rule.id)
    assert store.post_due(datetime(2027, 6, 1)) == [] and len(store.entries()) == 2
    store.delete_rule(rule.id)
    assert store.entries() == [] and store.rules() == []
