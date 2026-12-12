"""
KONKURS BOT v2  (aiogram 3 + PostgreSQL + Telegram Mini App)  — Render uchun tayyor.

ENV:
  BOT_TOKEN           BotFather tokeni
  ADMIN_IDS           adminlar, vergul bilan: 111,222
  DATABASE_URL        PostgreSQL manzili
  MINIAPP_SHORT_NAME  BotFather /newapp da bergan qisqa nom (masalan: join)
  WEBHOOK_URL         (ixtiyoriy) ochiq manzil; Render'da RENDER_EXTERNAL_URL avtomatik
  PORT                Render o'zi beradi
"""
import asyncio
import csv
import hashlib
import html
import io
import json
import logging
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import asyncpg
from aiohttp import web
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType, ContentType, ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import BaseFilter, Command, CommandObject, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyParameters,
    WebAppInfo,
)
from aiogram.utils.web_app import safe_parse_webapp_init_data
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("konkurs")

# ============================================================== SOZLAMALAR
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {int(x) for x in re.findall(r"\d+", os.getenv("ADMIN_IDS", ""))}
OWNER_IDS = set(ADMIN_IDS)  # asosiy adminlar (ENV) — o'chirib bo'lmaydi
BANNED: set[int] = set()
FLAGS: dict = {"maint": False, "create_on": True, "support_on": True, "notify_new": False, "max_contests": 0}
DATABASE_URL = os.getenv("DATABASE_URL", "")
PUBLIC_URL = (os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
MINIAPP_SHORT = os.getenv("MINIAPP_SHORT_NAME", "").strip().strip("/")
PORT = int(os.getenv("PORT", "8080"))
WEBHOOK_PATH = "/webhook"
WEBHOOK_SECRET = hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:32]
WEBAPP_URL = f"{PUBLIC_URL}/app" if PUBLIC_URL else ""
WEBAPP_FILE = Path(__file__).parent / "webapp" / "index.html"
TZ = ZoneInfo("Asia/Tashkent")

BOT_USERNAME = ""
BOT_HAS_MAIN_APP = False
BG_TASKS: set[asyncio.Task] = set()

PARTICIPANT_RULES = (
    "<b>📊 Ballar taqsimoti:</b>\n"
    "<b>🔹 Reaksiya — 1 ball</b>\n"
    "<b>⭐️ Stars — 5 ball</b>\n"
    "<b>💬 Comment — 3 ball</b>\n"
    "<b>⚡️ Boost — 10 ball!</b>"
)

# ================================================================ TUGMALAR
BTN_CREATE = "🎉 Konkurs yaratish"
BTN_MY = "📊 Konkurslarim"
BTN_CHANNELS = "📣 Kanallarim"
BTN_SUPPORT = "📩 Murojaat"
BTN_ADMIN = "⚙️ Admin panel"
BTN_HOME = "🏠 Bosh menu"
BTN_CANCEL = "❌ Bekor qilish"
BTN_A_STATS = "📈 Statistika"
BTN_A_BCAST = "📨 Xabar yuborish"
BTN_A_SUBS = "📢 Majburiy obuna"
BTN_A_CONTESTS = "🎁 Barcha konkurslar"
BTN_A_USERS = "👤 Foydalanuvchilar"
BTN_A_SETTINGS = "🛠 Sozlamalar"
BTN_A_EXPORT = "📤 Eksport"
BTN_A_BANS = "🚫 Bloklanganlar"
BTN_A_ADMINS = "👮 Adminlar"

MENU_TEXTS = {
    BTN_CREATE, BTN_MY, BTN_CHANNELS, BTN_SUPPORT, BTN_ADMIN, BTN_HOME, BTN_CANCEL,
    BTN_A_STATS, BTN_A_BCAST, BTN_A_SUBS, BTN_A_CONTESTS,
    BTN_A_USERS, BTN_A_SETTINGS, BTN_A_EXPORT, BTN_A_BANS, BTN_A_ADMINS,
}


def auto_style(text: str, style: str | None = None) -> str:
    """Har bir tugma rangli bo'lishi uchun: berilgan style bo'lmasa, matndan aniqlaydi.
    primary (ko'k) | success (yashil) | danger (qizil) — Bot API 9.4"""
    if style in ("primary", "success", "danger"):
        return style
    t = text or ""
    if any(k in t for k in ("❌", "🗑", "🔴", "Bekor", "O'chirish", "Yo'q", "Bosh menu", "Orqaga", "yakunlandi")):
        return "danger"
    if any(k in t for k in ("✅", "🟢", "➕", "🚀", "Qatnashish", "Ha,", "Yuborish", "Tasdiqlash", "Javob")):
        return "success"
    return "primary"


def rb(text: str, style: str | None = None) -> KeyboardButton:
    """Reply tugma (doim rangli)."""
    return KeyboardButton(text=text, style=auto_style(text, style))


def ib(text: str, cb: str | None = None, *, url: str | None = None, style: str | None = None,
       web_app: str | None = None) -> InlineKeyboardButton:
    """Inline tugma (doim rangli)."""
    return InlineKeyboardButton(
        text=text, callback_data=cb, url=url, style=auto_style(text, style),
        web_app=WebAppInfo(url=web_app) if web_app else None,
    )


