from __future__ import annotations

import asyncio
import html
import io
import logging
import os
import subprocess
from functools import lru_cache
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile, CallbackQuery, ChatMemberUpdated, InlineKeyboardButton,
    InlineKeyboardMarkup, Message, ChatJoinRequest, MessageEntity, InputMediaPhoto,
)
from aiogram.enums import MessageEntityType
from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFont

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
DB_PATH = Path(os.getenv("DB_PATH", "data/fytergram.sqlite3"))
GROUP_ID = int(os.getenv("GROUP_ID", "-1006078927572"))
OWNER_IDS = {8870869172, 7614288863, 8032922682}
GROUP_LINK = "https://t.me/+-CNcN1DQbc45NjFl"
PAGE_SIZE = 8
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("fytergram")


def esc(value: str | None) -> str:
    return html.escape(value or "", quote=True)


def name_of(user) -> str:
    return " ".join(x for x in (user.first_name, user.last_name) if x) or (
        f"@{user.username}" if user.username else "Telegram profile"
    )



def welcome_message():
    text = (
        "WELCOME TO FYTERGRAM 💜\n\n"
        "SUBMIT AN APPLICATION TO JOIN 💜\n"
        "BAKI DOGLE LOG STAY AWAY 💜"
    )
    emoji_ids = (
        "5848256284616297541",
        "5449659559788443034",
        "5395755821848083159",
    )
    entities = []
    search_from = 0
    for emoji_id in emoji_ids:
        codepoint_offset = text.index("💜", search_from)
        offset = len(text[:codepoint_offset].encode("utf-16-le")) // 2
        entities.append(MessageEntity(
            type=MessageEntityType.CUSTOM_EMOJI,
            offset=offset,
            length=2,
            custom_emoji_id=emoji_id,
        ))
        search_from = codepoint_offset + 1
    return text, entities


