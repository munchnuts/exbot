"""Telegram front end. Handlers run one at a time on the event loop thread, which also owns SQLite."""
import logging
import os
import re
import sys
from contextlib import suppress
from datetime import datetime
from difflib import get_close_matches
from pathlib import Path
from zlib import crc32

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, InvalidToken, TelegramError
from telegram.ext import (Application, ApplicationBuilder, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

from .export import build_workbook
from .model import LOCAL, Entry, Expense, Rule, month_of, months_between, money, rule_cents
from .parse import ParseError, parse_expense, parse_month, parse_rule
from .store import Store

log = logging.getLogger("exbot")

MAX_TEXT = 4000  # Telegram's limit is 4096
HELP = """Log an expense: category, amount, item, remarks
car, 100, shell, petrol
food, 12.50

Edit your message to correct an entry. Use - to leave a field empty.

/recur claude, 30, -, -, 202701, 202712
Logs 30 every month. Leave out the end month to keep it going.
/spread insurance, 5000, -, -, 202701, 202712
Splits 5,000 over those months.
/recurring - list both kinds, stop or delete them

/export or /export 202701 - Excel file
/month or /month 202701 - totals by category
/last - latest 10 entries
/undo - remove the latest entry you typed"""
COMMANDS = [
    BotCommand("export", "Excel file, all or one month (202701)"),
    BotCommand("month", "Totals by category"),
    BotCommand("last", "Latest 10 entries"),
    BotCommand("undo", "Remove the latest typed entry"),
    BotCommand("recur", "Log the same amount every month"),
    BotCommand("spread", "Split one amount over months"),
    BotCommand("recurring", "List, stop or delete recurring and spread"),
    BotCommand("help", "Examples"),
]


def now_local() -> datetime:
    return datetime.now(LOCAL).replace(tzinfo=None)


def month_name(month: str) -> str:
    return datetime.strptime(month, "%Y%m").strftime("%b %Y")


def one_line(expense: Expense) -> str:
    return " · ".join(filter(None, [expense.category, money(expense.cents), expense.item, expense.remarks]))


def details(entry: Entry) -> str:
    e = entry.expense
    return (f"{entry.at.day} {entry.at:%b %Y, %H:%M}\nCategory: {e.category}\nAmount: {money(e.cents)}\n"
            f"Item: {e.item or '-'}\nRemarks: {e.remarks or '-'}")


def describe_rule(rule: Rule) -> str:
    spec = rule.spec
    period = f"{month_name(spec.start)} to {month_name(spec.end) if spec.end else 'when you stop it'}"
    lines = [one_line(spec.expense)]
    if spec.end and spec.kind == "spread":
        first, last = rule_cents(spec, spec.start), rule_cents(spec, spec.end)
        lines.append(f"Spread: {money(first)} a month" + (f", {money(last)} in the last" if last != first else ""))
    else:
        lines.append(f"Recurring: {money(spec.expense.cents)} a month")
    return "\n".join(lines + [period])


def chunks(text: str) -> list[str]:
    parts = []
    while len(text) > MAX_TEXT:
        cut = text.rfind("\n", 1, MAX_TEXT)
        cut = cut if cut > 0 else MAX_TEXT
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return parts + [text]


def button(label: str, *data: object) -> InlineKeyboardButton:
    return InlineKeyboardButton(label, callback_data=":".join(map(str, data)))


def category_key(category: str) -> str:
    """Short stand-in for a category, because callback_data holds only 64 bytes."""
    return f"{crc32(category.encode()):08x}"


def undo_buttons(entry: Entry) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[button("Undo", "undo", entry.id)]])


def rule_buttons(rule: Rule) -> InlineKeyboardMarkup:
    stop = [button("Stop", "stop", rule.id)] if rule.status == "active" else []
    return InlineKeyboardMarkup([stop + [button("Delete with its entries", "delete", rule.id)]])


def command_args(update: Update) -> str:
    return (update.message.text.split(maxsplit=1) + [""])[1]


