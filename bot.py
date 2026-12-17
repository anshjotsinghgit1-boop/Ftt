from __future__ import annotations

import asyncio
import csv
import html
import io
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
DB_PATH = Path(os.getenv("DB_PATH", "data/members.sqlite3"))
PAGE_SIZE = 8

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("ftt")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def esc(value: Optional[str]) -> str:
    return html.escape(value or "", quote=True)


def display_name(user) -> str:
    name = " ".join(part for part in [user.first_name, user.last_name] if part)
    return name or (f"@{user.username}" if user.username else str(user.id))


async def db_init() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS members (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                first_name TEXT NOT NULL DEFAULT '',
                last_name TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'member',
                joined_at TEXT,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                PRIMARY KEY (chat_id, user_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                chat_id INTEGER PRIMARY KEY,
                invite_link TEXT NOT NULL DEFAULT ''
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_members_chat_seen ON members(chat_id, last_seen)"
        )
        await db.commit()


async def save_member(chat_id: int, user, status: str = "member", joined: bool = False) -> None:
    stamp = now_iso()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO members (
                chat_id, user_id, first_name, last_name, username,
                status, joined_at, first_seen, last_seen
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                first_name=excluded.first_name,
                last_name=excluded.last_name,
                username=excluded.username,
                status=CASE
                    WHEN members.status IN ('administrator', 'creator')
                         AND excluded.status = 'member' THEN members.status
                    ELSE excluded.status
                END,
                joined_at=CASE
                    WHEN excluded.joined_at IS NOT NULL THEN excluded.joined_at
                    ELSE members.joined_at
                END,
                last_seen=excluded.last_seen
        """, (
            chat_id, user.id, user.first_name or "", user.last_name or "",
            user.username or "", status, stamp if joined else None, stamp, stamp,
        ))
        await db.commit()


async def set_status(chat_id: int, user, status: str) -> None:
    await save_member(chat_id, user, status=status, joined=status in {"member", "administrator", "creator"})


async def get_invite_link(chat_id: int) -> str:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT invite_link FROM settings WHERE chat_id=?", (chat_id,)) as cur:
            row = await cur.fetchone()
    return row[0] if row and row[0] else ""


async def is_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}
    except (TelegramBadRequest, TelegramForbiddenError):
        return False


async def group_link(bot: Bot, chat) -> str:
    saved = await get_invite_link(chat.id)
    if saved:
        return saved
    if getattr(chat, "invite_link", None):
        return chat.invite_link
    if chat.username:
        return f"https://t.me/{chat.username}"
    try:
        link = await bot.create_chat_invite_link(chat.id, name="FTT welcome link")
        return link.invite_link
    except (TelegramBadRequest, TelegramForbiddenError):
        return ""


def menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="👥 Members", callback_data="members:0"),
            InlineKeyboardButton(text="🛡️ Admins", callback_data="admins"),
        ],
        [
            InlineKeyboardButton(text="👑 Owner", callback_data="owner"),
            InlineKeyboardButton(text="📊 Statistics", callback_data="stats"),
        ],
        [InlineKeyboardButton(text="🔗 Group link", callback_data="link")],
    ])


def members_keyboard(page: int, pages: int) -> InlineKeyboardMarkup:
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Previous", callback_data=f"members:{page-1}"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="Next ➡️", callback_data=f"members:{page+1}"))
    rows = [nav] if nav else []
    rows.append([InlineKeyboardButton(text="🏠 Main menu", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def known_members(chat_id: int, page: int):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM members WHERE chat_id=? AND status != 'left'",
            (chat_id,),
        ) as cur:
            total = (await cur.fetchone())[0]
        async with db.execute("""
            SELECT user_id, first_name, last_name, username, status
            FROM members WHERE chat_id=? AND status != 'left'
            ORDER BY last_seen DESC LIMIT ? OFFSET ?
        """, (chat_id, PAGE_SIZE, page * PAGE_SIZE)) as cur:
            rows = await cur.fetchall()
    return total, rows


async def render_members(chat_id: int, page: int) -> tuple[str, InlineKeyboardMarkup]:
    total, rows = await known_members(chat_id, page)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    if not rows:
        body = (
            "👥 <b>Member directory</b>\n\n"
            "No members have been recorded yet. The directory fills as people join "
            "or interact after the bot is added."
        )
    else:
        lines = []
        for index, (user_id, first, last, username, status) in enumerate(rows, page * PAGE_SIZE + 1):
            name = esc(" ".join(x for x in [first, last] if x) or "Unknown")
            handle = f" (@{esc(username)})" if username else ""
            role = " · 🛡️ Admin" if status == "administrator" else ""
            lines.append(f"<b>{index}.</b> {name}{handle}{role}\n<code>{user_id}</code>")
        body = (
            "👥 <b>Member directory</b>\n"
            f"<i>{total} recorded members · Page {page+1}/{pages}</i>\n\n"
            + "\n\n".join(lines)
        )
    return body, members_keyboard(page, pages)


async def admins_text(bot: Bot, chat_id: int) -> str:
    admins = await bot.get_chat_administrators(chat_id)
    lines = ["🛡️ <b>Group administrators</b>\n"]
    for admin in admins:
        user = admin.user
        role = "👑 Owner" if admin.status == ChatMemberStatus.CREATOR else "🛡️ Admin"
        handle = f" · @{esc(user.username)}" if user.username else ""
        lines.append(f"{role}: <a href=\"tg://user?id={user.id}\">{esc(display_name(user))}</a>{handle}")
    return "\n".join(lines)


async def owner_text(bot: Bot, chat_id: int) -> str:
    admins = await bot.get_chat_administrators(chat_id)
    for admin in admins:
        if admin.status == ChatMemberStatus.CREATOR:
            user = admin.user
            return (
                "👑 <b>Group owner</b>\n\n"
                f"<a href=\"tg://user?id={user.id}\">{esc(display_name(user))}</a>\n"
                f"ID: <code>{user.id}</code>"
            )
    return "👑 Telegram did not return the group owner."


async def stats_text(bot: Bot, chat_id: int) -> str:
    chat = await bot.get_chat(chat_id)
    try:
        live_count = await bot.get_chat_member_count(chat_id)
    except (TelegramBadRequest, TelegramForbiddenError):
        live_count = None
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM members WHERE chat_id=? AND status != 'left'", (chat_id,)
        ) as cur:
            recorded = (await cur.fetchone())[0]
    live = str(live_count) if live_count is not None else "Unavailable"
    return (
        f"📊 <b>{esc(chat.title or 'Group')} statistics</b>\n\n"
        f"👥 Live group members: <b>{live}</b>\n"
        f"🗂️ Recorded directory: <b>{recorded}</b>\n"
        "<i>The recorded directory may be smaller because Telegram does not expose "
        "a complete historical member list to bots.</i>"
    )


async def welcome_message(bot: Bot, chat, user) -> None:
    link = await group_link(bot, chat)
    link_line = f'\n\n🔗 <a href="{esc(link)}">Open group invitation</a>' if link else ""
    text = (
        "╭━━━ 🎉 <b>NEW MEMBER</b> ━━━╮\n"
        f"│ Welcome, <a href=\"tg://user?id={user.id}\">{esc(display_name(user))}</a>!\n"
        f"│ You are now part of <b>{esc(chat.title or 'our group')}</b>.\n"
        "╰━━━━━━━━━━━━━━━━━━╯\n"
        f"🆔 Member ID: <code>{user.id}</code>"
        f"{link_line}\n\n"
        "Explore the group using the buttons below. ✨"
    )
    try:
        await bot.send_message(chat.id, text, reply_markup=menu_keyboard(), disable_web_page_preview=True)
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        log.warning("Could not send welcome in %s: %s", chat.id, exc)


async def require_group(message: Message) -> bool:
    if message.chat.type not in {"group", "supergroup"}:
        await message.answer("Please use this command inside a group.")
        return False
    return True


async def start_handler(message: Message, bot: Bot) -> None:
    if message.chat.type in {"group", "supergroup"}:
        await message.answer(
            "✨ <b>FTT Group Manager</b>\nChoose what you want to view:",
            reply_markup=menu_keyboard(),
        )
    else:
        await message.answer(
            "✨ <b>FTT Group Manager</b>\n\n"
            "Add me to your group and promote me to administrator for reliable welcome "
            "messages and join tracking.\n\nUse /help to see commands."
        )


async def help_handler(message: Message) -> None:
    await message.answer(
        "✨ <b>FTT commands</b>\n\n"
        "/welcome — show the welcome menu\n"
        "/members — browse recorded members\n"
        "/admins — current administrators\n"
        "/owner — group owner\n"
        "/stats — group statistics\n"
        "/setlink URL — save the invitation link (admins)\n"
        "/export — download recorded members as CSV (admins)\n"
        "/help — this message"
    )


async def welcome_handler(message: Message) -> None:
    if await require_group(message):
        await message.answer(
            "🎉 <b>Welcome menu preview</b>\nNew members receive a welcome message with this menu.",
            reply_markup=menu_keyboard(),
        )


async def members_handler(message: Message) -> None:
    if await require_group(message):
        text, markup = await render_members(message.chat.id, 0)
        await message.answer(text, reply_markup=markup)


async def admins_handler(message: Message, bot: Bot) -> None:
    if await require_group(message):
        try:
            await message.answer(await admins_text(bot, message.chat.id))
        except (TelegramBadRequest, TelegramForbiddenError):
            await message.answer("I need permission to view group administrators.")


async def owner_handler(message: Message, bot: Bot) -> None:
    if await require_group(message):
        try:
            await message.answer(await owner_text(bot, message.chat.id))
        except (TelegramBadRequest, TelegramForbiddenError):
            await message.answer("I could not retrieve the group owner.")


async def stats_handler(message: Message, bot: Bot) -> None:
    if await require_group(message):
        await message.answer(await stats_text(bot, message.chat.id))


async def setlink_handler(message: Message, bot: Bot) -> None:
    if not await require_group(message):
        return
    if not message.from_user or not await is_admin(bot, message.chat.id, message.from_user.id):
        await message.reply("⛔ Only group administrators can change the invitation link.")
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].startswith(("https://t.me/", "http://t.me/")):
        await message.reply("Usage: <code>/setlink https://t.me/your_group</code>")
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO settings(chat_id, invite_link) VALUES(?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET invite_link=excluded.invite_link",
            (message.chat.id, parts[1].strip()),
        )
        await db.commit()
    await message.reply("✅ Group invitation link saved.")


async def export_handler(message: Message, bot: Bot) -> None:
    if not await require_group(message):
        return
    if not message.from_user or not await is_admin(bot, message.chat.id, message.from_user.id):
        await message.reply("⛔ Only group administrators can export the member directory.")
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT user_id, first_name, last_name, username, status, joined_at, first_seen, last_seen
            FROM members WHERE chat_id=? ORDER BY first_seen
        """, (message.chat.id,)) as cur:
            rows = await cur.fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["user_id", "first_name", "last_name", "username", "status", "joined_at", "first_seen", "last_seen"])
    writer.writerows(rows)
    data = output.getvalue().encode("utf-8-sig")
    await message.answer_document(
        BufferedInputFile(data, filename=f"ftt_members_{message.chat.id}.csv"),
        caption=f"📁 Recorded member directory · {len(rows)} entries",
    )


