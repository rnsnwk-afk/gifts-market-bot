"""Минимальный Telegram Business-бот для отправки оффера."""
from __future__ import annotations

import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramUnauthorizedError
from dotenv import load_dotenv

# Обработчики читают настройки доступа при импорте.
if os.getenv("BOT_SKIP_DOTENV") != "1":
    load_dotenv(override=False)
BOT_PROFILE = os.getenv("BOT_PROFILE", "free").strip().lower()
if BOT_PROFILE == "paid":
    # Второй экземпляр использует отдельные данные и оплачиваемый вход.
    # Managed bots can override these defaults per tenant before importing us.
    os.environ.setdefault("BOT_TOKEN_ENV", "PAID_BOT_TOKEN")
    os.environ.setdefault("APP_DATA_DIR", "data_paid")
    os.environ.setdefault("XROCKET_ACCESS_PRICE", "1")
    os.environ.setdefault("XROCKET_ACCESS_CURRENCY", "TON")

from handlers.business import router
from handlers.business import monitor_xrocket_payments
from handlers.business import PAID_MODE


async def main() -> None:
    token_env = os.getenv("BOT_TOKEN_ENV", "BOT_TOKEN").strip()
    token = os.getenv(token_env, "").strip()
    if not token:
        raise RuntimeError(f"Не задан токен {token_env} в .env")

    logging.basicConfig(level=logging.INFO)
    bot = Bot(token=token)
    dp = Dispatcher()
    dp.include_router(router)
    payment_monitor = asyncio.create_task(monitor_xrocket_payments(bot)) if PAID_MODE else None

    try:
        # Не удаляем накопившиеся сообщения и нажатия при перезапуске.
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    except TelegramUnauthorizedError:
        logging.error("Telegram отклонил BOT_TOKEN. Проверьте .env.")
    finally:
        if payment_monitor is not None:
            payment_monitor.cancel()
            await asyncio.gather(payment_monitor, return_exceptions=True)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