def rkb(rows) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def ikb(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def main_kb(is_admin: bool) -> ReplyKeyboardMarkup:
    rows = [
        [rb(BTN_CREATE, "primary"), rb(BTN_MY, "success")],
        [rb(BTN_CHANNELS), rb(BTN_SUPPORT)],
    ]
    if is_admin:
        rows.append([rb(BTN_ADMIN, "danger")])
    return rkb(rows)


ADMIN_KB = rkb([
    [rb(BTN_A_STATS, "primary"), rb(BTN_A_BCAST, "success")],
    [rb(BTN_A_USERS, "primary"), rb(BTN_A_CONTESTS, "success")],
    [rb(BTN_A_SUBS, "primary"), rb(BTN_A_SETTINGS, "success")],
    [rb(BTN_A_EXPORT, "primary"), rb(BTN_A_BANS, "danger")],
    [rb(BTN_A_ADMINS, "success")],
    [rb(BTN_HOME, "danger")],
])
CANCEL_KB = rkb([[rb(BTN_CANCEL, "danger")]])


# ============================================================ MA'LUMOTLAR BAZASI
async def _init_conn(con: asyncpg.Connection) -> None:
    await con.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


class Database:
    def __init__(self) -> None:
        self.pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        dsn = DATABASE_URL.replace("postgres://", "postgresql://", 1)
        kw = {}
        host = (re.search(r"@([^/:?]+)", dsn) or [None, ""])[1]
        if "sslmode" not in dsn and "." in host:  # Render tashqi manzili SSL talab qiladi (ichki — yo'q)
            kw["ssl"] = "require"
        self.pool = await asyncpg.create_pool(dsn, min_size=1, max_size=8, init=_init_conn, **kw)

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()

    async def init(self) -> None:
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_users(
                user_id BIGINT PRIMARY KEY, first_name TEXT, username TEXT,
                active BOOLEAN NOT NULL DEFAULT TRUE, joined_at TIMESTAMPTZ NOT NULL DEFAULT now());
            CREATE TABLE IF NOT EXISTS bot_states(
                user_id BIGINT PRIMARY KEY, state TEXT NOT NULL, data JSONB NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS bot_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS mand_channels(
                chat_id BIGINT PRIMARY KEY, title TEXT, username TEXT, invite_link TEXT,
                added_at TIMESTAMPTZ NOT NULL DEFAULT now());
            CREATE TABLE IF NOT EXISTS user_channels(
                owner_id BIGINT NOT NULL, chat_id BIGINT NOT NULL, title TEXT, username TEXT, invite_link TEXT,
                added_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY(owner_id, chat_id));
            CREATE TABLE IF NOT EXISTS contests(
                id SERIAL PRIMARY KEY, owner_id BIGINT NOT NULL,
                channel_chat_id BIGINT NOT NULL, channel_title TEXT, channel_username TEXT,
                post_message_id BIGINT, end_at TIMESTAMPTZ NOT NULL,
                mode TEXT NOT NULL DEFAULT 'random', winners_count INT NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'active', pcount INT NOT NULL DEFAULT 0,
                winners JSONB NOT NULL DEFAULT '[]',
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(), finished_at TIMESTAMPTZ);
            CREATE TABLE IF NOT EXISTS contest_participants(
                contest_id INT NOT NULL REFERENCES contests(id) ON DELETE CASCADE,
                user_id BIGINT NOT NULL, seq INT NOT NULL, first_name TEXT, username TEXT,
                joined_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY(contest_id, user_id));
            ALTER TABLE bot_users ADD COLUMN IF NOT EXISTS banned BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE bot_users ADD COLUMN IF NOT EXISTS banned_at TIMESTAMPTZ;
            CREATE TABLE IF NOT EXISTS bot_admins(
                user_id BIGINT PRIMARY KEY, added_by BIGINT, added_at TIMESTAMPTZ NOT NULL DEFAULT now());
            """
        )

    # ---- foydalanuvchilar
    async def upsert_user(self, uid, first_name, username) -> bool:
        """-> True agar foydalanuvchi yangi qo'shilgan bo'lsa"""
        return bool(await self.pool.fetchval(
            """INSERT INTO bot_users(user_id,first_name,username) VALUES($1,$2,$3)
               ON CONFLICT (user_id) DO UPDATE SET first_name=$2, username=$3, active=TRUE
               RETURNING (xmax = 0)""",
            uid, first_name, username))

    async def active_user_ids(self) -> list[int]:
        return [r[0] for r in await self.pool.fetch("SELECT user_id FROM bot_users WHERE active AND NOT banned")]

    async def set_inactive(self, uid) -> None:
        await self.pool.execute("UPDATE bot_users SET active=FALSE WHERE user_id=$1", uid)

    # ---- holat
    async def get_state(self, uid) -> tuple[str | None, dict]:
        row = await self.pool.fetchrow("SELECT state, data FROM bot_states WHERE user_id=$1", uid)
        return (row["state"], row["data"] or {}) if row else (None, {})

    async def set_state(self, uid, state: str | None, data: dict | None = None) -> None:
        if state is None:
            await self.pool.execute("DELETE FROM bot_states WHERE user_id=$1", uid)
        else:
            await self.pool.execute(
                """INSERT INTO bot_states(user_id,state,data) VALUES($1,$2,$3)
                   ON CONFLICT (user_id) DO UPDATE SET state=$2, data=$3""",
                uid, state, data or {})

    # ---- sozlamalar
    async def get_setting(self, key) -> str | None:
        return await self.pool.fetchval("SELECT value FROM bot_settings WHERE key=$1", key)

    async def set_setting(self, key, value) -> None:
        await self.pool.execute(
            "INSERT INTO bot_settings(key,value) VALUES($1,$2) ON CONFLICT (key) DO UPDATE SET value=$2", key, value)

    # ---- majburiy obuna kanallari (admin)
    async def list_mand(self):
        return await self.pool.fetch("SELECT * FROM mand_channels ORDER BY added_at")

    async def add_mand(self, ch: dict) -> None:
        await self.pool.execute(
            """INSERT INTO mand_channels(chat_id,title,username,invite_link) VALUES($1,$2,$3,$4)
               ON CONFLICT (chat_id) DO UPDATE SET title=$2, username=$3, invite_link=$4""",
            ch["chat_id"], ch["title"], ch["username"], ch["invite_link"])

    async def del_mand(self, chat_id) -> None:
        await self.pool.execute("DELETE FROM mand_channels WHERE chat_id=$1", chat_id)

    # ---- foydalanuvchi kanallari
    async def list_user_channels(self, owner):
        return await self.pool.fetch("SELECT * FROM user_channels WHERE owner_id=$1 ORDER BY added_at", owner)

    async def get_user_channel(self, owner, chat_id):
        return await self.pool.fetchrow("SELECT * FROM user_channels WHERE owner_id=$1 AND chat_id=$2", owner, chat_id)

    async def add_user_channel(self, owner, ch: dict) -> None:
        await self.pool.execute(
            """INSERT INTO user_channels(owner_id,chat_id,title,username,invite_link) VALUES($1,$2,$3,$4,$5)
               ON CONFLICT (owner_id,chat_id) DO UPDATE SET title=$3, username=$4, invite_link=$5""",
            owner, ch["chat_id"], ch["title"], ch["username"], ch["invite_link"])

    async def del_user_channel(self, owner, chat_id) -> None:
        await self.pool.execute("DELETE FROM user_channels WHERE owner_id=$1 AND chat_id=$2", owner, chat_id)

    # ---- konkurslar
    async def create_contest(self, owner, ch, end_at, mode, winners_count) -> int:
        return await self.pool.fetchval(
            """INSERT INTO contests(owner_id,channel_chat_id,channel_title,channel_username,end_at,mode,winners_count)
               VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING id""",
            owner, ch["chat_id"], ch["title"], ch["username"], end_at, mode, winners_count)

    async def set_post(self, cid, message_id) -> None:
        await self.pool.execute("UPDATE contests SET post_message_id=$2 WHERE id=$1", cid, message_id)

    async def get_contest(self, cid):
        return await self.pool.fetchrow("SELECT * FROM contests WHERE id=$1", cid)

    async def list_contests(self, owner=None, limit=15):
        if owner is None:
            return await self.pool.fetch("SELECT * FROM contests ORDER BY id DESC LIMIT $1", limit)
        return await self.pool.fetch("SELECT * FROM contests WHERE owner_id=$1 ORDER BY id DESC LIMIT $2", owner, limit)

    async def due_contests(self) -> list[int]:
        rows = await self.pool.fetch("SELECT id FROM contests WHERE status='active' AND end_at <= now()")
        return [r["id"] for r in rows]

    async def delete_contest(self, cid) -> None:
        await self.pool.execute("DELETE FROM contests WHERE id=$1", cid)

    async def join_contest(self, cid, uid, name, username) -> tuple[str, int, int]:
        """-> (status, seq, jami)"""
        async with self.pool.acquire() as con, con.transaction():
            c = await con.fetchrow("SELECT id,status,pcount FROM contests WHERE id=$1 FOR UPDATE", cid)
            if not c:
                return "not_found", 0, 0
            if c["status"] != "active":
                return "ended", 0, c["pcount"]
            ex = await con.fetchval(
                "SELECT seq FROM contest_participants WHERE contest_id=$1 AND user_id=$2", cid, uid)
            if ex:
                return "already", ex, c["pcount"]
            seq = c["pcount"] + 1
            await con.execute(
                "INSERT INTO contest_participants(contest_id,user_id,seq,first_name,username) VALUES($1,$2,$3,$4,$5)",
                cid, uid, seq, name, username)
            await con.execute("UPDATE contests SET pcount=$2 WHERE id=$1", cid, seq)
            return "joined", seq, seq

    async def participants(self, cid):
        return await self.pool.fetch(
            "SELECT * FROM contest_participants WHERE contest_id=$1 ORDER BY seq", cid)

    async def finish_contest(self, cid):
        """Faol konkursni yakunlaydi va g'oliblarni tanlaydi. Allaqachon yakunlangan bo'lsa None."""
        async with self.pool.acquire() as con, con.transaction():
            c = await con.fetchrow(
                "UPDATE contests SET status='finished', finished_at=now() WHERE id=$1 AND status='active' RETURNING *", cid)
            if not c:
                return None
            winners = await self._draw(con, c)
            await con.execute("UPDATE contests SET winners=$2 WHERE id=$1", cid, winners)
            return dict(c) | {"winners": winners}

    async def redraw(self, cid):
        async with self.pool.acquire() as con, con.transaction():
            c = await con.fetchrow("SELECT * FROM contests WHERE id=$1 AND status='finished' FOR UPDATE", cid)
            if not c or c["mode"] != "random":
                return None
            winners = await self._draw(con, c)
            await con.execute("UPDATE contests SET winners=$2 WHERE id=$1", cid, winners)
            return dict(c) | {"winners": winners}

    @staticmethod
    async def _draw(con, c) -> list[dict]:
        if c["mode"] != "random":
            return []
        rows = await con.fetch(
            "SELECT user_id, first_name, username, seq FROM contest_participants WHERE contest_id=$1", c["id"])
        k = min(c["winners_count"], len(rows))
        picked = random.SystemRandom().sample(list(rows), k) if k else []
        return [dict(r) for r in picked]

    async def stats(self) -> dict:
        q = self.pool.fetchval
        return {
            "users": await q("SELECT count(*) FROM bot_users"),
            "active": await q("SELECT count(*) FROM bot_users WHERE active"),
            "today": await q("SELECT count(*) FROM bot_users WHERE joined_at >= date_trunc('day', now() AT TIME ZONE 'Asia/Tashkent') AT TIME ZONE 'Asia/Tashkent'"),
            "week": await q("SELECT count(*) FROM bot_users WHERE joined_at >= now() - interval '7 days'"),
            "contests": await q("SELECT count(*) FROM contests"),
            "c_active": await q("SELECT count(*) FROM contests WHERE status='active'"),
            "c_done": await q("SELECT count(*) FROM contests WHERE status='finished'"),
            "parts": await q("SELECT count(*) FROM contest_participants"),
            "owners": await q("SELECT count(DISTINCT owner_id) FROM contests"),
            "channels": await q("SELECT count(*) FROM user_channels"),
            "mand": await q("SELECT count(*) FROM mand_channels"),
        }


db = Database()


# ================================================================ YORDAMCHILAR
def esc(s) -> str:
    return html.escape(str(s or ""))


def fmt_dt(dt: datetime) -> str:
    return dt.astimezone(TZ).strftime("%d.%m.%Y %H:%M")


def mention(uid: int, name: str, username: str | None = None) -> str:
    if username:
        return f"@{esc(username)}"
    return f'<a href="tg://user?id={uid}">{esc(name)}</a>'


def ch_url(ch) -> str | None:
    if ch["username"]:
        return f"https://t.me/{ch['username']}"
    return ch["invite_link"] or None


def post_link(c) -> str | None:
    if not c["post_message_id"]:
        return None
    if c["channel_username"]:
        return f"https://t.me/{c['channel_username']}/{c['post_message_id']}"
    s = str(c["channel_chat_id"])
    return f"https://t.me/c/{s[4:]}/{c['post_message_id']}" if s.startswith("-100") else None


def join_url(cid: int | None) -> str:
    """«Qatnashish» tugmasi havolasi — botga emas, to'g'ridan-to'g'ri Mini App'ga olib boradi."""
    if cid is None:
        return f"https://t.me/{BOT_USERNAME}"
    if MINIAPP_SHORT:  # BotFather /newapp  ->  t.me/bot/short?startapp=c1
        return f"https://t.me/{BOT_USERNAME}/{MINIAPP_SHORT}?startapp=c{cid}"
    if BOT_HAS_MAIN_APP:  # BotFather: Bot Settings -> Configure Mini App
        return f"https://t.me/{BOT_USERNAME}?startapp=c{cid}"
    return f"https://t.me/{BOT_USERNAME}?start=join_{cid}"  # zaxira yo'l


def join_markup(cid: int | None) -> InlineKeyboardMarkup:
    return ikb([[ib("➕ Qatnashish", url=join_url(cid), style="success")]])


async def safe_edit(c: CallbackQuery, text: str, markup=None) -> None:
    try:
        await c.message.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
    except TelegramBadRequest:
        pass


_member_cache: dict[tuple[int, int], float] = {}


async def is_member(bot: Bot, chat_id: int, user_id: int, cache: bool = True) -> bool:
    key = (chat_id, user_id)
    if cache and _member_cache.get(key, 0) > time.time():
        return True
    try:
        m = await bot.get_chat_member(chat_id, user_id)
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        log.warning("get_chat_member(%s) xato: %s — bot kanalda admin ekanini tekshiring", chat_id, e)
        return True  # tekshirib bo'lmasa foydalanuvchini to'smaymiz
    ok = m.status not in ("left", "kicked") and not (m.status == "restricted" and not getattr(m, "is_member", True))
    if ok:
        _member_cache[key] = time.time() + 20
    return ok


async def missing_mandatory(bot: Bot, uid: int, cache: bool = True):
    if (await db.get_setting("mand_enabled")) == "0":
        return []
    return [c for c in await db.list_mand() if not await is_member(bot, c["chat_id"], uid, cache)]


def gate_markup(missing) -> InlineKeyboardMarkup:
    rows = [[ib(f"➕ {c['title']}", url=ch_url(c))] for c in missing if ch_url(c)]
    rows.append([ib("✅ Tasdiqlash", "chk", style="success")])
    return ikb(rows)


GATE_TEXT = "⚠️ <b>Diqqat!</b> Botdan foydalanish uchun quyidagi kanallarga obuna bo'ling, so'ng «✅ Tasdiqlash» ni bosing:"


async def resolve_channel(bot: Bot, m: Message, check_user: int | None, need_post: bool) -> dict:
    """Xabardan (username / ID / forward) kanalni aniqlab, huquqlarni tekshiradi. Xatoda ValueError."""
    ref = None
    fo = m.forward_origin
    if fo is not None and getattr(fo, "type", "") == "channel":
        ref = fo.chat.id
    elif m.text:
        t = re.sub(r"^(https?://)?(t\.me/|telegram\.me/)", "", m.text.strip()).strip("/")
        if re.fullmatch(r"-?\d{5,}", t):
            ref = int(t)
        elif re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{4,31}", t):
            ref = "@" + t.lstrip("@")
    if ref is None:
        raise ValueError("Kanal username'ini (@kanal), ID sini yuboring yoki kanaldan biror postni forward qiling.")
    try:
        chat = await bot.get_chat(ref)
    except (TelegramBadRequest, TelegramForbiddenError):
        raise ValueError("Kanal topilmadi. Botni kanalga admin qilganingizni va manzil to'g'riligini tekshiring.")
    if chat.type != ChatType.CHANNEL:
        raise ValueError("Faqat kanal qo'shish mumkin (guruh emas).")
    try:
        me = await bot.get_chat_member(chat.id, bot.id)
    except (TelegramBadRequest, TelegramForbiddenError):
        raise ValueError("Bot bu kanalda emas. Avval botni kanalga admin qiling.")
    if me.status not in ("administrator", "creator"):
        raise ValueError("Bot kanalda admin emas. Avval botni admin qiling.")
    if need_post and me.status == "administrator" and getattr(me, "can_post_messages", True) is False:
        raise ValueError("Botga «Xabar yuborish» (Post messages) huquqini bering.")
    if check_user is not None:
        try:
            u = await bot.get_chat_member(chat.id, check_user)
        except (TelegramBadRequest, TelegramForbiddenError):
            raise ValueError("Siz bu kanalning adminligingizni tasdiqlab bo'lmadi.")
        if u.status not in ("administrator", "creator"):
            raise ValueError("Siz bu kanalning admini emassiz. Faqat o'z kanalingizni qo'shishingiz mumkin.")
    invite = None
    if not chat.username:
        try:
            invite = (await bot.create_chat_invite_link(chat.id, name="Konkurs bot")).invite_link
        except (TelegramBadRequest, TelegramForbiddenError):
            invite = None
    return {"chat_id": chat.id, "title": chat.title or "Kanal", "username": chat.username, "invite_link": invite}


class IsAdmin(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery) -> bool:
        return event.from_user.id in ADMIN_IDS


class InState(BaseFilter):
    def __init__(self, *names: str) -> None:
        self.names = names

    async def __call__(self, message: Message) -> bool:
        return (await db.get_state(message.from_user.id))[0] in self.names


# ================================================================== MIDDLEWARE
class AccessMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        bot: Bot = data["bot"]
        if user is None or user.is_bot:
            return await handler(event, data)
        if isinstance(event, Message):
            if event.chat.type != ChatType.PRIVATE:
                return None
            is_new = await db.upsert_user(user.id, user.first_name, user.username)
            if is_new and FLAGS["notify_new"]:
                t = asyncio.create_task(notify_new_user(bot, user))
                BG_TASKS.add(t)
                t.add_done_callback(BG_TASKS.discard)
        if user.id in ADMIN_IDS:
            return await handler(event, data)
        if user.id in BANNED or FLAGS["maint"]:
            msg = "🚫 Siz admin tomonidan bloklangansiz." if user.id in BANNED else \
                  "🛠 Botda texnik ishlar ketmoqda. Birozdan so'ng qayta urinib ko'ring."
            if isinstance(event, CallbackQuery):
                await event.answer(msg, show_alert=True)
            else:
                await event.answer(msg)
            return None
        if isinstance(event, CallbackQuery) and event.data == "chk":
            return await handler(event, data)
        missing = await missing_mandatory(bot, user.id)
        if missing:
            if isinstance(event, CallbackQuery):
                await event.answer("📛 Avval majburiy kanallarga obuna bo'ling!", show_alert=True)
            else:
                await event.answer(GATE_TEXT, reply_markup=gate_markup(missing))
            return None
        return await handler(event, data)


# ================================================================= ROUTERLAR
router = Router()


async def welcome_text(m: Message) -> str:
    custom = await db.get_setting("welcome")
    if custom:
        return custom.replace("{name}", esc(m.from_user.first_name))
    return f"👋 Assalomu alaykum, <b>{esc(m.from_user.first_name)}</b>!\nKonkurs botiga xush kelibsiz."


async def go_home(m: Message, text: str = "Kerakli bo'limni tanlang ♻️") -> None:
    await db.set_state(m.from_user.id, None)
    await m.answer(text, reply_markup=main_kb(m.from_user.id in ADMIN_IDS))


# ---------------------------------------------------------------- /start, menyu
@router.message(CommandStart(deep_link=True))
async def cmd_start_deeplink(m: Message, command: CommandObject):
    arg = command.args or ""
    if arg.startswith("join_") and arg[5:].isdigit() and WEBAPP_URL:
        cid = arg[5:]
        await go_home(m, "Kerakli bo'limni tanlang ♻️")
        await m.answer(
            "🎁 Konkursda qatnashish uchun pastdagi tugmani bosing:",
            reply_markup=ikb([[ib("🚀 Qatnashish (Mini App)", web_app=f"{WEBAPP_URL}?c={cid}", style="success")]]),
        )
        return
    await go_home(m, await welcome_text(m))


@router.message(CommandStart())
async def cmd_start(m: Message):
    await go_home(m, await welcome_text(m))


@router.message(F.text == BTN_HOME)
async def btn_home(m: Message):
    await go_home(m)


@router.message(F.text == BTN_CANCEL)
async def btn_cancel(m: Message):
    state, _ = await db.get_state(m.from_user.id)
    await db.set_state(m.from_user.id, None)
    if state and state.startswith("a_") and m.from_user.id in ADMIN_IDS:
        await m.answer("Bekor qilindi.", reply_markup=ADMIN_KB)
    else:
        await go_home(m, "Bekor qilindi.")


@router.message(Command("panel", "admin"), IsAdmin())
@router.message(F.text == BTN_ADMIN, IsAdmin())
async def open_admin(m: Message):
    await db.set_state(m.from_user.id, None)
    await m.answer("⚙️ <b>Admin panel</b>\nBo'limni tanlang:", reply_markup=ADMIN_KB)


@router.callback_query(F.data == "chk")
async def cb_check_sub(c: CallbackQuery, bot: Bot):
    missing = await missing_mandatory(bot, c.from_user.id, cache=False)
    if missing:
        await c.answer("❌ Hali hamma kanallarga obuna bo'lmadingiz!", show_alert=True)
        return
    await c.answer("✅ Rahmat!")
    try:
        await c.message.delete()
    except TelegramBadRequest:
        pass
    await bot.send_message(c.from_user.id, "✅ Obuna tasdiqlandi! Bosh menyudasiz.",
                           reply_markup=main_kb(c.from_user.id in ADMIN_IDS))


@router.callback_query(F.data == "noop")
async def cb_noop(c: CallbackQuery):
    await c.answer()


@router.callback_query(F.data == "ended")
async def cb_ended(c: CallbackQuery):
    await c.answer("Bu konkurs yakunlangan.", show_alert=True)


# ------------------------------------------------------------------ KANALLARIM
def channels_view(rows) -> tuple[str, InlineKeyboardMarkup]:
    if rows:
        text = "📣 <b>Sizning kanallaringiz:</b>\n\nKonkurs o'tkazish uchun shu kanallardan foydalanasiz."
    else:
        text = "📣 <b>Kanallarim</b>\n\nHozircha kanal ulanmagan. «➕ Kanal qo'shish» ni bosing."
    kb_rows = []
    for r in rows:
        u = ch_url(r)
        kb_rows.append([
            ib(f"📣 {r['title']}", url=u) if u else ib(f"📣 {r['title']}", "noop"),
            ib("🗑", f"uch:del:{r['chat_id']}", style="danger"),
        ])
    kb_rows.append([ib("➕ Kanal qo'shish", "uch:add", style="success")])
    return text, ikb(kb_rows)


@router.message(F.text == BTN_CHANNELS)
async def btn_channels(m: Message):
    await db.set_state(m.from_user.id, None)
    text, markup = channels_view(await db.list_user_channels(m.from_user.id))
    await m.answer(text, reply_markup=markup)


ADD_CH_HELP = (
    "➕ <b>Kanal qo'shish</b>\n\n"
    "1️⃣ Botni kanalingizga <b>admin</b> qiling (xabar yuborish huquqi bilan)\n"
    "2️⃣ Kanal <b>@username</b> yoki ID sini yuboring, yoki kanaldan biror postni <b>forward</b> qiling."
)


@router.callback_query(F.data == "uch:add")
async def cb_uch_add(c: CallbackQuery):
    await db.set_state(c.from_user.id, "add_uch")
    await c.answer()
    await c.message.answer(ADD_CH_HELP, reply_markup=CANCEL_KB)


@router.callback_query(F.data.startswith("uch:del:"))
async def cb_uch_del(c: CallbackQuery):
    await db.del_user_channel(c.from_user.id, int(c.data.split(":")[2]))
    await c.answer("🗑 O'chirildi")
    text, markup = channels_view(await db.list_user_channels(c.from_user.id))
    await safe_edit(c, text, markup)


@router.message(InState("add_uch"))
async def st_add_uch(m: Message, bot: Bot):
    try:
        ch = await resolve_channel(bot, m, check_user=m.from_user.id, need_post=True)
    except ValueError as e:
        await m.answer(f"❌ {esc(e)}\n\nQayta urinib ko'ring yoki «{BTN_CANCEL}» ni bosing.")
        return
    await db.add_user_channel(m.from_user.id, ch)
    await go_home(m, f"✅ Kanal qo'shildi: <b>{esc(ch['title'])}</b>")
    text, markup = channels_view(await db.list_user_channels(m.from_user.id))
    await m.answer(text, reply_markup=markup)


# ------------------------------------------------------------- KONKURS YARATISH
PRESET_HOURS = [("1 soat", 1), ("6 soat", 6), ("12 soat", 12), ("1 kun", 24), ("3 kun", 72), ("7 kun", 168)]


def parse_end(text: str) -> datetime:
    m = re.fullmatch(r"\s*(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{4})\s+(\d{1,2}):(\d{2})\s*", text or "")
    if not m:
        raise ValueError("Format noto'g'ri. Namuna: 25.12.2026 20:00")
    d, mo, y, h, mi = map(int, m.groups())
    try:
        dt = datetime(y, mo, d, h, mi, tzinfo=TZ)
    except ValueError:
        raise ValueError("Bunday sana mavjud emas.")
    return dt


def validate_end(dt: datetime) -> None:
    now = datetime.now(TZ)
    if dt < now + timedelta(minutes=1):
        raise ValueError("Tugash vaqti kelajakda bo'lishi kerak.")
    if dt > now + timedelta(days=120):
        raise ValueError("Konkurs 120 kundan uzoq bo'lmasligi kerak.")


@router.message(F.text == BTN_CREATE)
async def btn_create(m: Message):
    uid = m.from_user.id
    if not FLAGS["create_on"] and uid not in ADMIN_IDS:
        await m.answer("⛔ Hozircha yangi konkurs yaratish vaqtincha yopilgan.")
        return
    mx = FLAGS["max_contests"]
    if mx and uid not in ADMIN_IDS:
        n = await db.pool.fetchval("SELECT count(*) FROM contests WHERE owner_id=$1 AND status='active'", uid)
        if n >= mx:
            await m.answer(f"⚠️ Bir vaqtda maksimal {mx} ta faol konkurs o'tkazish mumkin. Avval birini yakunlang.")
            return
    chs = await db.list_user_channels(uid)
    if not chs:
        await db.set_state(uid, None)
        await m.answer(
            "📣 Konkurs o'tkazish uchun avval kanal ulashingiz kerak.",
            reply_markup=ikb([[ib("➕ Kanal qo'shish", "uch:add", style="success")]]),
        )
        return
    await db.set_state(uid, "c_channel")
    rows = [[ib(f"📣 {c['title']}", f"cc:{c['chat_id']}", style="primary")] for c in chs]
    await m.answer("🎉 <b>Yangi konkurs</b>\n\n1️⃣ Qaysi kanalda o'tkazamiz?", reply_markup=ikb(rows))
    await m.answer("Bekor qilish uchun pastdagi tugmadan foydalaning.", reply_markup=CANCEL_KB)


@router.callback_query(F.data.startswith("cc:"))
async def cb_cc(c: CallbackQuery):
    uid = c.from_user.id
    state, _ = await db.get_state(uid)
    if state != "c_channel":
        await c.answer("Bu so'rov eskirgan. Qaytadan boshlang.", show_alert=True)
        return
    ch = await db.get_user_channel(uid, int(c.data[3:]))
    if not ch:
        await c.answer("Kanal topilmadi.", show_alert=True)
        return
    await db.set_state(uid, "c_text", {"channel": ch["chat_id"]})
    await c.answer()
    await safe_edit(c, f"✅ Kanal: <b>{esc(ch['title'])}</b>")
    await c.message.answer(
        "2️⃣ <b>Konkurs e'lonini yuboring.</b>\n\n"
        "Matn, rasm yoki video yuborishingiz mumkin — shakllantirish (qalin, havola va h.k.) saqlanadi. "
        "Xabar kanalga aynan shu ko'rinishda joylanadi, uning ostiga «➕ Qatnashish» tugmasi qo'shiladi.",
        reply_markup=CANCEL_KB,
    )


@router.message(InState("c_text"))
async def st_c_text(m: Message):
    if m.content_type not in (ContentType.TEXT, ContentType.PHOTO, ContentType.VIDEO,
                              ContentType.ANIMATION, ContentType.DOCUMENT):
        await m.answer("Iltimos, matn, rasm yoki video yuboring.")
        return
    _, data = await db.get_state(m.from_user.id)
    data.update(src_chat=m.chat.id, src_msg=m.message_id)
    await db.set_state(m.from_user.id, "c_time", data)
    rows = [[ib(t, f"cd:{h}") for t, h in PRESET_HOURS[i:i + 3]] for i in range(0, 6, 3)]
    await m.answer(
        "3️⃣ <b>Konkurs qachon tugaydi?</b>\n\nTugmalardan tanlang yoki sanani yozing:\n"
        "<code>DD.MM.YYYY SS:DD</code>  (masalan: <code>25.12.2026 20:00</code>, Toshkent vaqti)",
        reply_markup=ikb(rows),
    )


async def ask_mode(target: Message, uid: int, data: dict) -> None:
    await db.set_state(uid, "c_mode", data)
    await target.answer(
        "4️⃣ <b>G'olibni qanday aniqlaymiz?</b>\n\n"
        "🎲 <b>Tasodifiy</b> — konkurs tugaganda bot ishtirokchilar orasidan o'zi tanlaydi.\n"
        "📊 <b>Ballar tizimi</b> — har bir ishtirokchi uchun kanalga alohida post chiqadi, "
        "reaksiya/comment/boost bo'yicha g'olibni o'zingiz aniqlaysiz.",
        reply_markup=ikb([
            [ib("🎲 Tasodifiy", "cm:random", style="primary")],
            [ib("📊 Ballar tizimi", "cm:points", style="success")],
        ]),
    )


@router.callback_query(F.data.startswith("cd:"))
async def cb_cd(c: CallbackQuery):
    uid = c.from_user.id
    state, data = await db.get_state(uid)
    if state != "c_time":
        await c.answer("Bu so'rov eskirgan.", show_alert=True)
        return
    end = datetime.now(TZ) + timedelta(hours=int(c.data[3:]))
    data["end_at"] = end.isoformat()
    await c.answer()
    await safe_edit(c, f"✅ Tugash vaqti: <b>{fmt_dt(end)}</b>")
    await ask_mode(c.message, uid, data)


@router.message(InState("c_time"))
async def st_c_time(m: Message):
    try:
        end = parse_end(m.text or "")
        validate_end(end)
    except ValueError as e:
        await m.answer(f"❌ {esc(e)}")
        return
    _, data = await db.get_state(m.from_user.id)
    data["end_at"] = end.isoformat()
    await m.answer(f"✅ Tugash vaqti: <b>{fmt_dt(end)}</b>")
    await ask_mode(m, m.from_user.id, data)


async def send_preview(target: Message, uid: int, data: dict, bot: Bot) -> None:
    end = datetime.fromisoformat(data["end_at"])
    ch = await db.get_user_channel(uid, data["channel"])
    mode_txt = f"🎲 Tasodifiy ({data['winners']} ta g'olib)" if data["mode"] == "random" else "📊 Ballar tizimi"
    await db.set_state(uid, "c_confirm", data)
    await target.answer("👀 <b>E'lon ko'rinishi:</b>")
    await bot.copy_message(uid, data["src_chat"], data["src_msg"], reply_markup=join_markup(None))
    await target.answer(
        "📋 <b>Konkurs loyihasi</b>\n\n"
        f"📣 Kanal: <b>{esc(ch['title'] if ch else '?')}</b>\n"
        f"⏰ Tugash: <b>{fmt_dt(end)}</b>\n"
        f"🏆 Usul: {mode_txt}\n\n"
        "Kanalga joylaymizmi?",
        reply_markup=ikb([
            [ib("✅ Ha, joylash", "cfm:yes", style="success")],
            [ib("❌ Bekor qilish", "cfm:no", style="danger")],
        ]),
    )


@router.callback_query(F.data.startswith("cm:"))
async def cb_cm(c: CallbackQuery, bot: Bot):
    uid = c.from_user.id
    state, data = await db.get_state(uid)
    if state != "c_mode":
        await c.answer("Bu so'rov eskirgan.", show_alert=True)
        return
    data["mode"] = c.data[3:]
    await c.answer()
    if data["mode"] == "random":
        await safe_edit(c, "✅ Usul: 🎲 Tasodifiy")
        await db.set_state(uid, "c_winners", data)
        await c.message.answer(
            "5️⃣ <b>Nechta g'olib bo'lsin?</b>\nTugmalardan tanlang yoki 1–50 oralig'ida son yozing:",
            reply_markup=ikb([[ib(str(n), f"cw:{n}") for n in (1, 2, 3, 5, 10)]]),
        )
    else:
        data["winners"] = 0
        await safe_edit(c, "✅ Usul: 📊 Ballar tizimi")
        await send_preview(c.message, uid, data, bot)


@router.callback_query(F.data.startswith("cw:"))
async def cb_cw(c: CallbackQuery, bot: Bot):
    uid = c.from_user.id
    state, data = await db.get_state(uid)
    if state != "c_winners":
        await c.answer("Bu so'rov eskirgan.", show_alert=True)
        return
    data["winners"] = int(c.data[3:])
    await c.answer()
    await safe_edit(c, f"✅ G'oliblar soni: <b>{data['winners']}</b>")
    await send_preview(c.message, uid, data, bot)


@router.message(InState("c_winners"))
async def st_c_winners(m: Message, bot: Bot):
    t = (m.text or "").strip()
    if not t.isdigit() or not 1 <= int(t) <= 50:
        await m.answer("❌ 1 dan 50 gacha son yozing.")
        return
    _, data = await db.get_state(m.from_user.id)
    data["winners"] = int(t)
    await send_preview(m, m.from_user.id, data, bot)


@router.message(InState("c_channel", "c_mode", "c_confirm"))
async def st_c_misc(m: Message):
    await m.answer("Iltimos, yuqoridagi tugmalardan foydalaning yoki «❌ Bekor qilish» ni bosing.")


@router.callback_query(F.data == "cfm:no")
async def cb_cfm_no(c: CallbackQuery):
    await db.set_state(c.from_user.id, None)
    await c.answer()
    await safe_edit(c, "❌ Konkurs bekor qilindi.")
    await c.message.answer("Bosh menyu", reply_markup=main_kb(c.from_user.id in ADMIN_IDS))


@router.callback_query(F.data == "cfm:yes")
async def cb_cfm_yes(c: CallbackQuery, bot: Bot):
    uid = c.from_user.id
    state, data = await db.get_state(uid)
    if state != "c_confirm":
        await c.answer("Bu so'rov eskirgan.", show_alert=True)
        return
    ch = await db.get_user_channel(uid, data["channel"])
    if not ch:
        await c.answer("Kanal topilmadi (o'chirilgan?).", show_alert=True)
        return
    await c.answer("⏳ Joylanmoqda…")
    await db.set_state(uid, None)  # ikki marta bosishdan himoya
    end = datetime.fromisoformat(data["end_at"])
    cid = await db.create_contest(uid, ch, end, data["mode"], data["winners"])
    try:
        sent = await bot.copy_message(ch["chat_id"], data["src_chat"], data["src_msg"], reply_markup=join_markup(cid))
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        await db.delete_contest(cid)
        log.error("Konkurs postini yuborib bo'lmadi: %s", e)
        await safe_edit(c, "❌ Kanalga yuborib bo'lmadi. Bot kanalda admin ekanini va post yuborish huquqini tekshiring.")
        return
    await db.set_post(cid, sent.message_id)
    contest = await db.get_contest(cid)
    link = post_link(contest)
    await safe_edit(c, "✅ <b>Konkurs muvaffaqiyatli kanalga joylandi!</b>"
                       + (f"\n🔗 <a href=\"{link}\">Postni ko'rish</a>" if link else ""))
    await c.message.answer(f"🆔 Konkurs raqami: <b>#{cid}</b>\nBoshqarish: «{BTN_MY}»",
                           reply_markup=main_kb(uid in ADMIN_IDS))
    if not MINIAPP_SHORT and not BOT_HAS_MAIN_APP:
        await c.message.answer(
            "ℹ️ <i>Mini App ulanmagan: Render'da MINIAPP_SHORT_NAME ni kiriting (BotFather → /newapp), "
            "shunda «Qatnashish» tugmasi to'g'ridan-to'g'ri Mini App'ni ochadi.</i>")


# -------------------------------------------------------------- KONKURSLARIM
def contest_card(c, show_owner: bool = False) -> str:
    st = "🟢 Faol" if c["status"] == "active" else "🏁 Yakunlangan"
    mode = "🎲 Tasodifiy" if c["mode"] == "random" else "📊 Ballar tizimi"
    lines = [
        f"🎁 <b>Konkurs #{c['id']}</b>",
        f"📣 Kanal: {esc(c['channel_title'])}",
        f"📌 Holat: {st}",
        f"👥 Ishtirokchilar: <b>{c['pcount']}</b>",
        f"🏆 Usul: {mode}" + (f" ({c['winners_count']} ta g'olib)" if c["mode"] == "random" else ""),
        f"⏰ Tugash: {fmt_dt(c['end_at'])}",
    ]
    if show_owner:
        lines.append(f"👤 Egasi: <code>{c['owner_id']}</code>")
    link = post_link(c)
    if link:
        lines.append(f'🔗 <a href="{link}">Postni ko\'rish</a>')
    if c["status"] == "finished" and c["mode"] == "random":
        ws = c["winners"] or []
        if ws:
            lines.append("\n🏆 <b>G'oliblar:</b>")
            lines += [f"{i}. {mention(w['user_id'], w['first_name'], w['username'])} (№{w['seq']})"
                      for i, w in enumerate(ws, 1)]
        else:
            lines.append("\nG'olib yo'q (ishtirokchi bo'lmagan).")
    return "\n".join(lines)


def contest_buttons(c, scope: str) -> InlineKeyboardMarkup:
    cid = c["id"]
    rows = []
    if c["status"] == "active":
        rows.append([ib("🏁 Hozir yakunlash", f"ctf:{cid}", style="primary")])
    elif c["mode"] == "random":
        rows.append([ib("🔄 Qayta g'olib tanlash", f"ctr:{cid}", style="success")])
    rows.append([ib("👥 Ishtirokchilar (fayl)", f"ctp:{cid}")])
    rows.append([ib("🗑 O'chirish", f"ctd:{cid}", style="danger"), ib("⬅️ Orqaga", f"ctl:{scope}")])
    return ikb(rows)


def list_markup(rows) -> InlineKeyboardMarkup:
    kb_rows = []
    for c in rows:
        icon = "🟢" if c["status"] == "active" else "🏁"
        kb_rows.append([ib(f"{icon} #{c['id']} · {c['channel_title']} · 👥{c['pcount']}", f"ct:{c['id']}")])
    return ikb(kb_rows)


@router.message(F.text == BTN_MY)
async def btn_my(m: Message):
    await db.set_state(m.from_user.id, None)
    rows = await db.list_contests(owner=m.from_user.id)
    if not rows:
        await m.answer("Sizda hali konkurslar yo'q. «🎉 Konkurs yaratish» ni bosing.")
        return
    await m.answer("🗂 <b>Sizning konkurslaringiz:</b>", reply_markup=list_markup(rows))


@router.message(F.text == BTN_A_CONTESTS, IsAdmin())
async def btn_all_contests(m: Message):
    await db.set_state(m.from_user.id, None)
    rows = await db.list_contests(owner=None)
    if not rows:
        await m.answer("Konkurslar yo'q.")
        return
    await m.answer("🎁 <b>Oxirgi 15 ta konkurs:</b>", reply_markup=list_markup(rows))


async def load_manageable(c: CallbackQuery, cid: int):
    contest = await db.get_contest(cid)
    if not contest:
        await c.answer("Konkurs topilmadi.", show_alert=True)
        return None
    if contest["owner_id"] != c.from_user.id and c.from_user.id not in ADMIN_IDS:
        await c.answer("Ruxsat yo'q.", show_alert=True)
        return None
    return contest


def scope_for(uid: int, contest) -> str:
    return "a" if uid in ADMIN_IDS and contest["owner_id"] != uid else "m"


@router.callback_query(F.data.startswith("ctl:"))
async def cb_ctl(c: CallbackQuery):
    scope = c.data[4:]
    rows = await db.list_contests(owner=None if scope == "a" and c.from_user.id in ADMIN_IDS else c.from_user.id)
    await c.answer()
    await safe_edit(c, "🎁 <b>Konkurslar:</b>" if rows else "Konkurslar yo'q.", list_markup(rows))


@router.callback_query(F.data.regexp(r"^ct:\d+$"))
async def cb_ct(c: CallbackQuery):
    contest = await load_manageable(c, int(c.data[3:]))
    if not contest:
        return
    await c.answer()
    sc = scope_for(c.from_user.id, contest)
    await safe_edit(c, contest_card(contest, show_owner=sc == "a"), contest_buttons(contest, sc))


@router.callback_query(F.data.startswith("ctp:"))
async def cb_ctp(c: CallbackQuery):
    contest = await load_manageable(c, int(c.data[4:]))
    if not contest:
        return
    rows = await db.participants(contest["id"])
    if not rows:
        await c.answer("Hozircha ishtirokchilar yo'q.", show_alert=True)
        return
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["raqam", "user_id", "ism", "username", "qo'shilgan_vaqt"])
    for r in rows:
        w.writerow([r["seq"], r["user_id"], r["first_name"], r["username"] or "", fmt_dt(r["joined_at"])])
    await c.answer()
    await c.message.answer_document(
        BufferedInputFile(buf.getvalue().encode("utf-8-sig"), filename=f"konkurs_{contest['id']}_ishtirokchilar.csv"),
        caption=f"👥 Konkurs #{contest['id']} — ishtirokchilar: {len(rows)}")


@router.callback_query(F.data.startswith("ctf:"))
async def cb_ctf(c: CallbackQuery):
    contest = await load_manageable(c, int(c.data[4:]))
    if not contest:
        return
    await c.answer()
    await safe_edit(c, f"🏁 Konkurs <b>#{contest['id']}</b> ni hoziroq yakunlaymizmi?",
                    ikb([[ib("✅ Ha, yakunlash", f"ctfy:{contest['id']}", style="success"),
                          ib("⬅️ Yo'q", f"ct:{contest['id']}")]]))


@router.callback_query(F.data.startswith("ctfy:"))
async def cb_ctfy(c: CallbackQuery, bot: Bot):
    contest = await load_manageable(c, int(c.data[5:]))
    if not contest:
        return
    await c.answer("⏳")
    res = await finish_and_announce(bot, contest["id"])
    contest = await db.get_contest(contest["id"])
    sc = scope_for(c.from_user.id, contest)
    prefix = "" if res else "⚠️ Konkurs allaqachon yakunlangan.\n\n"
    await safe_edit(c, prefix + contest_card(contest, sc == "a"), contest_buttons(contest, sc))


@router.callback_query(F.data.startswith("ctr:"))
async def cb_ctr(c: CallbackQuery, bot: Bot):
    contest = await load_manageable(c, int(c.data[4:]))
    if not contest:
        return
    res = await db.redraw(contest["id"])
    if not res:
        await c.answer("Qayta tanlab bo'lmadi.", show_alert=True)
        return
    await c.answer("🔄 Yangi g'oliblar tanlandi")
    await announce_result(bot, res, redraw=True)
    contest = await db.get_contest(contest["id"])
    sc = scope_for(c.from_user.id, contest)
    await safe_edit(c, contest_card(contest, sc == "a"), contest_buttons(contest, sc))


@router.callback_query(F.data.startswith("ctd:"))
async def cb_ctd(c: CallbackQuery):
    contest = await load_manageable(c, int(c.data[4:]))
    if not contest:
        return
    await c.answer()
    await safe_edit(c, f"🗑 Konkurs <b>#{contest['id']}</b> o'chirilsinmi? Ishtirokchilar ro'yxati ham yo'qoladi, "
                       "kanaldagi post ham o'chirilishga urinib ko'riladi.",
                    ikb([[ib("🗑 Ha, o'chirish", f"ctdy:{contest['id']}", style="danger"),
                          ib("⬅️ Yo'q", f"ct:{contest['id']}")]]))


@router.callback_query(F.data.startswith("ctdy:"))
async def cb_ctdy(c: CallbackQuery, bot: Bot):
    contest = await load_manageable(c, int(c.data[5:]))
    if not contest:
        return
    if contest["post_message_id"]:
        try:
            await bot.delete_message(contest["channel_chat_id"], contest["post_message_id"])
        except (TelegramBadRequest, TelegramForbiddenError):
            pass
    await db.delete_contest(contest["id"])
    await c.answer("🗑 O'chirildi")
    await safe_edit(c, f"🗑 Konkurs #{contest['id']} o'chirildi.")


# ------------------------------------------------- KONKURSNI YAKUNLASH / E'LON
async def finish_and_announce(bot: Bot, cid: int):
    res = await db.finish_contest(cid)
    if res:
        await announce_result(bot, res)
    return res


async def announce_result(bot: Bot, c: dict, redraw: bool = False) -> None:
    chat, post = c["channel_chat_id"], c["post_message_id"]
    if not redraw and post:
        try:
            await bot.edit_message_reply_markup(
                chat_id=chat, message_id=post, reply_markup=ikb([[ib("🏁 Konkurs yakunlandi", "ended")]]))
        except (TelegramBadRequest, TelegramForbiddenError):
            pass
    medals = ["🥇", "🥈", "🥉"]
    if c["mode"] == "random":
        ws = c["winners"]
        if ws:
            lines = [f"{medals[i] if i < 3 else str(i + 1) + '.'} {mention(w['user_id'], w['first_name'], w['username'])} (№{w['seq']})"
                     for i, w in enumerate(ws)]
            body = "🏆 <b>G'oliblar:</b>\n" + "\n".join(lines) + "\n\nTabriklaymiz! 🎉"
        else:
            body = "Afsuski, konkursda ishtirokchilar bo'lmadi."
    else:
        body = "📊 G'oliblar ballar bo'yicha tez orada e'lon qilinadi."
    title = "🔄 <b>G'oliblar qayta tanlandi!</b>" if redraw else "🏁 <b>Konkurs yakunlandi!</b>"
    text = f"{title}\n👥 Ishtirokchilar: <b>{c['pcount']}</b>\n\n{body}"
    try:
        await bot.send_message(chat, text, reply_parameters=ReplyParameters(
            message_id=post, allow_sending_without_reply=True) if post else None)
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        log.warning("G'oliblarni kanalga yuborib bo'lmadi: %s", e)
    try:
        await bot.send_message(c["owner_id"], f"✅ Konkurs <b>#{c['id']}</b> yakunlandi.\n\n{text}")
    except (TelegramBadRequest, TelegramForbiddenError):
        pass


async def scheduler(bot: Bot) -> None:
    while True:
        try:
            for cid in await db.due_contests():
                await finish_and_announce(bot, cid)
        except Exception:
            log.exception("Scheduler xatosi")
        await asyncio.sleep(30)


# ------------------------------------------------------------------- MUROJAAT
@router.message(F.text == BTN_SUPPORT)
async def btn_support(m: Message):
    if not FLAGS["support_on"] and m.from_user.id not in ADMIN_IDS:
        await m.answer("⛔ Murojaat bo'limi vaqtincha o'chirilgan.")
        return
    await db.set_state(m.from_user.id, "support")
    await m.answer("✍️ Xabaringizni yozing (matn, rasm, video — bo'ladi). Adminga yuboraman:", reply_markup=CANCEL_KB)


@router.message(InState("support"))
async def st_support(m: Message, bot: Bot):
    u = m.from_user
    head = (f"📩 <b>Yangi murojaat</b>\n👤 {esc(u.first_name)}"
            + (f" (@{esc(u.username)})" if u.username else "") + f"\n🆔 <code>{u.id}</code>")
    delivered = 0
    for aid in ADMIN_IDS:
        try:
            h = await bot.send_message(aid, head, reply_markup=ikb([[ib("✍️ Javob berish", f"rep:{u.id}", style="success")]]))
            await bot.copy_message(aid, m.chat.id, m.message_id, reply_parameters=ReplyParameters(message_id=h.message_id))
            delivered += 1
        except (TelegramBadRequest, TelegramForbiddenError):
            continue
    if delivered:
        await go_home(m, "✅ Xabaringiz adminga yuborildi. Javobni shu yerda olasiz.")
    else:
        await go_home(m, "❌ Hozir xabarni yetkazib bo'lmadi. Keyinroq urinib ko'ring.")


@router.callback_query(F.data.startswith("rep:"), IsAdmin())
async def cb_rep(c: CallbackQuery):
    await db.set_state(c.from_user.id, "a_reply", {"to": int(c.data[4:])})
    await c.answer()
    await c.message.answer(f"✍️ Foydalanuvchiga javobingizni yozing (ID: <code>{c.data[4:]}</code>):", reply_markup=CANCEL_KB)


@router.message(InState("a_reply"), IsAdmin())
async def st_a_reply(m: Message, bot: Bot):
    _, data = await db.get_state(m.from_user.id)
    try:
        await bot.send_message(data["to"], "📩 <b>Admin javobi:</b>")
        await bot.copy_message(data["to"], m.chat.id, m.message_id)
        txt = "✅ Javob yuborildi."
    except (TelegramBadRequest, TelegramForbiddenError):
        txt = "❌ Foydalanuvchiga yuborib bo'lmadi (botni bloklagan bo'lishi mumkin)."
    await db.set_state(m.from_user.id, None)
    await m.answer(txt, reply_markup=ADMIN_KB)


# ============================================================ ADMIN: STATISTIKA
@router.message(F.text == BTN_A_STATS, IsAdmin())
async def a_stats(m: Message):
    await db.set_state(m.from_user.id, None)
    await m.answer(await stats_text(), reply_markup=stats_kb())


# ==================================================== ADMIN: MAJBURIY OBUNA
async def mand_view() -> tuple[str, InlineKeyboardMarkup]:
    enabled = (await db.get_setting("mand_enabled")) != "0"
    rows = await db.list_mand()
    holat = "🟢 Yoqilgan" if enabled else "🔴 O'chirilgan"
    text = (
        "📢 <b>Majburiy obuna</b>\n\n"
        f"Holat: {holat}\n"
        "Foydalanuvchilar botdan va konkursda qatnashishdan oldin quyidagi kanallarga obuna bo'lishi shart.\n\n"
        + ("\n".join(f"{i}. {esc(r['title'])}" for i, r in enumerate(rows, 1)) if rows else "Kanallar ulanmagan.")
    )
    kb_rows = [[ib("🔴 O'chirish" if enabled else "🟢 Yoqish", "ms:toggle", style="danger" if enabled else "success")]]
    for r in rows:
        u = ch_url(r)
        kb_rows.append([ib(f"📣 {r['title']}", url=u) if u else ib(f"📣 {r['title']}", "noop"),
                        ib("🗑", f"ms:del:{r['chat_id']}", style="danger")])
    kb_rows.append([ib("➕ Kanal qo'shish", "ms:add", style="primary")])
    return text, ikb(kb_rows)


@router.message(F.text == BTN_A_SUBS, IsAdmin())
async def a_subs(m: Message):
    await db.set_state(m.from_user.id, None)
    text, markup = await mand_view()
    await m.answer(text, reply_markup=markup)


@router.callback_query(F.data == "ms:toggle", IsAdmin())
async def cb_ms_toggle(c: CallbackQuery):
    enabled = (await db.get_setting("mand_enabled")) != "0"
    await db.set_setting("mand_enabled", "0" if enabled else "1")
    await c.answer("Yangilandi")
    text, markup = await mand_view()
    await safe_edit(c, text, markup)


@router.callback_query(F.data.startswith("ms:del:"), IsAdmin())
async def cb_ms_del(c: CallbackQuery):
    await db.del_mand(int(c.data.split(":")[2]))
    await c.answer("🗑 O'chirildi")
    text, markup = await mand_view()
    await safe_edit(c, text, markup)


@router.callback_query(F.data == "ms:add", IsAdmin())
async def cb_ms_add(c: CallbackQuery):
    await db.set_state(c.from_user.id, "a_add_ms")
    await c.answer()
    await c.message.answer(ADD_CH_HELP.replace("(xabar yuborish huquqi bilan)", "(a'zolarni ko'rish uchun)"),
                           reply_markup=CANCEL_KB)


@router.message(InState("a_add_ms"), IsAdmin())
async def st_a_add_ms(m: Message, bot: Bot):
    try:
        ch = await resolve_channel(bot, m, check_user=None, need_post=False)
    except ValueError as e:
        await m.answer(f"❌ {esc(e)}\n\nQayta urinib ko'ring yoki «{BTN_CANCEL}» ni bosing.")
        return
    await db.add_mand(ch)
    await db.set_state(m.from_user.id, None)
    await m.answer(f"✅ Majburiy obunaga qo'shildi: <b>{esc(ch['title'])}</b>", reply_markup=ADMIN_KB)
    text, markup = await mand_view()
    await m.answer(text, reply_markup=markup)


# ========================================================= ADMIN: XABAR YUBORISH
@router.message(F.text == BTN_A_BCAST, IsAdmin())
async def a_bcast(m: Message):
    await db.set_state(m.from_user.id, "a_bcast")
    await m.answer("📨 Barcha foydalanuvchilarga yuboriladigan xabarni yuboring (matn, rasm, video, fayl…):",
                   reply_markup=CANCEL_KB)


@router.message(InState("a_bcast"), IsAdmin())
async def st_a_bcast(m: Message, bot: Bot):
    await db.set_state(m.from_user.id, "a_bcast_confirm", {"chat": m.chat.id, "msg": m.message_id})
    await m.answer("👀 <b>Xabar ko'rinishi:</b>")
    await bot.copy_message(m.chat.id, m.chat.id, m.message_id)
    rows, row = [], []
    for k, (label, _) in AUDIENCES.items():
        row.append(ib(f"{label} ({len(await audience_ids(k))})", f"bc:go:{k}", style="success" if k == "all" else "primary"))
        if len(row) == 2:
            rows.append(row); row = []
    if row:
        rows.append(row)
    rows.append([ib("❌ Bekor qilish", "bc:no", style="danger")])
    await m.answer("🎯 <b>Kimlarga yuborilsin?</b> (bloklanganlar va botni to'xtatganlar kirmaydi)", reply_markup=ikb(rows))


@router.callback_query(F.data == "bc:no", IsAdmin())
async def cb_bc_no(c: CallbackQuery):
    await db.set_state(c.from_user.id, None)
    await c.answer()
    await safe_edit(c, "❌ Yuborish bekor qilindi.")
    await c.message.answer("Admin panel", reply_markup=ADMIN_KB)


@router.callback_query(F.data.startswith("bc:go:"), IsAdmin())
async def cb_bc_yes(c: CallbackQuery, bot: Bot):
    state, data = await db.get_state(c.from_user.id)
    if state != "a_bcast_confirm":
        await c.answer("Eskirgan so'rov.", show_alert=True)
        return
    ids = await audience_ids(c.data.split(":")[2])
    await db.set_state(c.from_user.id, None)
    await c.answer("🚀 Boshlandi")
    await safe_edit(c, f"📨 Yuborish boshlandi… ({len(ids)} ta)")
    task = asyncio.create_task(run_broadcast(bot, data["chat"], data["msg"], c.message, ids))
    BG_TASKS.add(task)
    task.add_done_callback(BG_TASKS.discard)
    await c.message.answer("Admin panel", reply_markup=ADMIN_KB)


async def run_broadcast(bot: Bot, from_chat: int, msg_id: int, status_msg: Message, ids: list[int]) -> None:
    ok = fail = 0
    for i, uid in enumerate(ids, 1):
        for _ in range(2):
            try:
                await bot.copy_message(uid, from_chat, msg_id)
                ok += 1
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except TelegramForbiddenError:
                fail += 1
                await db.set_inactive(uid)
                break
            except Exception:
                fail += 1
                break
        else:
            fail += 1
        if i % 100 == 0:
            try:
                await status_msg.edit_text(f"📨 Yuborilmoqda… {i}/{len(ids)}")
            except TelegramBadRequest:
                pass
        await asyncio.sleep(0.05)  # Telegram limiti ~30 xabar/s
    try:
        await status_msg.edit_text(f"✅ <b>Xabar yuborish tugadi</b>\n\n📬 Yetkazildi: {ok}\n🚫 Yetkazilmadi: {fail}")
    except TelegramBadRequest:
        await bot.send_message(status_msg.chat.id, f"✅ Tugadi. Yetkazildi: {ok}, yetkazilmadi: {fail}")


# ============================================================ ADMIN: KENGAYTIRILGAN PANEL
admin_router = Router()
admin_router.message.filter(IsAdmin())
admin_router.callback_query.filter(IsAdmin())

FLAG_KEYS = {"maint": "0", "create_on": "1", "support_on": "1", "notify_new": "0"}


async def load_admin_extras() -> None:
    """Bazadan: qo'shimcha adminlar, bloklanganlar va sozlamalar."""
    for r in await db.pool.fetch("SELECT user_id FROM bot_admins"):
        ADMIN_IDS.add(r["user_id"])
    BANNED.clear()
    BANNED.update(r["user_id"] for r in await db.pool.fetch("SELECT user_id FROM bot_users WHERE banned"))
    for k, d in FLAG_KEYS.items():
        FLAGS[k] = ((await db.get_setting(k)) or d) == "1"
    try:
        FLAGS["max_contests"] = int((await db.get_setting("max_contests")) or 0)
    except ValueError:
        FLAGS["max_contests"] = 0


def mini_user(r) -> str:
    name = esc(r["first_name"] or "—")
    return f"{name}" + (f" (@{esc(r['username'])})" if r["username"] else "")


# ---------------------------------------------------------------- menyu tugmalari
@admin_router.message(F.text == BTN_A_USERS)
async def a_users(m: Message):
    await db.set_state(m.from_user.id, None)
    total = await db.pool.fetchval("SELECT count(*) FROM bot_users")
    await m.answer(
        f"👤 <b>Foydalanuvchilar</b>\n\nJami: <b>{total}</b> · bloklangan: <b>{len(BANNED)}</b>\n"
        "Qidirish: ID, @username yoki ism bo'yicha.",
        reply_markup=ikb([
            [ib("🔎 Qidirish", "adm:find", style="primary"), ib("🆕 So'nggi 10 ta", "adm:recent", style="success")],
            [ib("🏆 Eng faollar", "adm:active", style="primary"), ib("🚫 Bloklanganlar", "adm:bans", style="danger")],
        ]))


@admin_router.message(F.text == BTN_A_BANS)
async def a_bans(m: Message):
    await db.set_state(m.from_user.id, None)
    text, kb = await bans_view()
    await m.answer(text, reply_markup=kb)


async def bans_view():
    rows = await db.pool.fetch("SELECT * FROM bot_users WHERE banned ORDER BY banned_at DESC NULLS LAST LIMIT 30")
    if not rows:
        return "🚫 <b>Bloklanganlar</b>\n\nHozircha hech kim bloklanmagan.", ikb([])
    kb = [[ib(f"🚫 {r['first_name'] or r['user_id']} · {r['user_id']}", f"adm:u:{r['user_id']}", style="danger")] for r in rows]
    return f"🚫 <b>Bloklanganlar</b> ({len(rows)}):", ikb(kb)


@admin_router.callback_query(F.data == "adm:bans")
async def cb_bans(c: CallbackQuery):
    text, kb = await bans_view()
    await c.answer()
    await safe_edit(c, text, kb)


@admin_router.callback_query(F.data == "adm:recent")
async def cb_recent(c: CallbackQuery):
    rows = await db.pool.fetch("SELECT * FROM bot_users ORDER BY joined_at DESC LIMIT 10")
    await c.answer()
    await safe_edit(c, "🆕 <b>So'nggi qo'shilganlar:</b>", users_list_kb(rows))


@admin_router.callback_query(F.data == "adm:active")
async def cb_active(c: CallbackQuery):
    rows = await db.pool.fetch(
        """SELECT u.*, count(p.*) AS n FROM bot_users u JOIN contest_participants p ON p.user_id=u.user_id
           GROUP BY u.user_id ORDER BY n DESC LIMIT 10""")
    await c.answer()
    if not rows:
        await safe_edit(c, "Hozircha ma'lumot yo'q.")
        return
    await safe_edit(c, "🏆 <b>Eng ko'p konkursda qatnashganlar:</b>",
                    ikb([[ib(f"{r['first_name'] or r['user_id']} · 🎁{r['n']}", f"adm:u:{r['user_id']}")] for r in rows]))


def users_list_kb(rows) -> InlineKeyboardMarkup:
    return ikb([[ib(f"{'🚫 ' if r['banned'] else ''}{r['first_name'] or '—'}"
                    f"{' @' + r['username'] if r['username'] else ''} · {r['user_id']}", f"adm:u:{r['user_id']}")]
                for r in rows])


@admin_router.callback_query(F.data == "adm:find")
async def cb_find(c: CallbackQuery):
    await db.set_state(c.from_user.id, "a_find")
    await c.answer()
    await c.message.answer("🔎 Foydalanuvchi ID, @username yoki ismini yozing (yoki uning xabarini forward qiling):",
                           reply_markup=CANCEL_KB)


@admin_router.message(InState("a_find"), ~F.text.in_(MENU_TEXTS))
async def st_find(m: Message):
    uid = None
    if m.forward_origin and getattr(m.forward_origin, "sender_user", None):
        uid = m.forward_origin.sender_user.id
    q = (m.text or "").strip()
    if uid:
        rows = await db.pool.fetch("SELECT * FROM bot_users WHERE user_id=$1", uid)
    elif q.lstrip("-").isdigit():
        rows = await db.pool.fetch("SELECT * FROM bot_users WHERE user_id=$1", int(q))
    elif q:
        like = f"%{q.lstrip('@')}%"
        rows = await db.pool.fetch(
            "SELECT * FROM bot_users WHERE username ILIKE $1 OR first_name ILIKE $1 ORDER BY joined_at DESC LIMIT 10", like)
    else:
        rows = []
    await db.set_state(m.from_user.id, None)
    if not rows:
        await m.answer("❌ Foydalanuvchi topilmadi.", reply_markup=ADMIN_KB)
        return
    await m.answer("✅ Natija:", reply_markup=ADMIN_KB)
    if len(rows) == 1:
        text, kb = await user_card(rows[0]["user_id"])
        await m.answer(text, reply_markup=kb)
    else:
        await m.answer(f"Topildi: {len(rows)} ta", reply_markup=users_list_kb(rows))


async def user_card(uid: int):
    r = await db.pool.fetchrow("SELECT * FROM bot_users WHERE user_id=$1", uid)
    if not r:
        return "Foydalanuvchi topilmadi.", ikb([])
    owned = await db.pool.fetchrow(
        "SELECT count(*) AS n, count(*) FILTER (WHERE status='active') AS a FROM contests WHERE owner_id=$1", uid)
    parts = await db.pool.fetchval("SELECT count(*) FROM contest_participants WHERE user_id=$1", uid)
    chans = await db.pool.fetchval("SELECT count(*) FROM user_channels WHERE owner_id=$1", uid)
    is_adm = uid in ADMIN_IDS
    banned = r["banned"]
    text = (
        f"👤 <b>{mini_user(r)}</b>\n🆔 <code>{uid}</code>\n"
        f"{'👮 Admin' + chr(10) if is_adm else ''}"
        f"📅 Qo'shilgan: {fmt_dt(r['joined_at'])}\n"
        f"📶 Holat: {'🟢 faol' if r['active'] else '⚪️ botni to‘xtatgan'}"
        f"{' · 🚫 <b>BLOKLANGAN</b>' if banned else ''}\n\n"
        f"🎁 Yaratgan konkurslari: <b>{owned['n']}</b> (faol: {owned['a']})\n"
        f"👥 Qatnashgan konkurslari: <b>{parts}</b>\n"
        f"📣 Ulagan kanallari: <b>{chans}</b>\n"
        f"🔗 <a href=\"tg://user?id={uid}\">Profilni ochish</a>"
    )
    rows = [[ib("✉️ Xabar yuborish", f"adm:dm:{uid}", style="primary"),
             ib("🎁 Konkurslari", f"adm:uc:{uid}", style="success")]]
    if not is_adm:
        rows.append([ib("✅ Blokdan chiqarish" if banned else "🚫 Bloklash", f"adm:ban:{uid}",
                        style="success" if banned else "danger")])
    return text, ikb(rows)


@admin_router.callback_query(F.data.regexp(r"^adm:u:\d+$"))
async def cb_user(c: CallbackQuery):
    text, kb = await user_card(int(c.data.split(":")[2]))
    await c.answer()
    await c.message.answer(text, reply_markup=kb, disable_web_page_preview=True)


@admin_router.callback_query(F.data.regexp(r"^adm:ban:\d+$"))
async def cb_ban(c: CallbackQuery, bot: Bot):
    uid = int(c.data.split(":")[2])
    if uid in ADMIN_IDS:
        await c.answer("Adminni bloklab bo'lmaydi.", show_alert=True)
        return
    now_banned = uid not in BANNED
    await db.pool.execute("UPDATE bot_users SET banned=$2, banned_at=CASE WHEN $2 THEN now() ELSE NULL END WHERE user_id=$1",
                          uid, now_banned)
    (BANNED.add if now_banned else BANNED.discard)(uid)
    try:
        await bot.send_message(uid, "🚫 Siz admin tomonidan bloklandingiz." if now_banned
                               else "✅ Blokdan chiqarildingiz. Botdan foydalanishingiz mumkin.")
    except (TelegramBadRequest, TelegramForbiddenError):
        pass
    await c.answer("🚫 Bloklandi" if now_banned else "✅ Blokdan chiqarildi", show_alert=True)
    text, kb = await user_card(uid)
    await safe_edit(c, text, kb)


@admin_router.callback_query(F.data.regexp(r"^adm:uc:\d+$"))
async def cb_user_contests(c: CallbackQuery):
    rows = await db.list_contests(owner=int(c.data.split(":")[2]))
    if not rows:
        await c.answer("Bu foydalanuvchida konkurslar yo'q.", show_alert=True)
        return
    await c.answer()
    await c.message.answer("🎁 <b>Konkurslari:</b>", reply_markup=list_markup(rows))


@admin_router.callback_query(F.data.regexp(r"^adm:dm:\d+$"))
async def cb_dm(c: CallbackQuery):
    uid = int(c.data.split(":")[2])
    await db.set_state(c.from_user.id, "a_dm", {"to": uid})
    await c.answer()
    await c.message.answer(f"✉️ <code>{uid}</code> ga yuboriladigan xabarni yozing (matn, rasm, video…):", reply_markup=CANCEL_KB)


@admin_router.message(InState("a_dm"), ~F.text.in_(MENU_TEXTS))
async def st_dm(m: Message, bot: Bot):
    _, data = await db.get_state(m.from_user.id)
    await db.set_state(m.from_user.id, None)
    try:
        await bot.copy_message(data["to"], m.chat.id, m.message_id)
        await m.answer("✅ Yuborildi.", reply_markup=ADMIN_KB)
    except (TelegramBadRequest, TelegramForbiddenError):
        await m.answer("❌ Yetkazib bo'lmadi (foydalanuvchi botni to'xtatgan bo'lishi mumkin).", reply_markup=ADMIN_KB)


# ---------------------------------------------------------------- ADMINLAR
async def admins_view():
    extra = {r["user_id"]: r for r in await db.pool.fetch("SELECT * FROM bot_admins ORDER BY added_at")}
    names = {r["user_id"]: r for r in await db.pool.fetch(
        "SELECT user_id, first_name, username FROM bot_users WHERE user_id = ANY($1::bigint[])", list(ADMIN_IDS))}

    def nm(i):
        r = names.get(i)
        return f"{mini_user(r)} — <code>{i}</code>" if r else f"<code>{i}</code>"

    lines = ["👮 <b>Adminlar</b>\n", "<b>Asosiy (egalar):</b>"] + [f"👑 {nm(i)}" for i in sorted(OWNER_IDS)]
    if extra:
        lines += ["", "<b>Qo'shilgan adminlar:</b>"] + [f"👮 {nm(i)}" for i in extra]
    kb = [[ib("➕ Admin qo'shish", "adm:ad:add", style="success")]]
    for i in extra:
        kb.append([ib(f"🗑 {names[i]['first_name'] if i in names else i}", f"adm:ad:del:{i}", style="danger")])
    return "\n".join(lines), ikb(kb)


@admin_router.message(F.text == BTN_A_ADMINS)
async def a_admins(m: Message):
    await db.set_state(m.from_user.id, None)
    text, kb = await admins_view()
    await m.answer(text, reply_markup=kb)


@admin_router.callback_query(F.data == "adm:ad:add")
async def cb_ad_add(c: CallbackQuery):
    if c.from_user.id not in OWNER_IDS:
        await c.answer("Faqat asosiy adminlar admin qo'sha oladi.", show_alert=True)
        return
    await db.set_state(c.from_user.id, "a_add_admin")
    await c.answer()
    await c.message.answer("👮 Yangi adminning ID raqamini yuboring (yoki uning xabarini forward qiling).\n"
                           "U avval botga /start bosgan bo'lishi kerak.", reply_markup=CANCEL_KB)


@admin_router.message(InState("a_add_admin"), ~F.text.in_(MENU_TEXTS))
async def st_add_admin(m: Message, bot: Bot):
    uid = None
    if m.forward_origin and getattr(m.forward_origin, "sender_user", None):
        uid = m.forward_origin.sender_user.id
    elif (m.text or "").strip().isdigit():
        uid = int(m.text.strip())
    if not uid:
        await m.answer("❌ ID raqam yuboring.")
        return
    await db.set_state(m.from_user.id, None)
    await db.pool.execute("INSERT INTO bot_admins(user_id, added_by) VALUES($1,$2) ON CONFLICT DO NOTHING", uid, m.from_user.id)
    ADMIN_IDS.add(uid)
    BANNED.discard(uid)
    await db.pool.execute("UPDATE bot_users SET banned=FALSE WHERE user_id=$1", uid)
    try:
        await bot.send_message(uid, "👮 Siz admin etib tayinlandingiz! /panel buyrug'ini yuboring.",
                               reply_markup=main_kb(True))
    except (TelegramBadRequest, TelegramForbiddenError):
        pass
    text, kb = await admins_view()
    await m.answer("✅ Admin qo'shildi.", reply_markup=ADMIN_KB)
    await m.answer(text, reply_markup=kb)


@admin_router.callback_query(F.data.regexp(r"^adm:ad:del:\d+$"))
async def cb_ad_del(c: CallbackQuery):
    if c.from_user.id not in OWNER_IDS:
        await c.answer("Faqat asosiy adminlar o'chira oladi.", show_alert=True)
        return
    uid = int(c.data.split(":")[3])
    if uid in OWNER_IDS:
        await c.answer("Asosiy adminni o'chirib bo'lmaydi.", show_alert=True)
        return
    await db.pool.execute("DELETE FROM bot_admins WHERE user_id=$1", uid)
    ADMIN_IDS.discard(uid)
    await c.answer("🗑 Admin o'chirildi")
    text, kb = await admins_view()
    await safe_edit(c, text, kb)


# ---------------------------------------------------------------- SOZLAMALAR
def settings_view():
    f = FLAGS
    mx = f["max_contests"]
    text = (
        "🛠 <b>Bot sozlamalari</b>\n\n"
        f"🛠 Texnik ishlar: <b>{'YOQILGAN (foydalanuvchilar kira olmaydi)' if f['maint'] else 'o‘chiq'}</b>\n"
        f"🎉 Konkurs yaratish: <b>{'ruxsat' if f['create_on'] else 'taqiqlangan'}</b>\n"
        f"📩 Murojaat: <b>{'yoqilgan' if f['support_on'] else 'o‘chiq'}</b>\n"
        f"🔔 Yangi foydalanuvchi xabari adminlarga: <b>{'ha' if f['notify_new'] else 'yo‘q'}</b>\n"
        f"🔢 Bir foydalanuvchiga maks. faol konkurs: <b>{mx if mx else 'cheksiz'}</b>"
    )
    kb = ikb([
        [ib("🛠 Texnik ishlar: " + ("🔴 O'chirish" if f["maint"] else "🟡 Yoqish"), "adm:set:maint",
            style="danger" if f["maint"] else "primary")],
        [ib("🎉 Konkurs yaratish: " + ("✅ ruxsat" if f["create_on"] else "⛔ taqiq"), "adm:set:create_on",
            style="success" if f["create_on"] else "danger")],
        [ib("📩 Murojaat: " + ("✅ yoqiq" if f["support_on"] else "⛔ o'chiq"), "adm:set:support_on",
            style="success" if f["support_on"] else "danger")],
        [ib("🔔 Yangi foydalanuvchi xabari: " + ("✅ ha" if f["notify_new"] else "⛔ yo'q"), "adm:set:notify_new",
            style="success" if f["notify_new"] else "primary")],
        [ib(f"🔢 Maks. faol konkurs: {mx if mx else '♾'}", "adm:set:max_contests", style="primary")],
        [ib("👋 Salomlashuv matnini o'zgartirish", "adm:welcome", style="success"),
         ib("♻️ Standart", "adm:welcome:reset", style="danger")],
    ])
    return text, kb


@admin_router.message(F.text == BTN_A_SETTINGS)
async def a_settings(m: Message):
    await db.set_state(m.from_user.id, None)
    text, kb = settings_view()
    await m.answer(text, reply_markup=kb)


@admin_router.callback_query(F.data.startswith("adm:set:"))
async def cb_set(c: CallbackQuery):
    key = c.data.split(":")[2]
    if key == "max_contests":
        seq = [0, 1, 2, 3, 5, 10]
        cur = FLAGS["max_contests"]
        FLAGS["max_contests"] = seq[(seq.index(cur) + 1) % len(seq)] if cur in seq else 0
        await db.set_setting("max_contests", str(FLAGS["max_contests"]))
    elif key in FLAG_KEYS:
        FLAGS[key] = not FLAGS[key]
        await db.set_setting(key, "1" if FLAGS[key] else "0")
    await c.answer("✅ Saqlandi")
    text, kb = settings_view()
    await safe_edit(c, text, kb)


@admin_router.callback_query(F.data == "adm:welcome")
async def cb_welcome(c: CallbackQuery):
    await db.set_state(c.from_user.id, "a_welcome")
    await c.answer()
    await c.message.answer(
        "👋 Yangi salomlashuv matnini yuboring (HTML mumkin: &lt;b&gt;, &lt;i&gt;, &lt;a&gt;).\n"
        "Foydalanuvchi ismi uchun <code>{name}</code> yozing.", reply_markup=CANCEL_KB)


@admin_router.message(InState("a_welcome"), F.text, ~F.text.in_(MENU_TEXTS))
async def st_welcome(m: Message):
    txt = m.html_text if m.entities else m.text
    try:
        await m.answer("👀 <b>Ko'rinishi:</b>\n\n" + txt.replace("{name}", esc(m.from_user.first_name)))
    except TelegramBadRequest:
        await m.answer("❌ Matndagi HTML noto'g'ri. Qayta yuboring.")
        return
    await db.set_setting("welcome", txt)
    await db.set_state(m.from_user.id, None)
    await m.answer("✅ Salomlashuv matni saqlandi.", reply_markup=ADMIN_KB)


@admin_router.callback_query(F.data == "adm:welcome:reset")
async def cb_welcome_reset(c: CallbackQuery):
    await db.pool.execute("DELETE FROM bot_settings WHERE key='welcome'")
    await c.answer("♻️ Standart matn qaytarildi", show_alert=True)


# ---------------------------------------------------------------- EKSPORT
@admin_router.message(F.text == BTN_A_EXPORT)
async def a_export(m: Message):
    await db.set_state(m.from_user.id, None)
    await m.answer("📤 <b>Eksport (CSV)</b>\nQaysi ma'lumotni yuklab olamiz?", reply_markup=ikb([
        [ib("👥 Foydalanuvchilar", "adm:exp:users", style="primary")],
        [ib("🎁 Konkurslar", "adm:exp:contests", style="success")],
        [ib("🧾 Barcha ishtirokchilar", "adm:exp:parts", style="primary")],
    ]))


async def send_csv(c: CallbackQuery, header: list, rows, name: str) -> None:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    n = 0
    for r in rows:
        w.writerow(["" if v is None else (fmt_dt(v) if isinstance(v, datetime) else v) for v in r]); n += 1
    await c.message.answer_document(
        BufferedInputFile(buf.getvalue().encode("utf-8-sig"), filename=f"{name}_{datetime.now(TZ):%Y%m%d_%H%M}.csv"),
        caption=f"📤 {name}: {n} ta qator")


@admin_router.callback_query(F.data.startswith("adm:exp:"))
async def cb_export(c: CallbackQuery):
    kind = c.data.split(":")[2]
    await c.answer("⏳ Tayyorlanmoqda…")
    if kind == "users":
        rows = await db.pool.fetch(
            "SELECT user_id, first_name, username, active, banned, joined_at FROM bot_users ORDER BY joined_at")
        await send_csv(c, ["user_id", "ism", "username", "faol", "bloklangan", "qo'shilgan"], rows, "foydalanuvchilar")
    elif kind == "contests":
        rows = await db.pool.fetch(
            """SELECT id, owner_id, channel_title, mode, winners_count, status, pcount, end_at, created_at
               FROM contests ORDER BY id""")
        await send_csv(c, ["id", "egasi", "kanal", "rejim", "g'oliblar", "holat", "ishtirokchilar", "tugash", "yaratilgan"],
                       rows, "konkurslar")
    elif kind == "parts":
        rows = await db.pool.fetch(
            """SELECT contest_id, seq, user_id, first_name, username, joined_at
               FROM contest_participants ORDER BY contest_id, seq""")
        await send_csv(c, ["konkurs", "raqam", "user_id", "ism", "username", "vaqt"], rows, "ishtirokchilar")


# ---------------------------------------------------------------- KENGAYTIRILGAN STATISTIKA
def stats_kb() -> InlineKeyboardMarkup:
    return ikb([
        [ib("📅 14 kunlik grafik", "adm:st:daily", style="primary"), ib("🏆 Top konkurslar", "adm:st:top", style="success")],
        [ib("🧑‍💼 Top tashkilotchilar", "adm:st:owners", style="primary"), ib("🔄 Yangilash", "adm:st:main", style="success")],
    ])


def bar(n: int, mx: int, width: int = 12) -> str:
    return "█" * max(1 if n else 0, round(width * n / mx)) if mx else ""


@admin_router.callback_query(F.data == "adm:st:daily")
async def cb_st_daily(c: CallbackQuery):
    rows = await db.pool.fetch(
        """SELECT d::date AS day,
             (SELECT count(*) FROM bot_users u WHERE (u.joined_at AT TIME ZONE 'Asia/Tashkent')::date = d::date) AS users,
             (SELECT count(*) FROM contest_participants p WHERE (p.joined_at AT TIME ZONE 'Asia/Tashkent')::date = d::date) AS parts
           FROM generate_series((now() AT TIME ZONE 'Asia/Tashkent')::date - 13,
                                (now() AT TIME ZONE 'Asia/Tashkent')::date, interval '1 day') d ORDER BY d""")
    mu = max([r["users"] for r in rows] + [1])
    mp = max([r["parts"] for r in rows] + [1])
    t1 = "\n".join(f"<code>{r['day']:%d.%m}</code> {bar(r['users'], mu)} {r['users']}" for r in rows)
    t2 = "\n".join(f"<code>{r['day']:%d.%m}</code> {bar(r['parts'], mp)} {r['parts']}" for r in rows)
    await c.answer()
    await safe_edit(c, f"📅 <b>Yangi foydalanuvchilar (14 kun)</b>\n{t1}\n\n🎁 <b>Konkurs ishtirokchilari (14 kun)</b>\n{t2}",
                    stats_kb())


@admin_router.callback_query(F.data == "adm:st:top")
async def cb_st_top(c: CallbackQuery):
    rows = await db.pool.fetch("SELECT id, channel_title, pcount, status FROM contests ORDER BY pcount DESC LIMIT 7")
    text = "🏆 <b>Eng ko'p ishtirokchili konkurslar</b>\n\n" + (
        "\n".join(f"{i}. #{r['id']} · {esc(r['channel_title'])} — 👥 <b>{r['pcount']}</b> "
                  f"{'🟢' if r['status'] == 'active' else '🏁'}" for i, r in enumerate(rows, 1)) or "Hozircha yo'q.")
    await c.answer()
    await safe_edit(c, text, stats_kb())


@admin_router.callback_query(F.data == "adm:st:owners")
async def cb_st_owners(c: CallbackQuery):
    rows = await db.pool.fetch(
        """SELECT c.owner_id, count(*) AS n, sum(c.pcount) AS p, max(u.first_name) AS fn, max(u.username) AS un
           FROM contests c LEFT JOIN bot_users u ON u.user_id=c.owner_id
           GROUP BY c.owner_id ORDER BY n DESC, p DESC LIMIT 7""")
    text = "🧑‍💼 <b>Eng faol tashkilotchilar</b>\n\n" + (
        "\n".join(f"{i}. {esc(r['fn'] or r['owner_id'])}{' @' + esc(r['un']) if r['un'] else ''} — "
                  f"🎁 {r['n']} · 👥 {r['p']}" for i, r in enumerate(rows, 1)) or "Hozircha yo'q.")
    await c.answer()
    await safe_edit(c, text, stats_kb())


@admin_router.callback_query(F.data == "adm:st:main")
async def cb_st_main(c: CallbackQuery):
    await c.answer("🔄")
    await safe_edit(c, await stats_text(), stats_kb())


async def stats_text() -> str:
    s = await db.stats()
    banned = await db.pool.fetchval("SELECT count(*) FROM bot_users WHERE banned")
    pday = await db.pool.fetchval(
        "SELECT count(*) FROM contest_participants WHERE joined_at >= now() - interval '24 hours'")
    return (
        "📊 <b>Bot statistikasi</b>\n\n"
        f"👤 Foydalanuvchilar: <b>{s['users']}</b> (faol: {s['active']}, 🚫 {banned})\n"
        f"🆕 Bugun qo'shilgan: <b>{s['today']}</b>\n"
        f"📆 So'nggi 7 kun: <b>{s['week']}</b>\n\n"
        f"🎁 Konkurslar: <b>{s['contests']}</b> (🟢 {s['c_active']} faol, 🏁 {s['c_done']} yakunlangan)\n"
        f"🧑‍💼 Konkurs yaratganlar: <b>{s['owners']}</b>\n"
        f"👥 Jami ishtirokchilar: <b>{s['parts']}</b> (24 soatda: {pday})\n"
        f"📣 Ulangan kanallar: <b>{s['channels']}</b>\n"
        f"📢 Majburiy obuna kanallari: <b>{s['mand']}</b>\n\n"
        f"🕒 {datetime.now(TZ).strftime('%d.%m.%Y %H:%M:%S')}"
    )


# ---------------------------------------------------------------- AUDITORIYA BO'YICHA XABAR
AUDIENCES = {
    "all": ("👥 Hammaga", "TRUE"),
    "new7": ("🆕 Oxirgi 7 kun", "joined_at >= now() - interval '7 days'"),
    "owners": ("🧑‍💼 Konkurs egalari", "user_id IN (SELECT DISTINCT owner_id FROM contests)"),
    "parts": ("🎯 Ishtirokchilar", "user_id IN (SELECT DISTINCT user_id FROM contest_participants)"),
}


async def audience_ids(kind: str) -> list[int]:
    cond = AUDIENCES.get(kind, AUDIENCES["all"])[1]
    rows = await db.pool.fetch(f"SELECT user_id FROM bot_users WHERE active AND NOT banned AND {cond}")
    return [r[0] for r in rows]


async def notify_new_user(bot: Bot, user) -> None:
    text = f"🆕 <b>Yangi foydalanuvchi</b>\n{esc(user.first_name)}" + (f" (@{esc(user.username)})" if user.username else "") + \
           f"\n🆔 <code>{user.id}</code>"
    for aid in list(ADMIN_IDS):
        try:
            await bot.send_message(aid, text, reply_markup=ikb([[ib("👤 Ko'rish", f"adm:u:{user.id}")]]))
        except (TelegramBadRequest, TelegramForbiddenError):
            pass



# ===================================================================== MINI APP
def json_resp(data: dict, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


async def page_app(_: web.Request) -> web.Response:
    return web.FileResponse(WEBAPP_FILE, headers={"Cache-Control": "no-store"})


async def page_health(_: web.Request) -> web.Response:
    return web.Response(text="ok")


async def api_join(request: web.Request) -> web.Response:
    bot: Bot = request.app["bot"]
    if db.pool is None:
        return json_resp({"status": "error"}, 503)
    try:
        body = await request.json()
        parsed = safe_parse_webapp_init_data(BOT_TOKEN, body.get("initData", ""))
        if parsed.user is None:
            raise ValueError("user yo'q")
        if (datetime.now(timezone.utc) - parsed.auth_date.astimezone(timezone.utc)).total_seconds() > 86400:
            raise ValueError("eskirgan")
        cid = int(re.sub(r"\D", "", str(body.get("contest", ""))) or 0)
    except Exception:
        return json_resp({"status": "unauthorized"}, 401)

    user = parsed.user
    if user.id in BANNED:
        return json_resp({"status": "banned"})
    if FLAGS["maint"] and user.id not in ADMIN_IDS:
        return json_resp({"status": "maintenance"})
    try:
        contest = await db.get_contest(cid)
        if not contest:
            return json_resp({"status": "not_found"})

        info = {"channel": contest["channel_title"], "count": contest["pcount"]}
        existing = await db.pool.fetchval(
            "SELECT seq FROM contest_participants WHERE contest_id=$1 AND user_id=$2", cid, user.id)
        if existing:
            return json_resp({"status": "already", "seq": existing, **info})
        if contest["status"] != "active":
            return json_resp({"status": "ended", **info})

        # --- majburiy obuna: konkurs kanali + admin belgilagan kanallar
        required = [{"chat_id": contest["channel_chat_id"], "title": contest["channel_title"],
                     "username": contest["channel_username"], "invite_link": None}]
        if (await db.get_setting("mand_enabled")) != "0":
            required += [dict(r) for r in await db.list_mand()]
        if contest["channel_username"] is None:
            own = await db.pool.fetchrow(
                "SELECT invite_link FROM user_channels WHERE chat_id=$1 AND invite_link IS NOT NULL LIMIT 1",
                contest["channel_chat_id"])
            required[0]["invite_link"] = own["invite_link"] if own else None

        seen, missing = set(), []
        for ch in required:
            if ch["chat_id"] in seen:
                continue
            seen.add(ch["chat_id"])
            if not await is_member(bot, ch["chat_id"], user.id, cache=False):
                missing.append({"title": ch["title"], "url": ch_url(ch)})
        if missing:
            return json_resp({"status": "not_subscribed", "channels": missing, **info})

        status, seq, total = await db.join_contest(cid, user.id, user.first_name, user.username)
        if status == "joined":
            if contest["mode"] == "points":
                t = asyncio.create_task(post_participant(bot, contest, seq, user.id, user.first_name, user.username))
                BG_TASKS.add(t)
                t.add_done_callback(BG_TASKS.discard)
            return json_resp({"status": "joined", "seq": seq, "count": total, "channel": contest["channel_title"]})
        return json_resp({"status": status, "seq": seq, **info})
    except Exception:
        log.exception("api_join xatosi")
        return json_resp({"status": "error"}, 500)


async def post_participant(bot: Bot, contest, seq: int, uid: int, name: str, username: str | None) -> None:
    """Ballar tizimi: har bir ishtirokchi uchun kanalga alohida post."""
    text = (
        f"<blockquote>💎 {seq} - RAQAMLI ISHTIROKCHI 💎</blockquote>\n"
        f"<b>👤 Ishtirokchi: {mention(uid, name, username)}</b>\n\n"
        f"{PARTICIPANT_RULES}\n\n<b><i>🍀 Hammaga omad yor bo‘lsin!</i></b>"
    )
    try:
        await bot.send_message(
            contest["channel_chat_id"], text, reply_markup=join_markup(contest["id"]),
            reply_parameters=ReplyParameters(message_id=contest["post_message_id"], allow_sending_without_reply=True)
            if contest["post_message_id"] else None)
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        log.warning("Ishtirokchi postini yuborib bo'lmadi: %s", e)


# ================================================================= ISHGA TUSHIRISH
async def connect_db_with_retry(tries: int = 12) -> None:
    """Baza hali ishga tushayotgan bo'lsa ham deploy yiqilmasin: qayta urinadi."""
    delay = 2
    for i in range(1, tries + 1):
        try:
            await db.connect()
            await db.init()
            log.info("Baza ulandi")
            return
        except Exception as e:  # noqa: BLE001
            log.warning("Bazaga ulanib bo'lmadi (%s/%s): %s", i, tries, e)
            if i == tries:
                raise
            await asyncio.sleep(delay)
            delay = min(delay * 1.6, 15)


async def keep_alive() -> None:
    """Render bepul tarifida servis uxlab qolmasligi uchun (konkurslar vaqtida tugashi uchun)."""
    if not PUBLIC_URL:
        return
    import aiohttp
    await asyncio.sleep(60)
    while True:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as ses:
                await ses.get(PUBLIC_URL + "/")
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(600)


async def init_with_retry(bot: Bot, dp: Dispatcher) -> None:
    """Baza, getMe va webhook — xato bo'lsa jarayon o'chmaydi, qayta urinadi (restart tsiklisiz)."""
    global BOT_USERNAME, BOT_HAS_MAIN_APP
    delay = 5
    while True:
        try:
            if db.pool is None:
                await connect_db_with_retry()
                await load_admin_extras()
            me = await bot.get_me()
            BOT_USERNAME = me.username
            BOT_HAS_MAIN_APP = bool(getattr(me, "has_main_web_app", False))
            log.info("Bot: @%s | asosiy Mini App: %s | short: %s", BOT_USERNAME, BOT_HAS_MAIN_APP, MINIAPP_SHORT or "-")
            if PUBLIC_URL:
                await bot.set_webhook(PUBLIC_URL + WEBHOOK_PATH, secret_token=WEBHOOK_SECRET,
                                      allowed_updates=dp.resolve_used_update_types())
                log.info("Webhook: %s | Mini App: %s", PUBLIC_URL + WEBHOOK_PATH, WEBAPP_URL)
            return
        except Exception:  # noqa: BLE001
            log.exception("Ishga tushirishda xato — %s soniyadan keyin qayta uriniladi", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)


async def main() -> None:
    config_ok = bool(BOT_TOKEN and DATABASE_URL)
    if not config_ok:
        log.error("BOT_TOKEN va DATABASE_URL o'zgaruvchilari kerak! Render → Environment bo'limida kiriting.")
    if not ADMIN_IDS:
        log.warning("ADMIN_IDS bo'sh — admin panelga hech kim kira olmaydi!")
    if not MINIAPP_SHORT:
        log.warning("MINIAPP_SHORT_NAME yo'q — «Qatnashish» tugmasi asosiy Mini App yoki bot orqali ochiladi.")
    if not PUBLIC_URL:
        log.warning("WEBHOOK_URL/RENDER_EXTERNAL_URL yo'q — Mini App ochilishi uchun ochiq HTTPS manzil kerak.")

    app = web.Application()
    app.router.add_get("/", page_health)
    app.router.add_get("/health", page_health)
    app.router.add_get("/app", page_app)
    app.router.add_post("/api/join", api_join)

    bot = dp = None
    if config_ok:
        bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        dp = Dispatcher()
        dp.message.outer_middleware(AccessMiddleware())
        dp.callback_query.outer_middleware(AccessMiddleware())
        dp.include_router(admin_router)  # yangi admin bo'limlari birinchi
        dp.include_router(router)
        app["bot"] = bot
        if PUBLIC_URL:
            SimpleRequestHandler(dp, bot, secret_token=WEBHOOK_SECRET).register(app, path=WEBHOOK_PATH)
            setup_application(app, dp, bot=bot)

    # AVVAL portni ochamiz — Render "port topilmadi" deb deployni yiqitmasin
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("Server %s portda ishga tushdi", PORT)

    tasks = []
    try:
        if not config_ok:
            await asyncio.Event().wait()  # sozlama xatosi: log'da ko'rinadi, restart tsikli bo'lmaydi
        await init_with_retry(bot, dp)
        tasks = [asyncio.create_task(scheduler(bot)), asyncio.create_task(keep_alive())]
        if PUBLIC_URL:
            await asyncio.Event().wait()
        else:
            log.info("Polling rejimi")
            await bot.delete_webhook()
            await dp.start_polling(bot)
    finally:
        for t in tasks:
            t.cancel()
        await runner.cleanup()
        await db.close()
        if bot:
            await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