async def message_tracker(message: Message) -> None:
    if message.chat.type not in {"group", "supergroup"} or not message.from_user:
        return
    user = message.from_user
    if user.is_bot:
        return
    await save_member(message.chat.id, user, status="member")


async def new_members_handler(message: Message, bot: Bot) -> None:
    for user in message.new_chat_members or []:
        if user.is_bot:
            continue
        await save_member(message.chat.id, user, status="member", joined=True)
        await welcome_message(bot, message.chat, user)


async def chat_member_handler(event: ChatMemberUpdated, bot: Bot) -> None:
    user = event.new_chat_member.user
    if user.is_bot:
        return
    status = event.new_chat_member.status
    if status in {ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}:
        await set_status(event.chat.id, user, status.value, )
        if event.old_chat_member.status in {ChatMemberStatus.LEFT, ChatMemberStatus.KICKED}:
            await welcome_message(bot, event.chat, user)
    elif status in {ChatMemberStatus.LEFT, ChatMemberStatus.KICKED}:
        await set_status(event.chat.id, user, "left")


async def callback_handler(query: CallbackQuery, bot: Bot) -> None:
    if not query.message or query.message.chat.type not in {"group", "supergroup"}:
        await query.answer("Open this menu inside a group.", show_alert=True)
        return
    chat_id = query.message.chat.id
    data = query.data or ""
    try:
        if data.startswith("members:"):
            page = int(data.split(":", 1)[1])
            text, markup = await render_members(chat_id, page)
        elif data == "admins":
            text, markup = await admins_text(bot, chat_id), menu_keyboard()
        elif data == "owner":
            text, markup = await owner_text(bot, chat_id), menu_keyboard()
        elif data == "stats":
            text, markup = await stats_text(bot, chat_id), menu_keyboard()
        elif data == "link":
            link = await group_link(bot, query.message.chat)
            text = f'🔗 <b>Group invitation</b>\n\n<a href="{esc(link)}">Open group link</a>' if link else "No invitation link is available. An admin can set one with /setlink."
            markup = menu_keyboard()
        else:
            text = "✨ <b>FTT Group Manager</b>\nChoose what you want to view:"
            markup = menu_keyboard()
        await query.message.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
        await query.answer()
    except (TelegramBadRequest, TelegramForbiddenError, ValueError) as exc:
        log.warning("Callback failed: %s", exc)
        await query.answer("Could not load this section.", show_alert=True)


async def main() -> None:
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Add it to your .env file.")
    await db_init()
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()

    dp.message.register(start_handler, CommandStart())
    dp.message.register(help_handler, Command("help"))
    dp.message.register(welcome_handler, Command("welcome"))
    dp.message.register(members_handler, Command("members"))
    dp.message.register(admins_handler, Command("admins"))
    dp.message.register(owner_handler, Command("owner"))
    dp.message.register(stats_handler, Command("stats"))
    dp.message.register(setlink_handler, Command("setlink"))
    dp.message.register(export_handler, Command("export"))
    dp.chat_member.register(chat_member_handler)
    dp.callback_query.register(callback_handler)
    dp.message.register(message_tracker, F.chat.type.in_({"group", "supergroup"}))

    await bot.delete_webhook(drop_pending_updates=True)
    me = await bot.get_me()
    log.info("Starting @%s", me.username)
    await dp.start_polling(
        bot,
        allowed_updates=dp.resolve_used_update_types(),
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("Bot stopped.")
