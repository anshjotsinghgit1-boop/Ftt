# Fytergram Telegram Community Bot

A Telegram bot for Fytergram membership applications, application review, and a visual member directory.

## Features
- Inline-button welcome menu with **Send application to join Fytergram**.
- Applicants send one text message or one photo with a caption.
- Applications are delivered privately to the bot owner, Fytergram group owner, and current Telegram group administrators.
- Reviewers can accept or decline using inline buttons.
- Accepted applicants receive the Fytergram invitation link.
- Member directory poster with profile photos and names for members the bot has recorded.
- Tracks members when they join or interact in the group.

## Fixed Fytergram settings
- Group: Fytergram
- Group ID: `-1006078927572` (Telegram supergroup ID format)
- Bot owner/reviewer: `8032922682`
- Group owner/reviewer: `7614288863`
- Invite link: `https://t.me/+-CNcN1DQbc45NjFl`

## Setup
1. Create a Telegram bot with BotFather and copy its token.
2. Copy `.env.example` to `.env` and set `BOT_TOKEN`.
3. Install Python 3.10+ and dependencies:
   ```bash
   python -m venv .venv
   . .venv/bin/activate
   pip install -r requirements.txt
   ```
4. Run `python bot.py`.
5. Add the bot to Fytergram and promote it to administrator. Enable permission to invite users if you want it to approve Telegram join requests in future extensions.
6. The bot owner, group owner, and each admin must open the bot and press `/start` once so Telegram allows private notifications.

## Important Telegram limitations
- The bot discovers current group administrators dynamically. When the group owner promotes someone to a Telegram admin, that person is included in the next application's reviewer list automatically.
- Telegram bots cannot retrieve a complete historical member list. The poster includes members the bot has observed since it was added; it cannot show profiles for unknown members.
- Accepting an application sends the applicant the configured invitation link. It does not itself add them to the group.
- The configured group ID uses Telegram's supergroup form, `-1006078927572`. Verify this matches the actual chat ID in the bot logs before launch.

## Storage
SQLite database: `data/fytergram.sqlite3`.
