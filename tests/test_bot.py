"""Drives the real handlers. Only the HTTP layer is fake, so assertions are on what Telegram would receive."""
import asyncio
import io
import json
from datetime import datetime, timezone

import openpyxl
import pytest
from telegram import Update
from telegram.ext import ApplicationBuilder
from telegram.request import BaseRequest

from exbot import bot
from exbot.store import Store

ME = 42
NOW = datetime(2027, 3, 15, 12, 30)


class FakeTelegram(BaseRequest):
    def __init__(self):
        self.calls = []
        self.files = []

    read_timeout = 5

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **_):
        endpoint = url.rsplit("/", 1)[1]
        params = request_data.parameters if request_data else {}
        self.calls.append((endpoint, params))
        if request_data and request_data.multipart_data:
            self.files += request_data.multipart_data.values()
        if endpoint == "getMe":
            result = {"id": 1, "is_bot": True, "first_name": "b", "username": "b"}
        elif endpoint == "answerCallbackQuery":
            result = True
        else:
            result = {"message_id": 900, "date": 0, "chat": {"id": ME, "type": "private"}}
        return 200, json.dumps({"ok": True, "result": result}).encode()


class Chat:
    """One user's conversation with the bot."""

    def __init__(self, path, install=None):
        self.store = Store(str(path))
        self.now = NOW
        self.install = install or bot.Tracker(self.store, ME, now=lambda: self.now).install

    def _deliver(self, update):
        """Returns what the bot sent in answer, as (endpoint, parameters)."""
        async def run():
            telegram = FakeTelegram()
            app = ApplicationBuilder().token("1:x").request(telegram).get_updates_request(FakeTelegram()).build()
            self.install(app)
            await app.initialize()
            telegram.calls.clear()
            if update is None:
                await app.job_queue.jobs()[0].run(app)
            else:
                await app.process_update(Update.de_json({"update_id": 1, **update}, app.bot))
            await app.shutdown()
            self.files = telegram.files
            return telegram.calls
        return asyncio.run(run())

    def message(self, text, id=1, user=ME, chat_type="private", key="message", at=NOW):
        # NOW is local time, 3 hours ahead of UTC (see conftest.py).
        date = int(at.replace(tzinfo=timezone.utc).timestamp()) - 3 * 3600
        entities = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}] if text[0] == "/" else []
        return self._deliver({key: {
            "message_id": id, "date": date, "text": text, "entities": entities,
            "chat": {"id": user if chat_type == "private" else -5, "type": chat_type},
            "from": {"id": user, "is_bot": False, "first_name": "u"}}})

    def say(self, text, id=1, **kw):
        calls = self.message(text, id, **kw)
        return "\n".join(p.get("text", "") for _, p in calls)

    def edit(self, text, id=1):
        return self.say(text, id, key="edited_message")

    def press(self, data, user=ME):
        return self._deliver({"callback_query": {
            "id": "q", "chat_instance": "c", "data": data, "from": {"id": user, "is_bot": False, "first_name": "u"},
            "message": {"message_id": 900, "date": 1, "chat": {"id": user, "type": "private"}}}})

    def saved(self):
        return [(e.expense.category, e.expense.cents) for e in self.store.entries()]


def buttons(calls):
    """Label -> callback data, for the last message that has buttons."""
    markup = [json.loads(p["reply_markup"]) if isinstance(p["reply_markup"], str) else p["reply_markup"]
              for _, p in calls if "reply_markup" in p][-1]
    found = {b["text"]: b["callback_data"] for row in markup["inline_keyboard"] for b in row}
    assert all(len(data.encode()) <= 64 for data in found.values())
    return found


@pytest.fixture
def chat(tmp_path):
    return Chat(tmp_path / "t.db")


@pytest.fixture
def chat_with_car(chat):
    chat.press(buttons(chat.message("car, 1", id=1000))["Add car"])
    assert chat.saved() == [("car", 100)]
    return chat


