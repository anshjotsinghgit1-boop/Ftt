from __future__ import annotations

import asyncio
import html
import io
import logging
import os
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
    InlineKeyboardMarkup, Message, ChatJoinRequest,
)
from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFont

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
DB_PATH = Path(os.getenv("DB_PATH", "data/fytergram.sqlite3"))
GROUP_ID = int(os.getenv("GROUP_ID", "-1006078927572"))
BOT_OWNER_ID = 8032922682
GROUP_OWNER_ID = 7614288863
GROUP_LINK = "https://t.me/+-CNcN1DQbc45NjFl"
PAGE_SIZE = 8
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("fytergram")


def esc(value: str | None) -> str:
    return html.escape(value or "", quote=True)


def name_of(user) -> str:
    return " ".join(x for x in (user.first_name, user.last_name) if x) or (
        f"@{user.username}" if user.username else str(user.id)
    )


def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Send application to join Fytergram", callback_data="apply")
