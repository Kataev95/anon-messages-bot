"""Private text conversations. No message bodies are saved in SQLite."""

import asyncio
import html
import random
import secrets
import time

from aiogram import F
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup

MENU = "💌 Мои диалоги"
SCHEMA = """
CREATE TABLE IF NOT EXISTS dm_links(
 token TEXT PRIMARY KEY, chat INTEGER, post INTEGER);
CREATE TABLE IF NOT EXISTS dm_threads(
 id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER, a INTEGER, b INTEGER,
 invite TEXT, proposer INTEGER, revealed INTEGER DEFAULT 0,
 UNIQUE(chat,a,b));
CREATE TABLE IF NOT EXISTS dm_inbox(
 uid INTEGER, tid INTEGER, unread INTEGER DEFAULT 0, updated INTEGER,
 PRIMARY KEY(uid,tid));
CREATE TABLE IF NOT EXISTS dm_refs(
 uid INTEGER, mid INTEGER, tid INTEGER, created INTEGER,
 PRIMARY KEY(uid,mid));
CREATE TABLE IF NOT EXISTS dm_blocks(
 uid INTEGER, peer INTEGER, PRIMARY KEY(uid,peer));
CREATE TABLE IF NOT EXISTS dm_reports(
 uid INTEGER, tid INTEGER, PRIMARY KEY(uid,tid));
CREATE TABLE IF NOT EXISTS dm_offers(uid INTEGER PRIMARY KEY, last INTEGER);
CREATE TABLE IF NOT EXISTS dm_limits(uid INTEGER PRIMARY KEY, last INTEGER);
"""
UNAVAILABLE = "Диалог недоступен. Проверь участие в группе или открой свежую анонимку."
WARNING = (
    "При согласии вы оба получите ссылки на профили Telegram друг друга. "
    "Отменить раскрытие нельзя."
)


def keyboard(tid, *rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=label, callback_data=f"dm:{tid}:{action}")
                for label, action in row
            ]
            for row in rows
        ]
    )


ADJECTIVES = ["Дикий", "Грустный", "Веселый", "Хитрый", "Мощный", "Сонный", "Быстрый",
              "Ленивый", "Безумный", "Четкий", "Скрытный", "Лютый", "Нежный", "Злой",
              "Добрый", "Сильный", "Умный", "Смешной"]
NOUNS = ["Енот", "Пингвин", "Тапок", "Хомяк", "Пельмень", "Маг", "Ниндзя", "Кактус", "Бобр",
         "Слон", "Призрак", "Батон", "Рыцарь", "Кот", "Пес", "Волк", "Тигр", "Лев"]

def random_nick():
    return random.choice(ADJECTIVES) + random.choice(NOUNS)