def test_log_replies_with_details_and_undo_works_once(chat_with_car):
    chat = chat_with_car
    calls = chat.message("CAR, 1,828, shell <b>, petrol", at=datetime(2027, 3, 1, 0, 5))
    text = calls[0][1]["text"]
    for part in ["1 Mar 2027, 00:05", "Category: car", "USD 1,828.00", "shell <b>", "petrol"]:
        assert part in text
    assert "parse_mode" not in calls[0][1]
    undo = buttons(calls)["Undo"]
    assert [c[0] for c in chat.press(undo)] == ["editMessageText", "answerCallbackQuery"]
    assert chat.saved() == [("car", 100)]
    [(endpoint, answer)] = chat.press(undo)
    assert endpoint == "answerCallbackQuery" and "already removed" in answer["text"]


def test_edit_updates_the_same_entry(chat_with_car):
    chat = chat_with_car
    chat.say("car, 10")
    assert "Updated" in chat.edit("car, 20")
    assert sorted(chat.saved()) == [("car", 100), ("car", 2000)]
    reply = chat.edit("car, oops")
    assert "old version is kept" in reply and "USD 20.00" in reply
    assert ("car", 2000) in chat.saved()
    chat.say("/undo", id=2)
    assert "was removed" in chat.edit("car, 30")
    assert chat.saved() == [("car", 100)]


def test_edit_that_repairs_a_rejected_message_saves_it(chat_with_car):
    assert "Not saved" in chat_with_car.say("car 10")
    assert "Saved" in chat_with_car.edit("car, 10")
    assert ("car", 1000) in chat_with_car.saved()


def test_new_category_waits_for_an_answer(chat):
    asked = buttons(chat.message("food, 5"))
    assert list(asked) == ["Add food", "Cancel"] and chat.saved() == []
    assert "Undo" in buttons(chat.press(asked["Add food"]))
    assert chat.saved() == [("food", 500)]
    assert [c[0] for c in chat.press(asked["Add food"])] == ["answerCallbackQuery"]
    assert [c[0] for c in chat.press(asked["Cancel"])] == ["answerCallbackQuery"]
    assert chat.saved() == [("food", 500)]

    asked = buttons(chat.message("fod, 7", id=2))
    assert list(asked) == ["Add fod", "food", "Cancel"]
    chat.press(asked["food"])
    assert chat.saved() == [("food", 500), ("food", 700)]


def test_cancel_discards(chat):
    asked = buttons(chat.message("food, 5"))
    chat.press(asked["Cancel"])
    chat.press(asked["Add food"])
    assert chat.saved() == []


def test_edit_to_a_new_category_asks_and_outdates_the_old_question(chat_with_car):
    chat = chat_with_car
    first = buttons(chat.message("fod, 5"))
    second = buttons(chat.message("fodd, 5", key="edited_message"))
    assert "out of date" in chat.press(first["Add fod"])[0][1]["text"]
    chat.press(second["Add fodd"])
    assert sorted(chat.saved()) == [("car", 100), ("fodd", 500)]
    buttons(chat.message("taxi, 5", key="edited_message"))
    assert chat.saved() == [("car", 100)]


def test_long_category_fits_in_buttons(chat):
    asked = buttons(chat.message("餐" * 40 + ", 5"))
    chat.press(asked["Add " + "餐" * 40])
    assert chat.saved() == [("餐" * 40, 500)]


def test_undo_removes_an_unanswered_entry_first(chat_with_car):
    chat_with_car.say("taxi, 5", at=datetime(2027, 3, 15, 12, 31))
    assert "taxi" in chat_with_car.say("/undo", id=2)
    assert chat_with_car.saved() == [("car", 100)]


def test_strangers_and_groups_are_ignored(chat_with_car):
    chat = chat_with_car
    undo = buttons(chat.message("car, 5"))["Undo"]
    for text in ["car, 9", "/start", "/export", "/recur x, 1, 202701"]:
        assert chat.message(text, id=5, user=7) == []
        assert chat.message(text, id=5, chat_type="group") == []
    assert chat.message("car, 9", user=7, key="edited_message") == []
    assert chat.press(undo, user=7) == []
    assert sorted(chat.saved()) == [("car", 100), ("car", 500)]


