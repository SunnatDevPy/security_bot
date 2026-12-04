import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllChatAdministrators,
    BotCommandScopeAllPrivateChats,
    ErrorEvent,
)

from bot.handlers import setup_routers
from bot.utils import owner_log
from config import conf
from db import database

logger = logging.getLogger("bot")


async def on_startup(bot: Bot) -> None:
    await database.create_all()
    await owner_log.load_settings()

    private_commands = [
        BotCommand(command="start", description="🏠 Asosiy boshqaruv paneli"),
    ]
    group_admin_commands = [
        BotCommand(command="settings", description="⚙️ Guruh sozlamalari va statistika"),
        BotCommand(command="mute", description="🔇 Yozishdan cheklash (Reply)"),
        BotCommand(command="unmute", description="🔊 Cheklovni olish (Reply)"),
        BotCommand(command="ban", description="🚫 Guruhdan bloklash (Reply)"),
        BotCommand(command="unban", description="✅ Blokdan chiqarish"),
        BotCommand(command="warn", description="⚠️ Ogohlantirish berish (Reply)"),
        BotCommand(command="unwarn", description="🧹 Ogohlantirishlarni tozalash (Reply)"),
    ]
    await bot.set_my_commands(
        commands=private_commands, scope=BotCommandScopeAllPrivateChats()
    )
    await bot.set_my_commands(
        commands=group_admin_commands, scope=BotCommandScopeAllChatAdministrators()
    )


async def on_error(event: ErrorEvent) -> bool:
    """Logs any unhandled handler exception with the update id instead of losing it."""
    logger.exception(
        "Unhandled error in update %s: %s",
        getattr(event.update, "update_id", "?"),
        event.exception,
        exc_info=event.exception,
    )
    return True


async def on_shutdown(bot: Bot) -> None:
    await owner_log.flush_deletions()
    await database.close()


async def main() -> None:
    if not conf.bot.BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN topilmadi! .env faylini yarating va BOT_TOKEN qiymatini kiriting."
        )
    if not conf.bot.OWNER_ID:
        logger.warning("OWNER_ID .env da berilmagan — Asosiy Super-Admin funksiyalari o'chiq.")

    dp = Dispatcher()
    dp.errors.register(on_error)
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    dp.include_router(setup_routers())

    session = AiohttpSession(timeout=20)
    bot = Bot(token=conf.bot.BOT_TOKEN, session=session)
    owner_log.setup(bot)  # deletion log + error alerts to the Owner's DM
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(
        bot,
        polling_timeout=10,
        allowed_updates=[
            "message",
            "edited_message",
            "channel_post",
            "edited_channel_post",
            "callback_query",
            "my_chat_member",
            "chat_member",
        ],
    )


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        stream=sys.stdout,
    )
    asyncio.run(main())
