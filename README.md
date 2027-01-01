# exbot

A Telegram bot that logs expenses and exports them to Excel.

## Use

| Send | What happens |
| --- | --- |
| `car, 100, shell, petrol` | Logs category, amount, location/item, remarks |
| `/recur claude, 30, -, -, 202701, 202712` | Logs 30 every month; leave out the end month to keep going |
| `/spread insurance, 5000, -, -, 202701, 202712` | Splits 5,000 over the months |
| `/recurring` | Lists both kinds, with Stop and Delete buttons |
| `/month`, `/last`, `/undo` | Month totals, latest entries, remove the latest |
| `/export`, `/export 202701` | Sends the Excel file |

Edit a message to correct its entry.

## Set up on the host

1. In Telegram, message @BotFather, send `/newbot`, and copy the token.
2. Clone this repository on the host. In it, run `cp .env.example .env && chmod 600 .env` and put the token, your time zone (like `Europe/London`) and your currency (like `EUR`) in `.env`. Git ignores that file; never commit it.
3. Run `docker compose up -d --build`, then send `/start` to your bot. It replies with your user ID.
4. Put the ID in `.env` as `ALLOWED_USER_ID` and run `docker compose up -d` again.

Run only one copy at a time: two bots with the same token block each other.

## Back up

    docker compose stop
    docker compose cp exbot:/data/exbot.db ./exbot-backup.db
    docker compose start

`docker compose down -v` deletes the data. Plain `docker compose down` keeps it.

## Test

    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt pytest
    .venv/bin/python -m pytest -q