def test_recur_fills_in_past_months_then_stops(chat):
    calls = chat.message("/recur claude, 30, -, -, 202701")
    text = calls[0][1]["text"]
    for part in ["USD 30.00 a month", "Filled in 2 past months", "Logged this month", "new category"]:
        assert part in text
    assert chat.saved() == [("claude", 3000)] * 3

    chat.now = datetime(2027, 4, 1, 0, 30)
    [(_, sent)] = chat._deliver(None)
    assert "Apr 2027: claude" in sent["text"]
    assert chat._deliver(None) == []

    stop = buttons(calls)["Stop"]
    assert list(buttons(chat.press(stop))) == ["Delete with its entries"]
    assert [c[0] for c in chat.press(stop)] == ["answerCallbackQuery"]
    chat.now = datetime(2027, 5, 1)
    assert chat._deliver(None) == [] and len(chat.saved()) == 4
    assert list(buttons(chat.message("/recurring", id=3))) == ["Delete with its entries"]


def test_spread_then_delete_with_entries(chat):
    calls = chat.message("/spread insurance, 5000, -, -, 202701, 202712")
    assert "USD 416.67 a month, USD 416.63 in the last" in calls[0][1]["text"]
    assert chat.saved() == [("insurance", 41667)] * 3
    delete = buttons(calls)["Delete with its entries"]
    chat.press(delete)
    assert chat.saved() == []
    assert [c[0] for c in chat.press(delete)] == ["answerCallbackQuery"]
    assert "No recurring" in chat.say("/recurring", id=3)


def test_editing_a_rule_message_changes_nothing(chat):
    chat.say("/recur claude, 30, -, -, 202703")
    for text in ["/recur claude, 50, -, -, 202703", "claude, 50"]:
        assert "Editing a command changes nothing" in chat.edit(text)
    assert chat.saved() == [("claude", 3000)]


def test_month_and_last(chat_with_car):
    chat = chat_with_car
    chat.say("car, 2.50")
    chat.say("/recur claude, 30, -, -, 202702", id=2)
    assert "car: USD 3.50" in chat.say("/month", id=3)
    assert "Total: USD 30.00" in chat.say("/month 202702", id=4)
    assert "Nothing logged" in chat.say("/month 202601", id=5)
    assert "not a month" in chat.say("/month jan", id=6)
    assert len(chat.say("/last", id=7).splitlines()) == 4


def test_long_lists_are_split_within_telegrams_limit(chat_with_car):
    for i in range(1, 11):
        chat_with_car.say(f"car, 5, {'x' * 900}", id=i)
    calls = chat_with_car.message("/last", id=20)
    assert len(calls) > 1 and all(len(p["text"]) <= 4096 for _, p in calls)
    assert sum(p["text"].count("x" * 900) for _, p in calls) == 10


def test_export_sends_a_workbook_with_due_entries(chat):
    assert "Nothing logged" in chat.say("/export")
    chat.say("/recur claude, 30, -, -, 202703", id=2)
    chat.now = datetime(2027, 4, 1, 9, 0, 5)
    calls = chat.message("/export 202704", id=3)
    assert "sendDocument" in [c[0] for c in calls]
    [(name, content, _)] = chat.files
    assert name == "exbot-202704-20270401-090005.xlsx"
    cells = [c for row in openpyxl.load_workbook(io.BytesIO(content)).worksheets[0].values for c in row]
    assert "claude" in cells


def test_setup_mode_only_tells_the_id(tmp_path):
    chat = Chat(tmp_path / "t.db", install=bot.install_setup)
    assert "777" in chat.say("/start", user=777)
    assert chat.message("car, 5", user=777) == []


@pytest.mark.parametrize("token, user", [("", "1"), ("nonsense", "1"), ("1:x", "bob")])
def test_bad_settings_exit_with_a_message(monkeypatch, tmp_path, token, user):
    monkeypatch.setenv("BOT_TOKEN", token)
    monkeypatch.setenv("ALLOWED_USER_ID", user)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "d" / "t.db"))
    with pytest.raises(SystemExit) as stopped:
        bot.main()
    assert isinstance(stopped.value.code, str)
