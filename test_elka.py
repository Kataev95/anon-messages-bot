import asyncio
import json
import sqlite3
from unittest.mock import AsyncMock

from aiogram import Bot, Dispatcher, types as t
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendRichMessage
import elka_preview as demo


async def run():
    bot = Bot("123456:TEST")
    dp = Dispatcher()
    db = sqlite3.connect(":memory:")
    db.executescript(demo.SCHEMA)

    async def execute(sql, args):
        with db:
            return db.execute(sql, args).rowcount

    async def fetchone(sql, args):
        return db.execute(sql, args).fetchone()

    demo.register(dp, 42, execute, fetchone)
    bot.send_rich_message = AsyncMock()
    msg = dict(message_id=7, date=1, text="/elkatest", chat=dict(id=42, type="private"),
               **{"from":dict(id=42, is_bot=False, first_name="Test")})
    for uid in [43, 42]:
        await dp.feed_update(bot, t.Update(update_id=uid, message={**msg,"from":{**msg["from"],"id":uid}}))
    bot.send_rich_message.assert_awaited_once()
    params = bot.send_rich_message.await_args.kwargs
    params.pop("request_timeout")
    form = bot.session.build_form_data(bot, SendRichMessage(**params))
    fields = {a["name"]:v for a,b,v in form._fields}
    blocks = json.loads(fields["rich_message"])["blocks"]
    assert len(blocks[2]["blocks"]) == 20
    assert len([k for k in fields if hasattr(fields[k],"__aiter__")]) == 22
    assert len(json.loads(fields["reply_markup"])["inline_keyboard"]) == 4
    bot.send_rich_message.side_effect = [TelegramBadRequest(method=SendRichMessage(**params),message="bad"),None,None]
    await dp.feed_update(bot, t.Update(update_id=50, message=msg))
    assert bot.send_rich_message.await_count == 4
    del bot.send_rich_message
    bot.session.make_request = AsyncMock(return_value=True)
    for variant in (2, 3, 4):
        bot.session.make_request.reset_mock()
        request = dict(msg, text=f"/elkatest{variant}")
        stranger = dict(request, chat=dict(id=43, type="private"),
                        **{"from": dict(msg["from"], id=43)})
        await dp.feed_update(bot, t.Update(update_id=60+variant, message=stranger))
        bot.session.make_request.assert_not_awaited()
        await dp.feed_update(bot, t.Update(update_id=70+variant, message=request))
        methods = [call.args[1] for call in bot.session.make_request.await_args_list]
        assert all(m.chat_id == 42 and m.protect_content for m in methods)
        if variant == 3:
            assert len(methods) == 3
            assert methods[0].animation.filename == "Top.mp4"
            assert methods[2].animation.filename == "Bottom.mp4"
        else:
            assert len(methods) == 1
        method = methods[len(methods)//2]
        assert isinstance(method, SendRichMessage)
        form = bot.session.build_form_data(bot, method)
        fields = {a["name"]: v for a, b, v in form._fields}
        blocks = json.loads(fields["rich_message"])["blocks"]
        if variant == 2:
            assert blocks[0] == {"type": "heading", "text": "Лучшая ёлка 2026", "size": 1}
            assert all(item["type"] == "photo" for item in blocks[1]["blocks"])
            blocks = blocks[1:]
        assert blocks[0]["type"] == "slideshow"
        assert len(blocks[0]["blocks"]) == 20
        if variant == 2:
            assert blocks[0]["caption"]["text"] == {
                "type": "bold", "text": "Нажми ❤️ с номером понравившейся ёлки!"
            }
        else:
            assert "caption" not in blocks[0]
        assert len(blocks) == (6 if variant == 4 else 1)
        assert sum(b["type"] == "animation" for b in blocks) == (2 if variant == 4 else 0)
        rows = json.loads(fields["reply_markup"])["inline_keyboard"]
        assert [b["callback_data"] for row in rows for b in row] == [
            f"elkatest:{n}" for n in range(1, 21)]
    bot.session.make_request.reset_mock()
    await dp.feed_update(bot, t.Update(update_id=80, message=dict(msg, text="/elkatest5")))
    article, ballot = [call.args[1] for call in bot.session.make_request.await_args_list]
    assert article.reply_markup is None and article.rich_message.blocks[1].caption is None
    assert len(article.rich_message.blocks[1].blocks) == 20
    assert sum(map(len, ballot.reply_markup.inline_keyboard)) == 20
    assert article.chat_id == ballot.chat_id == 42
    for mid, i, accepted in [(7,1,True),(7,20,False),(7,1,False),(7,0,False),
                             (7,21,False),(8,20,True)]:
        bot.session.make_request.reset_mock()
        cb = {"id":"test","chat_instance":"a","from":msg["from"],
              "message":dict(msg, message_id=mid),"data":f"elkatest:{i}"}
        await dp.feed_update(bot,t.Update(update_id=81,callback_query=cb))
        calls = bot.session.make_request.await_args_list
        assert len(calls) == (2 if accepted else 1)
        if accepted:
            rows = calls[0].args[1].reply_markup.inline_keyboard
            assert len(rows) == 4
            assert [b.callback_data for row in rows for b in row if b.text.startswith("✅")] == [f"elkatest:{i}"]
    assert db.execute("SELECT message_id,choice FROM elka_preview_choices ORDER BY message_id").fetchall() == [(7,1),(8,20)]
    db.close()
    await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run())
