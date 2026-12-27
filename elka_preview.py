"""Private, owner-only preview. Each preview ballot has one permanent choice."""
import asyncio
import logging
from pathlib import Path

from aiogram import F, types as t
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject

ASSETS = Path(__file__).with_name("elka_demo")
PREFIX = "elkatest:"


SCHEMA = """
CREATE TABLE IF NOT EXISTS elka_preview_choices (
    owner_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    choice INTEGER NOT NULL CHECK(choice BETWEEN 1 AND 20),
    PRIMARY KEY(owner_id, message_id)
);
"""


def keyboard(choice=0):
    buttons = [
        t.InlineKeyboardButton(
            text=f"{'✅' if i == choice else '❤️'} {i:02}",
            callback_data=f"{PREFIX}{i}",
        )
        for i in range(1, 21)
    ]
    rows = [buttons[i:i+5] for i in range(0, 20, 5)]
    return t.InlineKeyboardMarkup(inline_keyboard=rows)


def banner(name):
    media = t.InputMediaAnimation(media=t.FSInputFile(ASSETS / (name+".mp4")))
    return t.InputRichBlockAnimation(animation=media)


def article(first=1, last=20, *, layout="elkatest"):
    photos = [t.InputRichBlockPhoto(photo=t.InputMediaPhoto(
        media=t.FSInputFile(ASSETS / f"{n:02}.jpg"))) for n in range(first, last+1)]
    if layout in ("elkatest2", "elkatest5"):
        caption = None if layout == "elkatest5" else t.RichBlockCaption(
            text=t.RichTextBold(text="Нажми ❤️ с номером понравившейся ёлки!")
        )
        gallery = t.InputRichBlockSlideshow(blocks=photos, caption=caption)
        title = t.InputRichBlockSectionHeading(text="Лучшая ёлка 2026", size=1)
        return t.InputRichMessage(blocks=[title, gallery])
    gallery = t.InputRichBlockSlideshow(blocks=photos)
    if layout == "elkatest3":
        return t.InputRichMessage(blocks=[gallery])
    blocks = []
    if first == 1:
        blocks.append(banner("Top"))
    blocks.extend([
        t.InputRichBlockParagraph(text=f"🎄 Тест • Ёлки № {first:02}–{last:02}"),
        gallery,
    ])
    if last == 20:
        blocks.extend([
            t.InputRichBlockParagraph(text="🎁 Подарок от Альбины, Telegram Premium и звание «Ёлка года — 2026»."),
            banner("Bottom"),
            t.InputRichBlockParagraph(text="Нажмите ❤️ с номером ёлки. Голос нельзя изменить. Это тест, голоса не учитываются."),
        ])
    if layout == "elkatest4":
        blocks.remove(gallery)
        blocks.insert(0, gallery)
    return t.InputRichMessage(blocks=blocks)


def register(dp, owner_id, execute, fetchone):
    lock = asyncio.Lock()

    @dp.message(Command("elkatest", "elkatest2", "elkatest3", "elkatest4", "elkatest5"),
                F.chat.type == "private")
    async def preview(message: t.Message, command: CommandObject):
        if not owner_id or message.chat.id != owner_id or message.from_user.id != owner_id:
            return
        if lock.locked():
            await message.answer("Галерея уже загружается.")
            return

        layout = command.command
        options = dict(chat_id=owner_id, protect_content=True,
                       disable_notification=True, request_timeout=90)

        async def separate_banner(name):
            await message.bot.send_animation(
                animation=t.FSInputFile(ASSETS / (name + ".mp4")), **options)

        async def send(first, last):
            await message.bot.send_rich_message(
                rich_message=article(first, last, layout=layout),
                reply_markup=keyboard() if last == 20 and layout != "elkatest5" else None,
                **options,
            )

        async with lock:
            try:
                # Keep the new layouts exact so a split cannot skew the comparison.
                if layout != "elkatest":
                    if layout == "elkatest3":
                        await separate_banner("Top")
                    await send(1, 20)
                    if layout == "elkatest5":
                        await message.bot.send_message(
                            text="<b>🎄 Какая ёлка тебе понравилась больше всего?</b>\n"
                                 "Нажми ❤️ с её номером. Голос можно отдать только один раз.",
                            parse_mode="HTML", reply_markup=keyboard(), **options)
                    if layout == "elkatest3":
                        await separate_banner("Bottom")
                    return
                try:
                    await send(1, 20)
                except TelegramBadRequest as exc:
                    logging.warning("Full elka preview rejected: %s", exc.message)
                    await send(1, 10)
                    await send(11, 20)
            except TelegramAPIError as exc:
                logging.warning("Elka preview failed: %s", exc.message)
                await message.answer("Не удалось загрузить статью целиком. Подробности в журнале бота.")

    @dp.callback_query(F.data.startswith(PREFIX))
    async def vote(query: t.CallbackQuery):
        msg = query.message
        if (not owner_id or query.from_user.id != owner_id or not isinstance(msg, t.Message)
                or msg.chat.type != "private" or msg.chat.id != owner_id):
            await query.answer("Доступно только владельцу в личке.")
            return
        raw = query.data[len(PREFIX):]
        if raw not in {str(n) for n in range(1, 21)}:
            await query.answer("Нет такого номера.")
            return
        key = (owner_id, msg.message_id)
        # A unique row handles concurrent taps and survives restarts.
        inserted = await execute(
            "INSERT INTO elka_preview_choices(owner_id,message_id,choice) VALUES(?,?,?) "
            "ON CONFLICT(owner_id,message_id) DO NOTHING", (*key, int(raw)))
        if not inserted:
            row = await fetchone(
                "SELECT choice FROM elka_preview_choices WHERE owner_id=? AND message_id=?", key)
            await query.answer(f"Ты уже выбрал ёлку № {row[0]:02}. Изменить голос нельзя.")
            return
        number = int(raw)
        try:
            await msg.edit_reply_markup(reply_markup=keyboard(number))
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message.lower():
                await query.answer("Голос принят, но отметку обновить не удалось.", show_alert=True)
                return
        await query.answer(f"Голос принят за ёлку № {number:02}")
