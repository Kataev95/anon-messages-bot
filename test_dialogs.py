"""Offline aiogram routing test with an in-memory SQLite database."""

import os
import unittest
from unittest.mock import AsyncMock, patch

from aiogram.types import Message, Update
from aiogram.methods import SendMessage, GetChatMember, AnswerCallbackQuery
from aiogram.types import ChatMemberMember

with patch.dict(os.environ, BOT_TOKEN="123456:test", OWNER_ID="99", DB_FILE=":memory:"):
    import main as m


def user(uid):
    return dict(id=uid, first_name="Test", is_bot=uid == 123456)


def msg(mid, uid, text, sender=123456):
    return dict(
        message_id=mid,
        date=1700000000,
        chat=dict(id=uid, type="private" if uid > 0 else "supergroup"),
        text=text,
        **{"from": user(sender)},
    )


class TestDialogs(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sent = []
        self.members = {1, 2, 3}
        self.counter = 100
        self.patch = patch.object(m.bot, "session", AsyncMock(side_effect=self.api))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        m.DB_FILE = ":memory:"
        m.BOT_USERNAME = "TestBot"
        m.last_message_time.clear()
        m.member_cache.clear()
        await m.db_start()
        self.addAsyncCleanup(m.db.close)
        await m.execute("INSERT INTO chats(chat_id,title) VALUES(-5,'Group')")
        for uid in self.members:
            await m.execute(
                "INSERT INTO users(user_id,nickname,current_chat_id) VALUES(?,?,-5)",
                (uid, f"Nick{uid}"),
            )

    async def api(self, bot, method, **kwargs):
        if isinstance(method, GetChatMember):
            if method.user_id not in self.members:
                from aiogram.types import ChatMemberLeft

                return ChatMemberLeft(status="left", user=user(method.user_id))
            return ChatMemberMember(status="member", user=user(method.user_id))
        if isinstance(method, AnswerCallbackQuery):
            return True
        self.assertIsInstance(method, SendMessage)
        self.counter += 1
        self.sent.append(method)
        return Message.model_validate(msg(self.counter, method.chat_id, method.text))

    async def feed(self, uid, text, reply=None, callback=False):
        self.counter += 1
        data = msg(self.counter, uid, text, uid)
        if reply:
            data["reply_to_message"] = msg(reply, uid, "previous")
        payload = {"message": data}
        if callback:
            payload = {
                "callback_query": {
                    "id": "123",
                    "from": user(uid),
                    "chat_instance": "123",
                    "data": text,
                    "message": msg(self.counter, uid, "button"),
                }
            }
        await m.dp.feed_update(
            m.bot, Update.model_validate(dict(update_id=self.counter, **payload))
        )

    async def begin(self):
        await self.feed(1, "post")
        self.assertEqual(self.sent[0].chat_id, -5)
        url = self.sent[0].reply_markup.inline_keyboard[0][0].url
        self.start = "/start " + url.split("?start=")[1]
        await self.feed(2, self.start)
        self.prompt = self.counter
        self.assertIn("Nick1", self.sent[-1].text)
        self.sent.clear()

    async def test_delivery(self):
        await self.begin()
        await self.feed(2, "secret <x>", self.prompt)
        self.assertEqual([s.chat_id for s in self.sent], [1, 2])
        self.assertIn("secret &lt;x&gt;", self.sent[0].text)
        await self.feed(1, "plain")
        self.assertEqual(self.sent[-1].chat_id, 1)
        await self.feed(1, "/dialogs")
        self.assertIn("🔵 1", self.sent[-1].reply_markup.inline_keyboard[0][0].text)
        await self.feed(1, "dm:1:open", callback=True)
        await self.feed(1, "hello", self.counter)
        self.assertEqual(self.sent[-2].chat_id, 2)
        await self.feed(1, "dm:1:block", callback=True)
        await self.feed(2, "blocked", self.prompt)
        self.assertIn("недоступен", self.sent[-1].text)
        self.assertTrue(all(s.chat_id > 0 for s in self.sent))

    async def test_reveal(self):
        await self.begin()
        await self.feed(2, "secret", self.prompt)
        await m.dm.action(2, 1, "ask")
        await m.dm.action(2, 1, "offer")
        token = (await m.fetchone("SELECT invite FROM dm_threads"))[0]
        await m.dm.action(2, 1, "yes" + token)
        await m.dm.action(3, 1, "yes" + token)
        await m.dm.action(1, 1, "yesbad")
        self.assertFalse(any("tg://user" in s.text for s in self.sent))
        await m.dm.action(1, 1, "yes" + token)
        self.assertIn("tg://user?id=2", self.sent[-2].text)
        self.assertIn("tg://user?id=1", self.sent[-1].text)

    async def test_revocation_and_report(self):
        await self.begin()
        await self.feed(2, "secret", self.prompt)
        await m.dm.action(2, 1, "offer")
        token = (await m.fetchone("SELECT invite FROM dm_threads"))[0]
        await m.dm.action(2, 1, "no" + token)
        await m.dm.action(1, 1, "yes" + token)
        self.assertFalse(any("tg://user" in s.text for s in self.sent))
        await m.dm.action(1, 1, "confirm")
        self.assertEqual(self.sent[-2].chat_id, 99)
        self.assertNotIn("secret", self.sent[-2].text)

    async def test_closed_routes(self):
        await self.begin()
        await self.feed(1, self.start)
        self.assertIn("недоступен", self.sent[-1].text)
        self.members.remove(1)
        await self.feed(2, "secret", self.prompt)
        self.assertIn("недоступен", self.sent[-1].text)
        await self.feed(3, "unknown", 1234)
        self.assertTrue(all(s.chat_id > 0 for s in self.sent))
        await m.dm.action(2, 1, "delete")
        self.assertFalse(await m.fetchone("SELECT 1 FROM dm_inbox WHERE uid=2"))
        await m.dm.cleanup()

    async def test_multiple_threads(self):
        await self.begin()
        await self.feed(3, "post3")
        url = self.sent[-2].reply_markup.inline_keyboard[0][0].url
        await self.feed(2, "/start " + url.split("?start=")[1])
        other = self.counter
        await m.db.executescript(m.SCHEMA + m.dialogs.SCHEMA)
        await self.feed(2, "first", self.prompt)
        self.assertEqual(self.sent[-2].chat_id, 1)
        await self.feed(2, "second", other)
        self.assertIn("3 секунды", self.sent[-1].text)
        await m.execute("DELETE FROM dm_limits")
        await self.feed(2, "second", other)
        self.assertEqual(self.sent[-2].chat_id, 3)
        await m.execute("UPDATE users SET global_ban=1 WHERE user_id=3")
        await self.feed(2, "blocked", other)
        self.assertIn("недоступен", self.sent[-1].text)

    async def test_first_start_without_account(self):
        await m.execute("DELETE FROM users WHERE user_id=2")
        await self.begin()
        nick = (await m.get_user(2))[0]
        self.assertTrue(nick)
        await self.feed(2, "Привет", self.prompt)
        self.assertEqual(self.sent[0].chat_id, 1)
        self.assertIn(nick, self.sent[0].text)
        await self.feed(2, "/nick МойНик")
        await self.feed(2, self.start)
        self.assertEqual((await m.get_user(2))[0], "МойНик")

    async def test_existing_dialog_without_nick(self):
        await self.begin()
        await m.execute("UPDATE users SET nickname=NULL WHERE user_id=2")
        await self.feed(2, "dm:1:open", callback=True)
        self.assertTrue((await m.get_user(2))[0])
        self.assertIn("Nick1", self.sent[-1].text)
        await self.feed(2, "Привет", self.counter)
        self.assertEqual(self.sent[-2].chat_id, 1)

    async def test_group_start_without_nick(self):
        await m.execute("UPDATE users SET nickname=NULL WHERE user_id=2")
        await self.feed(2, "/start c-5")
        nick = (await m.get_user(2))[0]
        self.assertIn(nick, self.sent[-1].text)
        await self.feed(2, "Привет")
        self.assertEqual(self.sent[-2].chat_id, -5)

    async def test_keyboard_after_personal_reply(self):
        await self.begin()
        await self.feed(2, "личное", self.prompt)
        kb = self.sent[-1].reply_markup
        self.assertTrue(kb.is_persistent)
        self.assertFalse((await m.get_user(2))[1])
        await self.feed(2, kb.keyboard[0][0].text)
        self.assertEqual((await m.get_user(2))[1], -5)
        self.assertIn("Group", self.sent[-1].text)
        self.assertTrue(all(s.chat_id > 0 for s in self.sent))
        await self.feed(2, "публичное")
        self.assertEqual(self.sent[-2].chat_id, -5)
        await self.feed(2, kb.keyboard[1][0].text)
        self.assertIsNone((await m.get_user(2))[1])
        self.assertIn("Nick1", self.sent[-1].text)

    async def test_inline_group_return(self):
        await self.begin()
        await self.feed(2, "личное", self.prompt)
        button = self.sent[0].reply_markup.inline_keyboard[-1][0]
        await self.feed(1, button.callback_data, callback=True)
        self.assertEqual((await m.get_user(1))[1], -5)
        self.members.remove(2)
        await self.feed(2, button.callback_data, callback=True)
        self.assertIsNone((await m.get_user(2))[1])
        self.assertIn("нельзя", self.sent[-1].text)
        await self.feed(3, button.callback_data, callback=True)
        self.assertIn("недоступен", self.sent[-1].text)