class Tracker:
    def __init__(self, store: Store, user_id: int, now=now_local):
        self.store, self.user_id, self.now = store, user_id, now

    def install(self, app: Application) -> None:
        mine = filters.User(self.user_id) & filters.ChatType.PRIVATE
        new = mine & filters.UpdateType.MESSAGE
        edited = mine & filters.UpdateType.EDITED_MESSAGE
        for names, handler in [(["start", "help"], self.help), (["recur", "spread"], self.add_rule),
                               ("recurring", self.recurring), ("undo", self.undo), ("last", self.last),
                               ("month", self.month), ("export", self.export)]:
            app.add_handler(CommandHandler(names, handler, new))
        app.add_handler(MessageHandler(new & filters.TEXT & ~filters.COMMAND, self.expense))
        app.add_handler(MessageHandler(new & ~filters.StatusUpdate.ALL, self.not_understood))
        app.add_handler(MessageHandler(edited & filters.TEXT, self.edit))
        app.add_handler(CallbackQueryHandler(self.press))
        app.add_error_handler(self.failed)
        app.job_queue.run_repeating(self.hourly, interval=3600, first=0,
                                    job_kwargs={"misfire_grace_time": None, "coalesce": True})

    async def send(self, context: ContextTypes.DEFAULT_TYPE, text: str, markup: InlineKeyboardMarkup | None = None):
        *head, tail = chunks(text)
        for part in head:
            await context.bot.send_message(self.user_id, part)
        await context.bot.send_message(self.user_id, tail, reply_markup=markup)

    # --- typed expenses

    def known_category(self, category: str) -> str | None:
        return next((c for c in self.store.categories() if c.casefold() == category.casefold()), None)

    async def expense(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.save(update, context, parse_expense(update.message.text), "Saved")

    async def edit(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.edited_message
        if message.text.startswith("/") or self._id_of("rules", message.message_id):
            await self.send(context, "Editing a command changes nothing. Send it again as a new message. "
                                     "If the old /recur or /spread was wrong, delete it in /recurring first.")
            return
        entry_id = self._id_of("entries", message.message_id)
        old = self.store.entry(entry_id) if entry_id else None
        if old and old.status == "deleted":
            await self.send(context, "That entry was removed, so the edit was not saved. Send it as a new message.")
            return
        try:
            expense = parse_expense(message.text)
        except ParseError as error:
            kept = f"\n\nThe old version is kept:\n{details(old)}" if old else ""
            await self.send(context, f"{error}{kept}")
            return
        await self.save(update, context, expense, "Updated" if old else "Saved")

    async def save(self, update: Update, context: ContextTypes.DEFAULT_TYPE, expense: Expense, verb: str) -> None:
        message = update.effective_message
        known = self.known_category(expense.category)
        expense = Expense(known or expense.category, expense.cents, expense.item, expense.remarks)
        at = message.date.astimezone(LOCAL).replace(tzinfo=None)
        entry = self.store.save_typed(message.message_id, at, expense, pending=known is None)
        if entry.status == "deleted":  # Telegram delivered an undone message again
            return
        if entry.status == "active":
            await self.send(context, f"{verb}\n{details(entry)}", undo_buttons(entry))
            return
        category = expense.category
        by_key = {c.casefold(): c for c in self.store.categories()}
        similar = [by_key[c] for c in get_close_matches(category.casefold(), by_key, n=3)]
        rows = [[button(label, "category", entry.id, category_key(category), category_key(choice))]
                for label, choice in [(f"Add {category}", category)] + [(c, c) for c in similar]]
        rows.append([button("Cancel", "cancel", entry.id)])
        cancel = " Cancel removes the whole entry." if verb == "Updated" else ""
        await self.send(context, f'"{category}" is a new category. This entry is not counted until you choose.'
                                 f"{cancel}\n\n{details(entry)}", InlineKeyboardMarkup(rows))

    def _id_of(self, table: str, message_id: int) -> int | None:
        row = self.store.db.execute(f"SELECT id FROM {table} WHERE message_id = ?", (message_id,)).fetchone()
        return row[0] if row else None

    async def undo(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        # Includes pending entries: /undo right after a new-category question must not remove the one before it.
        row = self.store.db.execute("SELECT id FROM entries WHERE kind = 'typed' AND status != 'deleted' "
                                    "ORDER BY at DESC, id DESC LIMIT 1").fetchone()
        if not row:
            await self.send(context, "Nothing to undo.")
            return
        entry = self.store.entry(row[0])
        self.store.delete_entry(entry.id)
        await self.send(context, f"Removed\n{details(entry)}")

    # --- recurring and spread

    async def add_rule(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        kind = "spread" if update.message.text[1:].lower().startswith("spread") else "recur"
        this_month = month_of(self.now())
        spec = parse_rule(kind, command_args(update), this_month)
        known = self.known_category(spec.expense.category)
        if known:
            e = spec.expense
            spec = type(spec)(kind, Expense(known, e.cents, e.item, e.remarks), spec.start, spec.end)
        rule = self.store.add_rule(update.message.message_id, spec)
        posted = self.store.post_due(self.now())
        months = [month_of(e.at) for e in posted if e.rule_id == rule.id]
        past = sum(m < this_month for m in months)
        lines = [describe_rule(rule), ""]
        if past:
            lines.append(f"Filled in {past} past month{'s' if past > 1 else ''}.")
        if this_month in months:
            lines.append("Logged this month.")
        if spec.start > this_month:
            lines.append(f"The first entry will be on 1 {month_name(spec.start)}.")
        if not known:
            lines.append(f'"{spec.expense.category}" is a new category.')
        await self.send(context, "\n".join(lines).strip(), rule_buttons(rule))
        await self.announce(context, [e for e in posted if e.rule_id != rule.id])

    async def recurring(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        rules = self.store.rules()
        if not rules:
            await self.send(context, "No recurring or spread payments. See /help for examples.")
        for rule in rules:
            stopped = "\nStopped" if rule.status == "stopped" else ""
            await self.send(context, describe_rule(rule) + stopped, rule_buttons(rule))

    async def hourly(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.post_due(context)

    async def post_due(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.announce(context, self.store.post_due(self.now()))

    async def announce(self, context: ContextTypes.DEFAULT_TYPE, entries: list[Entry]) -> None:
        if entries:
            lines = [f"{month_name(month_of(e.at))}: {one_line(e.expense)}" for e in entries]
            await self.send(context, "Logged automatically\n" + "\n".join(lines))

    # --- reading back

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.send(context, HELP)

    async def not_understood(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.send(context, "I didn't understand that, so nothing was saved. See /help for examples.")

    async def last(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        lines = [f"{e.at.day} {e.at:%b %H:%M}: {one_line(e.expense)}" for e in reversed(self.store.entries()[-10:])]
        await self.send(context, "\n".join(lines) or "Nothing logged yet.")

    async def month(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        args = command_args(update)
        month = parse_month(args) if args else month_of(self.now())
        await self.post_due(context)
        totals: dict[str, int] = {}
        for entry in self.store.entries(month):
            totals[entry.expense.category] = totals.get(entry.expense.category, 0) + entry.expense.cents
        if not totals:
            await self.send(context, f"Nothing logged for {month_name(month)}.")
            return
        lines = [f"{category}: {money(cents)}" for category, cents in sorted(totals.items(), key=lambda t: -t[1])]
        await self.send(context, "\n".join([month_name(month), *lines, "", f"Total: {money(sum(totals.values()))}"]))

    async def export(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        args = command_args(update)
        month = parse_month(args) if args else None
        await self.post_due(context)
        if not self.store.entries(month):
            await self.send(context, f"Nothing logged{f' for {month_name(month)}' if month else ' yet'}.")
            return
        await context.bot.send_document(self.user_id, build_workbook(self.store, month),
                                        filename=f"exbot-{month or 'all'}-{self.now():%Y%m%d-%H%M%S}.xlsx")

    # --- buttons

    async def press(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        chat = update.effective_chat
        if query.from_user.id != self.user_id or chat is None or chat.type != chat.PRIVATE:
            return
        action, row_id, *rest = query.data.split(":")
        if action in ("stop", "delete"):
            text, markup, toast = self.press_rule(action, int(row_id))
        else:
            text, markup, toast = self.press_entry(action, int(row_id), rest)
        if text:
            # By ID, because Telegram withholds the content of old messages.
            await context.bot.edit_message_text(chunks(text)[0], chat_id=chat.id,
                                                message_id=query.message.message_id, reply_markup=markup)
        with suppress(BadRequest):  # a press made while the host was down is too old to answer
            await query.answer(toast)

    def press_entry(self, action: str, entry_id: int, keys: list[str]
                    ) -> tuple[str | None, InlineKeyboardMarkup | None, str | None]:
        """New message text and buttons, or only a toast when the button no longer applies."""
        entry = self.store.entry(entry_id)
        if not entry or entry.status == "deleted":
            return None, None, "This entry was already removed."
        if action == "undo":
            self.store.delete_entry(entry_id)
            return f"Undone\n{details(entry)}", None, None
        if entry.status == "active":
            return None, None, "This entry is already saved."
        if action == "cancel":
            self.store.delete_entry(entry_id)
            return f"Cancelled, not saved\n{details(entry)}", None, None
        asked, choice = keys
        typed = entry.expense.category
        picked = next((c for c in [*self.store.categories(), typed] if category_key(c) == choice), None)
        if asked != category_key(typed) or picked is None:
            return None, None, "This question is out of date. Use the newest one, or edit your message again."
        self.store.confirm(entry_id, self.known_category(picked) or picked)
        entry = self.store.entry(entry_id)
        return f"Saved\n{details(entry)}", undo_buttons(entry), None

    def press_rule(self, action: str, rule_id: int) -> tuple[str | None, InlineKeyboardMarkup | None, str | None]:
        def find() -> Rule | None:
            return next((r for r in self.store.rules() if r.id == rule_id), None)
        rule = find()
        if not rule:
            return None, None, "This was already deleted."
        if action == "delete":
            self.store.delete_rule(rule_id)
            return f"Deleted with its entries\n{describe_rule(rule)}", None, None
        if rule.status == "stopped":
            return None, None, "This was already stopped."
        self.store.stop_rule(rule_id)
        return (f"Stopped. Entries already logged are kept.\n{describe_rule(rule)}", rule_buttons(find()), None)

    async def failed(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        if isinstance(context.error, ParseError):
            await self.send(context, f"Not saved. {context.error}")
            return
        log.error("Update failed", exc_info=context.error)
        if update is None and context.job is None:
            return  # a dropped connection while polling, which retries by itself
        with suppress(TelegramError):
            await self.send(context, "Something went wrong. Check /last or /recurring before you send it again.")


async def _reply_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(f"Your user ID is {update.effective_user.id}\n"
                                    "Set ALLOWED_USER_ID to it in .env, then start the bot again.")


def install_setup(app: Application) -> None:
    """Before the owner's ID is known: answer /start with it, and do nothing else."""
    app.add_handler(CommandHandler("start", _reply_id, filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE))


async def _register_commands(app: Application) -> None:
    await app.bot.set_my_commands(COMMANDS)


class _Redact(logging.Formatter):
    """python-telegram-bot puts the token in the error it logs when Telegram rejects it."""
    def __init__(self, secret: str):
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self.secret = secret

    def format(self, record: logging.LogRecord) -> str:
        return super().format(record).replace(self.secret, "[token]")


def main() -> None:
    token = os.environ.get("BOT_TOKEN", "").strip()
    user = os.environ.get("ALLOWED_USER_ID", "").strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        sys.exit("BOT_TOKEN is missing or malformed. Copy it from @BotFather; it looks like 123456:ABC-def.")
    if user and not re.fullmatch(r"[0-9]+", user):
        sys.exit("ALLOWED_USER_ID must be a number. Leave it empty and send /start to the bot to see yours.")

    handler = logging.StreamHandler()
    handler.setFormatter(_Redact(token))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines contain the token

    builder = ApplicationBuilder().token(token)
    if user:
        path = Path(os.environ.get("DB_PATH") or "data/exbot.db")
        path.parent.mkdir(parents=True, exist_ok=True)
        app = builder.post_init(_register_commands).build()
        Tracker(Store(str(path)), int(user)).install(app)
    else:
        log.warning("ALLOWED_USER_ID is not set. Send /start to the bot to see your ID.")
        app = builder.build()
        install_setup(app)
    try:
        # Messages sent while the host was down are kept, and a host that boots without network keeps trying.
        app.run_polling(allowed_updates=["message", "edited_message", "callback_query"], bootstrap_retries=-1)
    except InvalidToken:
        sys.exit("Telegram rejected BOT_TOKEN. Copy it again from @BotFather.")