class Dialogs:
    def __init__(self, dp, bot, owner, one, many, run, member, menu):
        self.bot, self.owner = bot, owner
        self.one, self.many, self.run = one, many, run
        self.member, self.menu = member, menu
        self.locks = [asyncio.Lock() for _ in range(64)]
        private = F.chat.type == ChatType.PRIVATE
        dp.message.register(self.list_command, Command("dialogs"), private)
        dp.message.register(self.list_command, F.text == MENU, private)
        dp.callback_query.register(
            self.callback,
            F.data.startswith("dm:"),
            F.message.chat.type == ChatType.PRIVATE,
        )

    async def ensure_nick(self, uid):
        """Keep a saved nickname even when two starts arrive together."""
        await self.run(
            "UPDATE users SET nickname=? WHERE user_id=? AND (nickname IS NULL OR trim(nickname)='')",
            (random_nick(), uid),
        )
        nick, = await self.one("SELECT nickname FROM users WHERE user_id=?", (uid,))
        return nick

    async def cleanup(self):
        await self.run("""DELETE FROM dm_links WHERE NOT EXISTS
            (SELECT 1 FROM message_logs WHERE chat_id=dm_links.chat
             AND group_message_id=dm_links.post)""")
        await self.run(
            "DELETE FROM dm_refs WHERE created<?", (int(time.time()) - 2592000,)
        )

    async def leave_group_mode(self, uid):
        await self.run("UPDATE users SET current_chat_id=NULL WHERE user_id=?", (uid,))

    async def list_command(self, message):
        await self.show_list(message.from_user.id)

    async def show_list(self, uid, page=0):
        await self.leave_group_mode(uid)
        rows = await self.many(
            """SELECT t.id,u.nickname,c.title,i.unread
            FROM dm_inbox i JOIN dm_threads t ON t.id=i.tid
            JOIN users u ON u.user_id=CASE WHEN t.a=i.uid THEN t.b ELSE t.a END
            JOIN chats c ON c.chat_id=t.chat WHERE i.uid=?
            ORDER BY i.updated DESC,t.id DESC LIMIT 9 OFFSET ?""",
            (uid, page * 8),
        )
        if not rows and page:
            return await self.show_list(uid)
        if not rows:
            return await self.bot.send_message(
                uid,
                "Диалогов пока нет. Нажми «💌 Написать лично» под анонимкой в группе.",
                reply_markup=self.menu(),
            )
        buttons = [
            [
                InlineKeyboardButton(
                    text=f"{'🔵 '+str(n)+' · ' if n else ''}{nick} · {(title or 'Чат')[:24]} · №{tid}",
                    callback_data=f"dm:{tid}:open",
                )
            ]
            for tid, nick, title, n in rows[:8]
        ]
        nav = []
        if page:
            nav.append(
                InlineKeyboardButton(text="⬅️", callback_data=f"dm:{page-1}:list")
            )
        if len(rows) > 8:
            nav.append(
                InlineKeyboardButton(text="➡️", callback_data=f"dm:{page+1}:list")
            )
        if nav:
            buttons.append(nav)
        await self.bot.send_message(
            uid,
            "💌 <b>Мои диалоги</b> · 🔵 новые сообщения\nДля возврата в группу выбери /chats.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )

    async def allowed(self, chat, uid, peer):
        row = await self.one(
            """SELECT 1 FROM chats WHERE chat_id=? AND is_active AND is_enabled
            AND (SELECT COUNT(*) FROM users WHERE user_id IN (?,?) AND NOT global_ban)=2
            AND NOT EXISTS(SELECT 1 FROM bans WHERE chat_id=? AND user_id IN (?,?))
            AND NOT EXISTS(SELECT 1 FROM dm_blocks WHERE (uid=? AND peer=?) OR (uid=? AND peer=?))""",
            (chat, uid, peer, chat, uid, peer, uid, peer, peer, uid),
        )
        return bool(
            row and await self.member(chat, uid) and await self.member(chat, peer)
        )

    async def start(self, uid, token):
        await self.leave_group_mode(uid)
        row = await self.one(
            """SELECT l.chat,m.user_id FROM dm_links l JOIN message_logs m
            ON m.chat_id=l.chat AND m.group_message_id=l.post WHERE l.token=?""",
            (token,),
        )
        if not row or uid == row[1] or not await self.allowed(row[0], uid, row[1]):
            return await self.bot.send_message(uid, UNAVAILABLE)
        pair = (row[0], *sorted((uid, row[1])))
        await self.run("INSERT OR IGNORE INTO dm_threads(chat,a,b) VALUES(?,?,?)", pair)
        (tid,) = await self.one(
            "SELECT id FROM dm_threads WHERE chat=? AND a=? AND b=?", pair
        )
        await self.action(uid, tid, "open")

    async def callback(self, call):
        await call.answer()
        _, number, action = call.data.split(":", 2)
        uid = call.from_user.id
        if action == "list":
            return await self.show_list(uid, int(number))
        await self.action(uid, int(number), action)

    async def reply(self, message):
        uid = message.from_user.id
        row = await self.one(
            "SELECT tid FROM dm_refs WHERE uid=? AND mid=?",
            (uid, message.reply_to_message.message_id),
        )
        if not row:
            return False
        await self.action(uid, row[0], "send", message.text)
        return True

    async def remember(self, uid, tid, sent):
        await self.run(
            "INSERT OR REPLACE INTO dm_refs VALUES(?,?,?,?)",
            (uid, sent.message_id, tid, int(time.time())),
        )

    async def touch(self, uid, tid, incoming=False):
        await self.run(
            """INSERT INTO dm_inbox VALUES(?,?,?,?)
            ON CONFLICT(uid,tid) DO UPDATE SET updated=excluded.updated,
            unread=CASE WHEN excluded.unread THEN unread+1 ELSE 0 END""",
            (uid, tid, int(incoming), int(time.time())),
        )

    async def action(self, uid, tid, action, text=None):
        async with self.locks[tid % len(self.locks)]:
            await self.handle(uid, tid, action, text)

    async def handle(self, uid, tid, action, text):
        send = self.bot.send_message
        row = await self.one(
            """SELECT chat,a,b,invite,proposer,revealed FROM dm_threads
            WHERE id=? AND ? IN (a,b)""",
            (tid, uid),
        )
        if not row:
            return await send(uid, UNAVAILABLE)
        chat, a, b, invite, proposer, revealed = row
        peer = b if uid == a else a
        if action == "list0":
            return await self.show_list(uid)
        if action == "delete":
            await self.run("DELETE FROM dm_inbox WHERE uid=? AND tid=?", (uid, tid))
            await self.run("DELETE FROM dm_refs WHERE uid=? AND tid=?", (uid, tid))
            await self.run(
                "UPDATE dm_threads SET invite=NULL,proposer=NULL WHERE id=?", (tid,)
            )
            return await send(
                uid,
                "Диалог убран из списка. Новое сообщение вернёт его. История в Telegram сохранится.",
            )
        if action == "block":
            await self.run("INSERT OR IGNORE INTO dm_blocks VALUES(?,?)", (uid, peer))
            await self.run(
                "UPDATE dm_threads SET invite=NULL,proposer=NULL WHERE a=? AND b=?",
                (a, b),
            )
            return await send(
                uid,
                "🚫 Личная переписка с этим человеком заблокирована во всех группах.",
                reply_markup=keyboard(tid, [("Разблокировать", "unblock")]),
            )
        if action == "unblock":
            await self.run("DELETE FROM dm_blocks WHERE uid=? AND peer=?", (uid, peer))
            return await send(uid, "Блокировка снята.")
        if action == "report":
            return await send(
                uid,
                "Владелец бота получит ID обоих участников и группы без текста переписки. Отправить жалобу?",
                reply_markup=keyboard(tid, [("Отправить жалобу", "confirm")]),
            )
        if action == "confirm":
            if not self.owner:
                return await send(
                    uid, "Владелец не настроен. Можно заблокировать собеседника."
                )
            if await self.one(
                "SELECT 1 FROM dm_reports WHERE uid=? AND tid=?", (uid, tid)
            ):
                return await send(uid, "Жалоба уже отправлена.")
            try:
                await send(
                    self.owner,
                    f"🚨 Жалоба по диалогу №{tid}\nГруппа {chat}\nОт {uid} на {peer}",
                )
            except TelegramAPIError:
                return await send(uid, "Не удалось доставить жалобу.")
            await self.run("INSERT OR IGNORE INTO dm_reports VALUES(?,?)", (uid, tid))
            return await send(uid, "Жалоба отправлена.")
        if not await self.allowed(chat, uid, peer):
            return await send(
                uid,
                UNAVAILABLE,
                reply_markup=keyboard(
                    tid, [("Убрать из списка", "delete"), ("Разблокировать", "unblock")]
                ),
            )
        nick, other, title = await self.one(
            """SELECT x.nickname,y.nickname,c.title FROM
            users x, users y, chats c WHERE x.user_id=? AND y.user_id=? AND c.chat_id=?""",
            (uid, peer, chat),
        )
        header = f"💌 №{tid} · {html.escape((title or 'Чат')[:80])}\n"
        other = html.escape(other or "Аноним")
        actions = keyboard(
            tid,
            [("💬 Ответить", "open"), ("🚫 Блок", "block")],
            [("🚨 Пожаловаться", "report"), ("💌 Диалоги", "list0")],
        )
        back = [InlineKeyboardButton(text="✍️ Написать в чат", callback_data=f"backgroup:{tid}")]
        actions.inline_keyboard.append(back)
        if action == "open":
            if not nick or not nick.strip():
                nick = await self.ensure_nick(uid)
            await self.leave_group_mode(uid)
            await self.touch(uid, tid)
            options = []
            if revealed:
                options.append([("👤 Профиль", "profile")])
            elif invite and proposer == uid:
                options.append([("Отозвать предложение", "no" + invite)])
            elif invite:
                options.append(
                    [("❤️ Согласиться", "yes" + invite), ("Отказать", "no" + invite)]
                )
            else:
                options.append([("🎭 Предложить раскрытие", "ask")])
            options.extend(
                [
                    [("🚫 Блок", "block"), ("🚨 Жалоба", "report")],
                    [("🗑 Убрать из списка", "delete"), ("🔙 Диалоги", "list0")],
                ]
            )
            controls = keyboard(tid, *options)
            controls.inline_keyboard.append(back)
            await send(
                uid,
                header
                + f"Собеседник — <b>{other}</b>\nТвой ник — <b>{html.escape(nick)}</b> · Сменить — /nick Имя\n"
                + (
                    WARNING
                    if invite
                    else "Только текст. Не указывай личные данные. Для группы выбери /chats."
                ),
                reply_markup=controls,
            )
            prompt = await send(
                uid,
                f"💌 Напиши лично → <b>{other}</b> · №{tid}\nОтветь на это сообщение.",
                reply_markup=ForceReply(input_field_placeholder="Личное сообщение"),
            )
            return await self.remember(uid, tid, prompt)
        if action == "send":
            if not nick or not text or len(text) > 3700 or text.startswith("/"):
                return await send(
                    uid,
                    "Нужны ник и текст до 3700 символов. Команды и медиа не пересылаются.",
                )
            now = int(time.time())
            changed = await self.run(
                """INSERT INTO dm_limits VALUES(?,?) ON CONFLICT(uid)
                DO UPDATE SET last=excluded.last WHERE last<=excluded.last-3""",
                (uid, now),
            )
            if not changed:
                return await send(uid, "Подожди 3 секунды.")
            await self.leave_group_mode(uid)
            await self.leave_group_mode(peer)
            try:
                sent = await send(
                    peer,
                    header
                    + f"<b>{html.escape(nick)}</b>\n{html.escape(text)}\n\n<i>Лично — кнопка «Ответить». В группу — /chats.</i>",
                    reply_markup=actions,
                    protect_content=True,
                    disable_web_page_preview=True,
                )
            except TelegramAPIError:
                return await send(uid, "Сообщение не доставлено.")
            await self.remember(peer, tid, sent)
            await self.touch(peer, tid, True)
            await self.touch(uid, tid)
            receipt = await send(
                uid,
                f"✅ Лично → {other} · №{tid}\n"
                f"✍️ Написать в чат → {html.escape((title or 'Чат')[:80])}",
                reply_markup=self.menu(tid),
            )
            return await self.remember(uid, tid, receipt)
        if action == "profile" and revealed:
            return await send(uid, profile(peer))
        if action == "ask" and not revealed and not invite:
            return await send(
                uid,
                f"Предложить раскрытие {other}? {WARNING}",
                reply_markup=keyboard(tid, [("Подтверждаю", "offer")]),
            )
        if action == "offer" and not revealed and not invite:
            if not await self.one(
                "SELECT 1 FROM dm_refs WHERE uid=? AND tid=?", (peer, tid)
            ):
                return await send(uid, "Сначала начни переписку.")
            if not await self.run(
                """INSERT INTO dm_offers VALUES(?,?) ON CONFLICT(uid)
                    DO UPDATE SET last=excluded.last WHERE last<=excluded.last-60""",
                (uid, int(time.time())),
            ):
                return await send(uid, "Предложить раскрытие можно раз в минуту.")
            token = secrets.token_hex(10)
            await self.run(
                "UPDATE dm_threads SET proposer=?,invite=? WHERE id=?",
                (uid, token, tid),
            )
            try:
                await send(
                    peer,
                    header
                    + f"{html.escape(nick or 'Аноним')} предлагает раскрыть профили. {WARNING}",
                    reply_markup=keyboard(
                        tid,
                        [("❤️ Согласиться", "yes" + token), ("Отказать", "no" + token)],
                    ),
                )
            except TelegramAPIError:
                await self.run(
                    "UPDATE dm_threads SET proposer=NULL,invite=NULL WHERE id=?", (tid,)
                )
                return await send(uid, "Предложение не доставлено.")
            return await send(
                uid,
                "Предложение отправлено.",
                reply_markup=keyboard(tid, [("Отозвать", "no" + token)]),
            )
        if invite and action == "no" + invite:
            await self.run(
                "UPDATE dm_threads SET proposer=NULL,invite=NULL WHERE id=?", (tid,)
            )
            return await send(uid, "Предложение отменено. Профили скрыты.")
        if invite and action == "yes" + invite and proposer == peer:
            await self.run(
                "UPDATE dm_threads SET revealed=1,proposer=NULL,invite=NULL WHERE id=?",
                (tid,),
            )
            for recipient, target in ((uid, peer), (peer, uid)):
                try:
                    await send(recipient, header + profile(target))
                except TelegramAPIError:
                    # Both can retrieve the link on reopening the thread.
                    continue
            return
        await send(uid, "Кнопка устарела. Открой /dialogs.")


def profile(uid):
    return f'❤️ Вы оба согласились. <a href="tg://user?id={uid}">Открыть профиль</a>'
