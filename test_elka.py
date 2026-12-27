import asyncio
import json
from unittest.mock import AsyncMock

from aiogram import Bot, Dispatcher, types as t
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendRichMessage
import elka_preview as demo


async def run():
    bot = Bot("123456:TEST")
    dp = Dispatcher()
    demo.register(dp, 42)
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
    bot.session.make_request = AsyncMock(return_value=True)
    for i in [1,20,20,0,21]:
        bot.session.make_request.reset_mock()
        cb = {"id":"test","chat_instance":"a","from":msg["from"],"message":msg,"data":f"elkatest:{i}"}
        await dp.feed_update(bot,t.Update(update_id=51,callback_query=cb))
        calls = bot.session.make_request.await_args_list
        assert len(calls) == (1 if i==21 else 2)
        if i<=20:
            rows = calls[0].args[1].reply_markup.inline_keyboard
            selected = [b.callback_data for row in rows for b in row if b.text.startswith("✅")]
            assert selected == ([f"elkatest:{i}"] if i else [])
    await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run())