def main_menu(can_leave: bool = False) -> InlineKeyboardMarkup:
    first_button = (
        InlineKeyboardButton(text="🚪 LEAVE DIRECTORY", callback_data="leave:confirm", style="danger")
        if can_leave else
        InlineKeyboardButton(text="📝 Send application to join Fytergram", callback_data="apply", style="primary")
    )
    return InlineKeyboardMarkup(inline_keyboard=[
        [first_button],
        [InlineKeyboardButton(text="FYTERS", callback_data="poster", style="primary", icon_custom_emoji_id="5294367118756684504")],
        [InlineKeyboardButton(text="ℹ️ About Fytergram", callback_data="about")],
        [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
    ])


def owner_menu(can_leave: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="FYTERS", callback_data="poster", style="primary", icon_custom_emoji_id="5294367118756684504")],
        [InlineKeyboardButton(text="🛠 Manage members", callback_data="manage", style="primary")],
        [InlineKeyboardButton(text="ℹ️ About Fytergram", callback_data="about")],
    ]
    if can_leave:
        rows.insert(0, [InlineKeyboardButton(text="🚪 LEAVE FG", callback_data="leave:confirm", style="danger")])
    rows.append([InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def review_keyboard(app_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Accept", callback_data=f"review:yes:{app_id}", style="success"),
            InlineKeyboardButton(text="❌ Decline", callback_data=f"review:no:{app_id}", style="danger"),
        ],
        [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
    ])


async def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS members(
          user_id INTEGER PRIMARY KEY, first_name TEXT, last_name TEXT,
          username TEXT, status TEXT DEFAULT 'member', last_seen TEXT
        );
        CREATE TABLE IF NOT EXISTS applications(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
          applicant_name TEXT NOT NULL, username TEXT, message TEXT,
          photo_file_id TEXT, status TEXT DEFAULT 'pending',
          created_at TEXT NOT NULL, reviewer_id INTEGER, reviewed_at TEXT,
          application_number INTEGER
        );
        CREATE TABLE IF NOT EXISTS sessions(
          user_id INTEGER PRIMARY KEY, awaiting_application INTEGER DEFAULT 0,
          awaiting_member_search INTEGER DEFAULT 0,
          search_prompt_message_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS bot_users(
          user_id INTEGER PRIMARY KEY, first_name TEXT, last_name TEXT,
          username TEXT, photo_file_id TEXT, started_at TEXT NOT NULL,
          last_updated TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS directory_exclusions(
          user_id INTEGER PRIMARY KEY, removed_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS application_sequence(
          singleton INTEGER PRIMARY KEY CHECK(singleton=1),
          next_number INTEGER NOT NULL
        );
        INSERT OR IGNORE INTO application_sequence(singleton,next_number) VALUES(1,1);
        """)
        app_columns = await (await db.execute("PRAGMA table_info(applications)")).fetchall()
        if "application_number" not in {row[1] for row in app_columns}:
            await db.execute("ALTER TABLE applications ADD COLUMN application_number INTEGER")
        columns = await (await db.execute("PRAGMA table_info(sessions)")).fetchall()
        if "awaiting_member_search" not in {row[1] for row in columns}:
            await db.execute("ALTER TABLE sessions ADD COLUMN awaiting_member_search INTEGER DEFAULT 0")
        if "search_prompt_message_id" not in {row[1] for row in columns}:
            await db.execute("ALTER TABLE sessions ADD COLUMN search_prompt_message_id INTEGER")
        await db.commit()


async def save_bot_user(bot: Bot, user):
    photo_id = None
    try:
        photos = await bot.get_user_profile_photos(user.id, limit=1)
        if photos.total_count and photos.photos and photos.photos[0]:
            photo_id = photos.photos[0][-1].file_id
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        log.info("Could not fetch profile photo for %s: %s", user.id, exc)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT INTO bot_users(user_id,first_name,last_name,username,photo_file_id,started_at,last_updated)
        VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET
          first_name=excluded.first_name,last_name=excluded.last_name,
          username=excluded.username,
          photo_file_id=COALESCE(excluded.photo_file_id,bot_users.photo_file_id),
          last_updated=excluded.last_updated
        """, (user.id, user.first_name or "", user.last_name or "",
              user.username or "", photo_id, now, now))
        await db.commit()


async def save_member(user, status="member"):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT INTO members(user_id,first_name,last_name,username,status,last_seen)
        VALUES(?,?,?,?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET
          first_name=excluded.first_name,last_name=excluded.last_name,
          username=excluded.username,status=excluded.status,last_seen=excluded.last_seen
        """, (user.id, user.first_name or "", user.last_name or "", user.username or "",
              status, datetime.now(timezone.utc).isoformat(timespec="seconds")))
        await db.commit()


async def set_waiting(user_id: int, waiting: bool):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT INTO sessions(user_id,awaiting_application) VALUES(?,?)
        ON CONFLICT(user_id) DO UPDATE SET awaiting_application=excluded.awaiting_application
        """, (user_id, int(waiting)))
        await db.commit()


async def is_waiting(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT awaiting_application FROM sessions WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        await cur.close()
    return bool(row and row[0])


async def set_member_search(user_id: int, waiting: bool, prompt_message_id: int | None = None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT INTO sessions(user_id,awaiting_application,awaiting_member_search,search_prompt_message_id)
        VALUES(?,0,?,?)
        ON CONFLICT(user_id) DO UPDATE SET
          awaiting_member_search=excluded.awaiting_member_search,
          search_prompt_message_id=excluded.search_prompt_message_id
        """, (user_id, int(waiting), prompt_message_id if waiting else None))
        await db.commit()


async def get_member_search_prompt(user_id: int) -> int | None:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT search_prompt_message_id FROM sessions WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        await cur.close()
    return row[0] if row and row[0] else None


async def is_member_searching(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT awaiting_member_search FROM sessions WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        await cur.close()
    return bool(row and row[0])


async def reviewers(bot: Bot) -> set[int]:
    # Bot administration and application notifications are restricted to the
    # three explicitly configured owners. Telegram group admins are directory
    # entries only; they do not receive bot-admin permissions or applications.
    return set(OWNER_IDS)


def is_owner(user_id: int) -> bool:
    return user_id in OWNER_IDS


@lru_cache(maxsize=4096)
def _font_for_character(codepoint: int, size: int):
    """Ask fontconfig for a font that actually contains this Unicode character."""
    try:
        result = subprocess.run(
            ["fc-match", "-f", "%{file}", f":charset={codepoint:04x}"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        path = result.stdout.strip()
        if result.returncode == 0 and path and Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                pass
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def draw_centered_unicode_text(draw, center_x: int, center_y: int, value: str,
                               size: int, fill: str, fallback_font):
    """Render mixed-script/stylized names using per-character font fallback."""
    glyphs = []
    total_width = 0
    for character in value:
        font = _font_for_character(ord(character), size) or fallback_font
        try:
            glyph_width = draw.textlength(character, font=font)
        except Exception:
            font = fallback_font
            glyph_width = draw.textlength(character, font=font)
        glyphs.append((character, font, glyph_width))
        total_width += glyph_width
    x = center_x - total_width / 2
    for character, font, glyph_width in glyphs:
        draw.text((round(x), center_y), character, font=font, fill=fill, anchor="mm")
        x += glyph_width


async def has_accepted_application(bot: Bot, user_id: int) -> bool:
    """Accepted application grants directory eligibility regardless of group membership."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            """
            SELECT 1
            FROM applications a
            WHERE a.user_id=? AND a.status='accepted'
              AND NOT EXISTS (
                  SELECT 1 FROM directory_exclusions d WHERE d.user_id=a.user_id
              )
            LIMIT 1
            """,
            (user_id,),
        )
        row = await cur.fetchone()
        await cur.close()
    return row is not None


async def group_membership_label(bot: Bot, user_id: int) -> str:
    try:
        member = await bot.get_chat_member(GROUP_ID, user_id)
        if member.status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR):
            return "✅ Currently in Fytergram group"
        if member.status == ChatMemberStatus.RESTRICTED and getattr(member, "is_member", False):
            return "✅ Currently in Fytergram group (restricted)"
        return "❌ Not currently in Fytergram group"
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        log.info("Could not check group membership for %s: %s", user_id, exc)
        return "⚠️ Group membership could not be verified"


async def send_application(bot: Bot, message: Message):
    user = message.from_user
    if not user:
        return
    await save_bot_user(bot, user)
    membership_label = await group_membership_label(bot, user.id)
    if not (message.text or message.caption or message.photo):
        await message.answer("Please send one text message, or one photo with a caption, as your application.")
        return
    text = message.text or message.caption or "(No written message)"
    photo_id = message.photo[-1].file_id if message.photo else None
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute("SELECT next_number FROM application_sequence WHERE singleton=1")
        sequence_row = await cur.fetchone()
        await cur.close()
        app_number = sequence_row[0] if sequence_row else 1
        await db.execute("UPDATE application_sequence SET next_number=? WHERE singleton=1", (app_number + 1,))
        cur = await db.execute("""
          INSERT INTO applications(user_id,applicant_name,username,message,photo_file_id,created_at,application_number)
          VALUES(?,?,?,?,?,?,?)
        """, (user.id, name_of(user), user.username or "", text,
              photo_id, datetime.now(timezone.utc).isoformat(timespec="seconds"), app_number))
        app_id = cur.lastrowid
        await db.commit()
    await set_waiting(user.id, False)
    card = (
        "📨 <b>NEW FYTERGRAM APPLICATION</b>\n\n"
        f"👤 Applicant: <a href=\"tg://user?id={user.id}\">{esc(name_of(user))}</a>\n"
        f"🔗 Profile: <a href=\"tg://user?id={user.id}\">{'@' + esc(user.username) if user.username else 'Open Telegram profile'}</a>\n"
        "🤖 Bot registration: <b>Registered</b>\n"
        f"👥 Group membership: <b>{esc(membership_label)}</b>\n\n"
        f"💬 <b>Application message</b>\n{esc(text)}\n\n"
        f"Application: <b>#{app_number}</b>"
    )
    delivered = 0
    for reviewer_id in await reviewers(bot):
        try:
            if photo_id:
                await bot.send_photo(reviewer_id, photo_id, caption=card, reply_markup=review_keyboard(app_id), parse_mode=ParseMode.HTML)
            else:
                await bot.send_message(reviewer_id, card, reply_markup=review_keyboard(app_id))
            delivered += 1
        except (TelegramForbiddenError, TelegramBadRequest) as exc:
            log.info("Reviewer %s has not opened the bot or cannot receive DMs: %s", reviewer_id, exc)
    if delivered:
        await message.answer(
            "✅ <b>Your application has been submitted.</b>\n\n"
            "Fytergram reviewers have been notified. You will receive a message when a decision is made.",
            reply_markup=main_menu(),
        )
    else:
        await message.answer(
            "Your application was saved, but no reviewer could be reached. "
            "The Fytergram owners must each open this bot and press /start once."
        )


async def application_review(query: CallbackQuery, bot: Bot, decision: str, app_id: int):
    reviewer = query.from_user.id
    if not is_owner(reviewer):
        await query.answer("Only Fytergram owners can accept or decline applications.", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT user_id,applicant_name,status,application_number FROM applications WHERE id=?", (app_id,)
        )
        row = await cur.fetchone()
        await cur.close()
        if not row:
            await query.answer("Application not found.", show_alert=True)
            return
        user_id, applicant_name, status, app_number = row
        if status != "pending":
            await query.answer(f"This application was already {status}.", show_alert=True)
            return
        new_status = "accepted" if decision == "yes" else "declined"
        await db.execute(
            "UPDATE applications SET status=?,reviewer_id=?,reviewed_at=? WHERE id=? AND status='pending'",
            (new_status, reviewer, datetime.now(timezone.utc).isoformat(timespec="seconds"), app_id),
        )
        if decision == "yes":
            # Rejoining is possible only after a fresh application is accepted.
            await db.execute("DELETE FROM directory_exclusions WHERE user_id=?", (user_id,))
        await db.commit()
    if decision == "yes":
        await sync_accepted_members(bot)
    try:
        if decision == "yes":
            await bot.send_message(
                user_id,
                "🎉 <b>Your Fytergram application has been accepted!</b>\n\n"
                f"Join the community here: {GROUP_LINK}",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="🚀 Join Fytergram", url=GROUP_LINK, style="primary")
                ]]),
            )
        else:
            await bot.send_message(
                user_id,
                "Thank you for applying to Fytergram. Unfortunately, your application was not accepted this time."
            )
    except (TelegramForbiddenError, TelegramBadRequest):
        pass
    await query.answer("Decision saved.")
    if query.message:
        result_line = (
            f"\n\nApplication #{app_number if app_number is not None else 'legacy'}: "
            f"<b>{new_status.upper()}</b> by <a href=\"tg://user?id={reviewer}\">reviewer</a>."
        )
        try:
            if query.message.photo:
                await query.message.edit_caption(
                    caption=(query.message.caption or "") + result_line,
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")]
                    ]),
                )
            else:
                await query.message.edit_text(
                    (query.message.text or "") + result_line,
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")]
                    ]),
                )
        except TelegramBadRequest:
            pass


async def sync_accepted_members(bot: Bot):
    """Ensure every applicant with an accepted application appears in the directory."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
          SELECT a.user_id,
                 COALESCE(NULLIF(bu.first_name,''), a.applicant_name, '') AS first_name,
                 COALESCE(bu.last_name,'') AS last_name,
                 COALESCE(NULLIF(bu.username,''), a.username, '') AS username
          FROM applications a
          LEFT JOIN bot_users bu ON bu.user_id = a.user_id
          WHERE a.status='accepted'
            AND a.id = (
              SELECT MAX(a2.id) FROM applications a2
              WHERE a2.user_id = a.user_id AND a2.status='accepted'
            )
            AND a.user_id NOT IN (SELECT user_id FROM directory_exclusions)
        """)
        accepted_users = await cur.fetchall()
        await cur.close()

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for user_id, first_name, last_name, username in accepted_users:
            await db.execute("""
              INSERT INTO members(user_id,first_name,last_name,username,status,last_seen)
              VALUES(?,?,?,?,?,?)
              ON CONFLICT(user_id) DO UPDATE SET
                first_name=excluded.first_name,
                last_name=excluded.last_name,
                username=excluded.username,
                last_seen=excluded.last_seen
            """, (user_id, first_name, last_name, username, "approved", now))
        await db.commit()

    log.info("Directory sync: added/updated %s accepted applicants", len(accepted_users))


def poster_navigation(page: int, total_pages: int, origin_id: int) -> InlineKeyboardMarkup:
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Previous", callback_data=f"poster:{page-1}:{origin_id}", style="primary"))
    nav.append(InlineKeyboardButton(text=f"{page+1}/{total_pages}", callback_data="poster:noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="Next ➡️", callback_data=f"poster:{page+1}:{origin_id}", style="primary"))
    return InlineKeyboardMarkup(inline_keyboard=[
        nav,
        [InlineKeyboardButton(text="↩️ Back to menu", callback_data=f"poster:back:{origin_id}", style="primary")],
        [InlineKeyboardButton(text="✖️ Close", callback_data=f"poster:close:{origin_id}", style="danger")],
    ])


async def member_poster(bot: Bot, page: int = 0):
    await sync_accepted_members(bot)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
          SELECT m.user_id,
                 COALESCE(NULLIF(bu.first_name,''),m.first_name) AS first_name,
                 COALESCE(NULLIF(bu.last_name,''),m.last_name) AS last_name,
                 COALESCE(NULLIF(bu.username,''),m.username) AS username,
                 m.status AS status,
                 COALESCE(bu.last_updated,m.last_seen,'') AS sort_time
          FROM members m
          LEFT JOIN bot_users bu ON bu.user_id=m.user_id
          WHERE m.user_id NOT IN (SELECT user_id FROM directory_exclusions)
            AND EXISTS (
              SELECT 1 FROM applications a
              WHERE a.user_id=m.user_id
                AND a.status='accepted'
            )
          ORDER BY sort_time DESC, first_name COLLATE NOCASE
        """)
        all_members = await cur.fetchall()
        await cur.close()

        cur = await db.execute("SELECT user_id FROM directory_exclusions")
        excluded_ids = {row[0] for row in await cur.fetchall()}
        await cur.close()

    # Include every current Telegram group admin, even without an accepted application.
    # Respect a user's explicit choice to hide their profile from the directory.
    try:
        group_admins = await bot.get_chat_administrators(GROUP_ID)
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        log.warning("Could not fetch group admins for FYTERS poster: %s", exc)
        group_admins = []

    member_rows = {row[0]: list(row) for row in all_members}
    for admin in group_admins:
        admin_user = admin.user
        if admin_user.is_bot:
            continue
        uid = admin_user.id
        if uid in excluded_ids:
            continue
        if uid in member_rows:
            member_rows[uid][4] = "admin"
        else:
            member_rows[uid] = [
                uid,
                admin_user.first_name or "",
                admin_user.last_name or "",
                admin_user.username or "",
                "admin",
                "",
            ]

    all_members = sorted(
        member_rows.values(),
        key=lambda row: (row[5] or "", row[1].casefold(), row[0]),
        reverse=True,
    )

    page_size = 48
    total_count = len(all_members)
    total_pages = max(1, (total_count + page_size - 1) // page_size)
    page = max(0, min(page, total_pages - 1))
    members = all_members[page * page_size:(page + 1) * page_size]

    width, card_w, card_h, gap = 1200, 260, 230, 22
    cols = 4
    rows = max(1, (len(members) + cols - 1) // cols)
    height = 260 + rows * (card_h + gap) + 70
    canvas = Image.new("RGB", (width, height), "#100d25")
    draw = ImageDraw.Draw(canvas)
    try:
        title_font = ImageFont.truetype("DejaVuSans-Bold.ttf", 58)
        name_font = ImageFont.truetype("DejaVuSans.ttf", 22)
        small_font = ImageFont.truetype("DejaVuSans.ttf", 16)
    except OSError:
        title_font, name_font, small_font = ImageFont.load_default(), ImageFont.load_default(), ImageFont.load_default()
    draw.text((width // 2, 58), "FYTERGRAM", font=title_font, fill="#ffffff", anchor="mm")
    draw.text((width // 2, 132), f"COMMUNITY DIRECTORY  •  {total_count} LISTED", font=small_font, fill="#b9a9ff", anchor="mm")
    draw.text((width // 2, 158), f"PAGE {page + 1} OF {total_pages}", font=small_font, fill="#8c7cc8", anchor="mm")
    if not members:
        draw.text((width // 2, 280), "No approved members yet. Users appear after their application is accepted.", font=name_font, fill="#ffffff", anchor="mm")
    for i, (uid, first, last, username, member_status, sort_time) in enumerate(members):
        x = 35 + (i % cols) * (card_w + 18)
        y = 190 + (i // cols) * (card_h + gap)
        draw.rounded_rectangle((x, y, x + card_w, y + card_h), radius=22, fill="#211a42", outline="#51418a", width=2)
        avatar = None
        try:
            photos = await bot.get_user_profile_photos(uid, limit=1)
            if photos.total_count:
                file = await bot.get_file(photos.photos[0][-1].file_id)
                raw = io.BytesIO()
                await bot.download_file(file.file_path, raw)
                raw.seek(0)
                avatar = Image.open(raw).convert("RGB").resize((112, 112))
        except Exception:
            avatar = None
        if avatar:
            mask = Image.new("L", (112, 112), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, 112, 112), fill=255)
            canvas.paste(avatar, (x + 74, y + 18), mask)
        else:
            draw.ellipse((x + 74, y + 18, x + 186, y + 130), fill="#55438e")
            initials = "".join(part[0] for part in (first + " " + last).split() if part)[:2].upper() or "?"
            draw.text((x + 130, y + 74), initials, font=name_font, fill="#ffffff", anchor="mm")
        full = " ".join(v for v in (first, last) if v) or (f"@{username}" if username else "Telegram profile")
        if member_status == "admin":
            admin_suffix = " (Admin)"
            max_name_chars = 22 - len(admin_suffix)
            display_name = full[:max_name_chars].rstrip() + admin_suffix
        else:
            display_name = full[:22]
        draw_centered_unicode_text(
            draw, x + card_w // 2, y + 157, display_name, 22, "#ffffff", name_font
        )
        handle = f"@{username}" if username else f"ID {uid}"
        if member_status == "admin":
            state, state_color = "GROUP ADMIN", "#ffcf80"
        elif member_status == "bot_registered":
            state, state_color = "BOT REGISTERED", "#8dc7ff"
        elif member_status == "approved":
            state, state_color = "APPLICATION ACCEPTED", "#8ce0b0"
        elif member_status in ("left", "kicked"):
            state, state_color = "LEFT GROUP", "#ff9b9b"
        else:
            state, state_color = "GROUP MEMBER", "#8ce0b0"
        draw.text((x + card_w // 2, y + 190), ("@" + username if username else "TELEGRAM PROFILE")[:24], font=small_font, fill="#b9a9ff", anchor="mm")
        draw.text((x + card_w // 2, y + 214), state, font=small_font, fill=state_color, anchor="mm")
    out = io.BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    return BufferedInputFile(out.getvalue(), filename=f"fytergram_members_{page+1}.png"), page, total_pages, total_count


def manage_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Browse directory", callback_data="manage", style="primary")],
        [InlineKeyboardButton(text="🔎 Search member", callback_data="manage:search", style="primary")],
        [InlineKeyboardButton(text="♻️ Restore excluded member", callback_data="manage:excluded", style="success")],
        [InlineKeyboardButton(text="✖️ Close", callback_data="manage:cancelled", style="danger")],
    ])


async def show_manage_list(message: Message, bot: Bot, page: int = 0, excluded: bool = False):
    if not excluded:
        await sync_accepted_members(bot)
    async with aiosqlite.connect(DB_PATH) as db:
        if excluded:
            cur = await db.execute("""
                SELECT d.user_id, COALESCE(b.first_name,m.first_name,''), COALESCE(b.last_name,m.last_name,''),
                       COALESCE(b.username,m.username,'')
                FROM directory_exclusions d
                LEFT JOIN bot_users b ON b.user_id=d.user_id
                LEFT JOIN members m ON m.user_id=d.user_id
                ORDER BY d.removed_at DESC
            """)
        else:
            cur = await db.execute("""
                SELECT m.user_id,COALESCE(NULLIF(b.first_name,''),m.first_name),
                       COALESCE(NULLIF(b.last_name,''),m.last_name),
                       COALESCE(NULLIF(b.username,''),m.username)
                FROM members m LEFT JOIN bot_users b ON b.user_id=m.user_id
                WHERE m.user_id NOT IN (SELECT user_id FROM directory_exclusions)
                  AND EXISTS (
                    SELECT 1 FROM applications a
                    WHERE a.user_id=m.user_id
                      AND a.status='accepted'
                  )
                ORDER BY COALESCE(b.last_updated,m.last_seen,'') DESC
            """)
        rows = await cur.fetchall()
        await cur.close()
    page_size = 8
    total = len(rows)
    pages = max(1, (total + page_size - 1) // page_size)
    page = max(0, min(page, pages - 1))
    shown = rows[page * page_size:(page + 1) * page_size]
    buttons = []
    for offset, (uid, first, last, username) in enumerate(shown, start=page * page_size + 1):
        display = " ".join(x for x in (first, last) if x) or (f"@{username}" if username else "Telegram profile")
        if len(display) > 30:
            display = display[:27] + "..."
        action = "restore" if excluded else "select"
        buttons.append([InlineKeyboardButton(text=f"{offset}. {display}", callback_data=(f"manage:excludedselect:{uid}" if excluded else f"manage:select:{uid}"), style=("success" if excluded else "primary"))])
    if pages > 1:
        nav = []
        if page:
            nav.append(InlineKeyboardButton(text="⬅️ Previous", callback_data=(f"manage:excludedpage:{page-1}" if excluded else f"manage:page:{page-1}"), style="primary"))
        nav.append(InlineKeyboardButton(text=f"{page+1}/{pages}", callback_data="manage:noop"))
        if page + 1 < pages:
            nav.append(InlineKeyboardButton(text="Next ➡️", callback_data=(f"manage:excludedpage:{page+1}" if excluded else f"manage:page:{page+1}"), style="primary"))
        buttons.append(nav)
    if excluded:
        title = f"♻️ <b>Excluded members</b> — {total} total\nTap a member to restore them."
        buttons.append([InlineKeyboardButton(text="↩️ Back", callback_data="manage")])
    else:
        title = f"🛠 Manage Members — {total} listed\nClick on any member to manage Him/Her"
        buttons.extend([
            [InlineKeyboardButton(text="🔎 Search", callback_data="manage:search", style="primary")],
            [InlineKeyboardButton(text="♻️ Restore excluded", callback_data="manage:excluded", style="success")],
        ])
    if not shown:
        title += "\n\nNo members found."
    if not excluded:
        buttons.append([InlineKeyboardButton(text="↩️ Back to menu", callback_data="home", style="primary")])
    buttons.append([InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")])
    await message.edit_text(title, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


async def show_member_actions(message: Message, bot: Bot, uid: int, excluded_view: bool = False):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            SELECT COALESCE(b.first_name,m.first_name,''),COALESCE(b.last_name,m.last_name,''),
                   COALESCE(b.username,m.username,'')
            FROM (SELECT ? AS user_id) x
            LEFT JOIN bot_users b ON b.user_id=x.user_id
            LEFT JOIN members m ON m.user_id=x.user_id
        """, (uid,))
        row = await cur.fetchone()
        await cur.close()
        cur = await db.execute("SELECT 1 FROM directory_exclusions WHERE user_id=?", (uid,))
        excluded = await cur.fetchone()
        await cur.close()
    name = " ".join(x for x in (row[0], row[1]) if x) if row else ""
    if not name and row and row[2]:
        name = "@" + row[2]
    name = name or "Telegram profile"
    group_state = await group_membership_label(bot, uid)
    if excluded or excluded_view:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="♻️ Restore to Directory", callback_data=f"manage:restore:{uid}", style="success")],
            [InlineKeyboardButton(text="↩️ Back", callback_data="manage:excluded")],
            [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
        ])
    else:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Remove from Directory", callback_data=f"manage:remove:{uid}", style="danger")],
            [InlineKeyboardButton(text="🚫 Remove from Telegram group", callback_data=f"manage:groupask:{uid}", style="danger")],
            [InlineKeyboardButton(text="↩️ Back", callback_data="manage", style="primary")],
            [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
        ])
    await message.edit_text(
        f"👤 <a href=\"tg://user?id={uid}\"><b>{esc(name)}</b></a>\n{esc(group_state)}\n\n"
        "This profile is linked to the person's Telegram account.",
        reply_markup=kb,
    )


async def show_member_search(message: Message, bot: Bot, term: str, prompt_message_id: int | None = None):
    await sync_accepted_members(bot)
    like = f"%{term.lstrip('@')}%"
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            SELECT x.user_id,COALESCE(NULLIF(b.first_name,''),m.first_name,''),
                   COALESCE(NULLIF(b.last_name,''),m.last_name,''),
                   COALESCE(NULLIF(b.username,''),m.username,''),
                   CASE WHEN d.user_id IS NULL THEN 0 ELSE 1 END
            FROM (
                SELECT user_id FROM members
                UNION SELECT user_id FROM directory_exclusions
            ) x
            LEFT JOIN bot_users b ON b.user_id=x.user_id
            LEFT JOIN members m ON m.user_id=x.user_id
            LEFT JOIN directory_exclusions d ON d.user_id=x.user_id
            WHERE (d.user_id IS NOT NULL OR EXISTS (
                SELECT 1 FROM applications a
                WHERE a.user_id=x.user_id AND a.status='accepted'
            ))
              AND (
                CAST(x.user_id AS TEXT)=?
                OR b.first_name LIKE ? OR b.last_name LIKE ? OR b.username LIKE ?
                OR m.first_name LIKE ? OR m.last_name LIKE ? OR m.username LIKE ?
              )
            ORDER BY b.last_updated DESC LIMIT 20
        """, (term, like, like, like, like, like, like))
        rows = await cur.fetchall()
        await cur.close()
    buttons = []
    for uid, first, last, username, excluded in rows:
        display = " ".join(x for x in (first, last) if x) or (f"@{username}" if username else "Telegram profile")
        action = "restore" if excluded else "select"
        buttons.append([InlineKeyboardButton(text=("♻️ " if excluded else "👤 ") + display[:40], callback_data=f"manage:{action}:{uid}", style=("success" if excluded else "primary"))])
    buttons.extend([
        [InlineKeyboardButton(text="↩️ Back", callback_data="manage", style="primary")],
        [InlineKeyboardButton(text="↩️ Main menu", callback_data="home")],
        [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
    ])
    try:
        await bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=prompt_message_id or message.message_id,
            text=f"🔎 <b>Search results</b> for <code>{esc(term)}</code>\nFound: {len(rows)} (maximum 20 shown).",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )
    except TelegramBadRequest:
        await message.answer(
            f"🔎 <b>Search results</b> for <code>{esc(term)}</code>\nFound: {len(rows)} (maximum 20 shown).",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )

async def start_handler(message: Message):
    user = message.from_user
    if not user:
        return
    await save_bot_user(message.bot, user)
    can_leave = await has_accepted_application(message.bot, user.id)
    if user.id in await reviewers(message.bot):
        welcome_owner_text = (
            "WELCOME OWNER 💜\n\n"
            "You can review applications, manage members."
        )
        await message.answer(
            welcome_owner_text,
            parse_mode=None,
            entities=[
                MessageEntity(
                    type=MessageEntityType.CUSTOM_EMOJI,
                    offset=14,
                    length=2,
                    custom_emoji_id="5204348809005512101",
                ),
            ],
            reply_markup=owner_menu(can_leave=can_leave),
        )
    else:
        welcome_text, welcome_entities = welcome_message()
        await message.answer(
            welcome_text,
            parse_mode=None,
            entities=welcome_entities,
            reply_markup=main_menu(can_leave=can_leave),
        )

async def group_start(message: Message):
    await message.answer(
        "💜 <b>FYTERGRAM</b>\nChoose an option:",
        reply_markup=main_menu(),
    )


async def show_home(message: Message, bot: Bot, user_id: int):
    can_leave = await has_accepted_application(bot, user_id)
    if user_id in await reviewers(bot):
        await message.edit_text(
            "WELCOME OWNER 💜\n\nYou can review applications and manage members.",
            reply_markup=owner_menu(can_leave=can_leave),
        )
    else:
        welcome_text, welcome_entities = welcome_message()
        await message.edit_text(
            welcome_text,
            entities=welcome_entities,
            parse_mode=None,
            reply_markup=main_menu(can_leave=can_leave),
        )


async def callback_handler(query: CallbackQuery, bot: Bot):
    data = query.data or ""
    message = query.message
    if not message:
        await query.answer()
        return

    if data == "home":
        if await is_waiting(query.from_user.id):
            await set_waiting(query.from_user.id, False)
        if await is_member_searching(query.from_user.id):
            await set_member_search(query.from_user.id, False)
        await query.answer()
        await show_home(message, bot, query.from_user.id)

    elif data == "close":
        if await is_waiting(query.from_user.id):
            await set_waiting(query.from_user.id, False)
        if await is_member_searching(query.from_user.id):
            await set_member_search(query.from_user.id, False)
        await query.answer("Closed.")
        try:
            await message.edit_text("Closed.", reply_markup=None)
        except TelegramBadRequest:
            await message.edit_reply_markup(reply_markup=None)

    elif data == "apply":
        if await has_accepted_application(bot, query.from_user.id):
            await query.answer("You're already an accepted Fytergram member.", show_alert=True)
            await message.edit_text(
                "You're already a Fytergram member.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="↩️ Back", callback_data="home")],
                    [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
                ]),
            )
            return
        await set_waiting(query.from_user.id, True)
        await query.answer()
        await message.edit_text(
            "📝 <b>Send your Fytergram application now.</b>\n\n"
            "Send one message explaining why you would like to join. "
            "You may send text, or one photo with a caption.\n\n"
            "Your message will be shared with the Fytergram owner and current admins.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="↩️ Back to menu", callback_data="home")],
                [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
            ]),
        )

    elif data == "leave:confirm":
        if not await has_accepted_application(bot, query.from_user.id):
            await query.answer("Only users with an accepted application can leave the directory.", show_alert=True)
            return
        await query.answer()
        await message.edit_text(
            "⚠️ <b>Leave the FYTERS bot directory?</b>\n\n"
            "Your profile will be hidden from the bot's FYTERS list. "
            "You will remain in the actual Fytergram Telegram group.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Yes, hide my directory profile", callback_data="leave:yes", style="danger")],
                [InlineKeyboardButton(text="↩️ Back", callback_data="home", style="primary")],
                [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
            ]),
        )

    elif data == "leave:no":
        await query.answer("Leaving cancelled.")
        await show_home(message, bot, query.from_user.id)

    elif data == "leave:yes":
        user_id = query.from_user.id
        if not await has_accepted_application(bot, user_id):
            await query.answer("Only users with an accepted application can leave the directory.", show_alert=True)
            return
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT OR REPLACE INTO directory_exclusions(user_id,removed_at) VALUES(?,?)",
                (user_id, datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
            await db.commit()
        await query.answer("Removed from the FYTERS bot directory.")
        await message.edit_text(
            "🚪 <b>You have left the FYTERS bot directory.</b>\n\n"
            "Your profile is hidden from the bot's list. "
            "Your membership in the actual Fytergram Telegram group is unchanged.",
            reply_markup=main_menu(),
        )

    elif data == "poster":
        await query.answer("Preparing the member directory…")
        origin_id = message.message_id
        try:
            await message.edit_text(
                "💜 <b>FYTERGRAM MEMBERS</b>\nThe directory is displayed in the image below."
            )
            poster, page, total_pages, total_count = await member_poster(bot, 0)
            await bot.send_photo(
                chat_id=message.chat.id,
                photo=poster,
                caption=f"FYTERGRAM MEMBERS 💜\n{total_count} listed",
                reply_markup=poster_navigation(page, total_pages, origin_id),
            )
        except Exception:
            log.exception("Member poster failed")
            await message.edit_text(
                "Could not create the member directory right now.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="↩️ Back to menu", callback_data="home")],
                    [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
                ]),
            )

    elif data == "poster:noop":
        await query.answer()

    elif data.startswith("poster:back:") or data.startswith("poster:close:"):
        origin_id = int(data.rsplit(":", 1)[1])
        await query.answer("Back to menu." if data.startswith("poster:back:") else "Closed.")
        try:
            await message.delete()
        except TelegramBadRequest:
            pass
        try:
            if data.startswith("poster:back:"):
                is_reviewer = query.from_user.id in await reviewers(bot)
                if is_reviewer:
                    back_text = "WELCOME OWNER 💜\n\nYou can review applications and manage members."
                    back_entities = None
                else:
                    back_text, back_entities = welcome_message()
                await bot.edit_message_text(
                    chat_id=message.chat.id,
                    message_id=origin_id,
                    text=back_text,
                    entities=back_entities,
                    parse_mode=None,
                    reply_markup=(owner_menu(can_leave=await has_accepted_application(bot, query.from_user.id))
                                  if is_reviewer
                                  else main_menu(can_leave=await has_accepted_application(bot, query.from_user.id))),
                )
            else:
                await bot.edit_message_text(
                    chat_id=message.chat.id, message_id=origin_id, text="Closed.", reply_markup=None
                )
        except TelegramBadRequest:
            pass

    elif data.startswith("poster:"):
        parts = data.split(":")
        if len(parts) != 3:
            await query.answer("Invalid page.", show_alert=True)
            return
        page, origin_id = int(parts[1]), int(parts[2])
        await query.answer("Loading page…")
        try:
            poster, page, total_pages, total_count = await member_poster(bot, page)
            await message.edit_media(
                media=InputMediaPhoto(
                    media=poster,
                    caption=f"FYTERGRAM MEMBERS 💜\n{total_count} listed",
                ),
                reply_markup=poster_navigation(page, total_pages, origin_id),
            )
        except Exception:
            log.exception("Member poster page failed")
            await query.answer("Could not load this page.", show_alert=True)

    elif data == "manage" or data.startswith("manage:page:") or data == "manage:excluded" or data.startswith("manage:excludedpage:"):
        if query.from_user.id not in await reviewers(bot):
            await query.answer("Only the bot owner and current group admins can manage members.", show_alert=True)
            return
        await query.answer()
        if data == "manage:excluded" or data.startswith("manage:excludedpage:"):
            page = int(data.rsplit(":", 1)[1]) if data.startswith("manage:excludedpage:") else 0
            await show_manage_list(message, bot, page, excluded=True)
        else:
            page = int(data.rsplit(":", 1)[1]) if data.startswith("manage:page:") else 0
            await show_manage_list(message, bot, page)

    elif data == "manage:noop":
        await query.answer()

    elif data == "manage:search":
        if query.from_user.id not in await reviewers(bot):
            await query.answer("Not authorized.", show_alert=True)
            return
        await query.answer()
        await message.edit_text(
            "🔎 <b>Search members</b>\nSend a name, @username, or Telegram ID.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="↩️ Back", callback_data="manage:cancel")],
                [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
            ]),
        )
        await set_member_search(query.from_user.id, True, message.message_id)

    elif data == "manage:cancel":
        await set_member_search(query.from_user.id, False)
        await query.answer("Search cancelled.")
        await show_manage_list(message, bot)

    elif data.startswith("manage:select:") or data.startswith("manage:excludedselect:"):
        if query.from_user.id not in await reviewers(bot):
            await query.answer("Not authorized.", show_alert=True)
            return
        excluded_view = data.startswith("manage:excludedselect:")
        uid = int(data.rsplit(":", 1)[1])
        await query.answer()
        await show_member_actions(message, bot, uid, excluded_view=excluded_view)

    elif data.startswith("manage:remove:"):
        if not is_owner(query.from_user.id):
            await query.answer("Only Fytergram owners can remove members.", show_alert=True)
            return
        uid = int(data.rsplit(":", 1)[1])
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT OR REPLACE INTO directory_exclusions(user_id,removed_at) VALUES(?,?)",
                (uid, datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
            await db.commit()
        await query.answer("Removed from directory.")
        await message.edit_text(
            f"✅ <a href=\"tg://user?id={uid}\">Member</a> hidden from FYTERS. "
            "Their Telegram group membership was not changed.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="↩️ Back to Manage Members", callback_data="manage", style="primary")],
                [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
            ]),
        )

    elif data.startswith("manage:restore:"):
        if query.from_user.id not in await reviewers(bot):
            await query.answer("Not authorized.", show_alert=True)
            return
        uid = int(data.rsplit(":", 1)[1])
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM directory_exclusions WHERE user_id=?", (uid,))
            await db.commit()
        await query.answer("Member restored.")
        await show_manage_list(message, bot)

    elif data.startswith("manage:groupask:"):
        if not is_owner(query.from_user.id):
            await query.answer("Only Fytergram owners can remove members from the group.", show_alert=True)
            return
        uid = int(data.rsplit(":", 1)[1])
        await query.answer()
        await message.edit_text(
            f"⚠️ Confirm removal of <a href=\"tg://user?id={uid}\">this member</a> from the Fytergram group?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Yes, remove from group", callback_data=f"manage:groupremove:{uid}", style="danger")],
                [InlineKeyboardButton(text="↩️ Cancel", callback_data=f"manage:select:{uid}", style="primary")],
                [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
            ]),
        )

    elif data.startswith("manage:groupremove:"):
        if not is_owner(query.from_user.id):
            await query.answer("Only Fytergram owners can remove members from the group.", show_alert=True)
            return
        uid = int(data.rsplit(":", 1)[1])
        if uid in OWNER_IDS:
            await query.answer("Owner accounts are protected.", show_alert=True)
            return
        try:
            target = await bot.get_chat_member(GROUP_ID, uid)
            if target.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR):
                await query.answer("Group admins and the group owner are protected.", show_alert=True)
                return
            await bot.ban_chat_member(GROUP_ID, uid)
            await bot.unban_chat_member(GROUP_ID, uid)
            await query.answer("Member removed from group.")
            await message.edit_text(
                f"✅ <a href=\"tg://user?id={uid}\">Member</a> was removed from the group. "
                "Their directory status is unchanged.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="↩️ Back to member", callback_data=f"manage:select:{uid}", style="primary")],
                    [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
                ]),
            )
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            log.warning("Group removal failed for %s: %s", uid, exc)
            await query.answer("Could not remove user. Check the bot's administrator permissions.", show_alert=True)

    elif data == "about":
        await query.answer()
        await message.edit_text(
            "<tg-emoji emoji-id=\"6136441301618403352\">💜</tg-emoji> <b>About Fytergram</b>\n\n"
            "Fytergram was built by <a href=\"https://t.me/Abymachuda\">Ishani</a>.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="↩️ Back to menu", callback_data="home", style="primary")],
                [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
            ]),
        )

    elif data.startswith("review:"):
        _, decision, raw_id = data.split(":")
        await application_review(query, bot, decision, int(raw_id))

    else:
        await query.answer("Unknown action.", show_alert=True)


async def track_group_message(message: Message):
    if message.chat.id != GROUP_ID or not message.from_user or message.from_user.is_bot:
        return
    await save_member(message.from_user)


async def chat_member_handler(event: ChatMemberUpdated, bot: Bot):
    if event.chat.id != GROUP_ID:
        return
    user = event.new_chat_member.user
    if user.is_bot:
        return
    old_status = event.old_chat_member.status
    new_status = event.new_chat_member.status
    # Keep directory records independent from Telegram group membership.
    await save_member(user, new_status.value)
    leaving = new_status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED)
    was_member = old_status in (
        ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.CREATOR, ChatMemberStatus.RESTRICTED,
    )
    if leaving and was_member:
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute("SELECT 1 FROM members WHERE user_id=?", (user.id,))
            recorded = await cur.fetchone()
            await cur.close()
        if recorded:
            display = esc(name_of(user))
            handle = f"@{esc(user.username)}" if user.username else "No username"
            notice = (
                "🚪 <b>FYTERGRAM MEMBER LEFT THE GROUP</b>\n\n"
                f"👤 Member: <a href=\"tg://user?id={user.id}\">{display}</a>\n"
                f"🔗 Username: {handle}\n"
                "📋 Directory record: <b>Still retained</b>\n"
                "👥 Group status: <b>Left group</b>\n\n"
                "The directory and group membership are tracked separately."
            )
            for reviewer_id in await reviewers(bot):
                try:
                    await bot.send_message(reviewer_id, notice)
                except (TelegramForbiddenError, TelegramBadRequest) as exc:
                    log.info("Could not send member-left alert to %s: %s", reviewer_id, exc)


async def join_request_handler(event: ChatJoinRequest, bot: Bot):
    if event.chat.id != GROUP_ID:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT status FROM applications WHERE user_id=? ORDER BY id DESC LIMIT 1",
            (event.from_user.id,),
        )
        row = await cur.fetchone()
        await cur.close()
    if row and row[0] == "accepted":
        try:
            await bot.approve_chat_join_request(GROUP_ID, event.from_user.id)
            await save_member(event.from_user, "member")
            await bot.send_message(
                event.from_user.id,
                "✅ Your Fytergram join request has been approved. Welcome to the community!",
            )
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            log.warning("Could not approve join request for %s: %s", event.from_user.id, exc)
    else:
        try:
            await bot.send_message(
                event.from_user.id,
                "Your Fytergram application must be accepted before joining. "
                "Open this bot and submit your application first.",
                reply_markup=main_menu(),
            )
        except (TelegramBadRequest, TelegramForbiddenError):
            pass


async def private_message_handler(message: Message, bot: Bot):
    user = message.from_user
    if not user or user.is_bot:
        return
    await save_bot_user(bot, user)
    allowed = user.id in await reviewers(bot)
    can_leave = await has_accepted_application(bot, user.id)
    if allowed and await is_member_searching(user.id):
        prompt_message_id = await get_member_search_prompt(user.id)
        await set_member_search(user.id, False)
        term = (message.text or "").strip()
        if term:
            await show_member_search(message, bot, term, prompt_message_id)
        elif prompt_message_id:
            await bot.edit_message_text(
                chat_id=message.chat.id,
                message_id=prompt_message_id,
                text="Search cancelled.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="↩️ Back to Manage Members", callback_data="manage", style="primary")],
                    [InlineKeyboardButton(text="✖️ Close", callback_data="close", style="danger")],
                ]),
            )
    elif await is_waiting(user.id):
        await send_application(bot, message)
    elif allowed:
        await message.answer("Reviewer access is recognized. Manage members and review applications below.", reply_markup=owner_menu(can_leave=can_leave))
    else:
        await message.answer("Use the buttons below to apply to Fytergram.", reply_markup=main_menu(can_leave=can_leave))


async def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Add it to .env.")
    await init_db()
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.message.register(start_handler, CommandStart(), F.chat.type == "private")
    dp.message.register(group_start, CommandStart())
    dp.message.register(track_group_message, F.chat.id == GROUP_ID)
    dp.message.register(private_message_handler, F.chat.type == "private")
    dp.chat_member.register(chat_member_handler)
    dp.chat_join_request.register(join_request_handler)
    dp.callback_query.register(callback_handler)
    await bot.delete_webhook(drop_pending_updates=False)
    me = await bot.get_me()
    log.info("Starting @%s for Fytergram", me.username)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("Fytergram bot stopped.")
