# FTT — Telegram Group Member Bot

A multi-group Telegram bot built with Python, Aiogram 3 and SQLite.

## Features
- Welcome new members with a clean HTML welcome card and inline menu.
- Keep a separate member directory for each group.
- Record members seen in messages and members reported through join/member updates.
- Show known members, current administrators, group owner and live group statistics.
- Save a custom group invite URL with `/setlink`.
- Export the bot's recorded directory as CSV with `/export`.
- Paginated member list and inline navigation.

> Telegram does not provide bots with an endpoint to download the complete historical member list. The directory grows as members join or interact after the bot is added. The bot must be an administrator to reliably receive `chat_member` updates. It cannot recover members it never observed.
>
> Telegram Bot API does not provide a setting for custom inline-keyboard button colors. This bot uses emoji, concise labels and a structured layout; the Telegram client controls button appearance.

## Setup
1. Create a bot with Telegram's BotFather and copy its token.
2. Copy `.env.example` to `.env` and set `BOT_TOKEN`.
3. Install Python 3.10+ and dependencies:

   ```bash
   python -m venv .venv
   . .venv/bin/activate
   pip install -r requirements.txt
   ```
4. Run:

   ```bash
   python bot.py
   ```
5. Add the bot to your group and promote it to administrator. Enable permission to invite users if you want it to create an invite link automatically.

## Commands
- `/start` — bot help (private chat) or group menu
- `/help` — command list
- `/welcome` — show the welcome/menu preview in the group
- `/members` — browse members recorded by the bot
- `/admins` — show current administrators
- `/owner` — show group owner
- `/stats` — group statistics
- `/setlink https://t.me/...` — save the group's invite link (admins only)
- `/export` — export recorded members as CSV (admins only)

## Notes
- Add the bot as an administrator for dependable join tracking and welcome messages.
- In BotFather, disable privacy mode if you want the bot to record members who send ordinary group messages. Join tracking via `chat_member` still requires admin status and the appropriate update subscription, configured in this bot.
- SQLite data is stored at `data/members.sqlite3` by default.
