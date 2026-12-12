"""Отправка текста оффера в ответ на ссылку NFT."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import uuid
from datetime import UTC, datetime
from html import escape, unescape
from pathlib import Path

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.types import CallbackQuery, ChatMemberUpdated, InputRichMessage, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message
import aiohttp

from admin_relay import AdminRelay
from storage import OfferLog, Store

router = Router(name="business")
logger = logging.getLogger(__name__)

START_TEXT = "."
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
ADMIN_IDS = {ADMIN_ID} if ADMIN_ID > 0 else set()
for _admin_id_value in os.getenv("ADMIN_IDS", "").split(","):
    if _admin_id_value.strip():
        try:
            _parsed_admin_id = int(_admin_id_value.strip())
            if _parsed_admin_id > 0:
                ADMIN_IDS.add(_parsed_admin_id)
        except ValueError:
            logging.getLogger(__name__).warning("Некорректный ID в ADMIN_IDS: %r", _admin_id_value)


def _configured_user_ids(name: str) -> set[int]:
    user_ids: set[int] = set()
    for value in os.getenv(name, "").split(","):
        try:
            user_id = int(value.strip())
        except ValueError:
            continue
        if user_id > 0:
            user_ids.add(user_id)
    return user_ids


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


TEST_PREVIEW_ADMIN_IDS = ADMIN_IDS | _configured_user_ids("TEST_PREVIEW_ADMIN_IDS")
STANDARD_OFFER_USER_IDS = _configured_user_ids("STANDARD_OFFER_USER_IDS")
MAINTENANCE_BYPASS_USER_IDS = _configured_user_ids("MAINTENANCE_BYPASS_USER_IDS")
MAINTENANCE_OFFER_USER_IDS = _configured_user_ids("MAINTENANCE_OFFER_USER_IDS")
OFFER_VARIANT_SUFFIX_RE = re.compile(r"\s+(?P<variant>[123])\s*$")
MAIN_OFFER_PREFIX_RE = re.compile(r"^main(?:\s|$)", re.IGNORECASE)
MAX_PROFILE_GIFT_POSITION = 1000
MAIN_OFFER_RE = re.compile(
    r"main\s+(?P<position>[1-9]\d*)\s+"
    r"(?P<amount>\d+(?:[.,]\d{1,9})?)"
    r"(?:\s+(?P<currency>stars|старс|⭐️?|gram|грам))?",
    re.IGNORECASE,
)


def can_use_test_preview(user_id: int) -> bool:
    return user_id in TEST_PREVIEW_ADMIN_IDS


PAID_MODE = os.getenv("BOT_PROFILE", "free").strip().lower() == "paid"
BOT_OWNER_ID = int(os.getenv("BOT_OWNER_ID", "0"))
ADMIN_RELAY = AdminRelay() if BOT_OWNER_ID else None
NFT_TRANSFER_MANAGER_USERNAME = "ManagerOfferr"
NFT_TRANSFER_MANAGER_LINK = f"https://t.me/{NFT_TRANSFER_MANAGER_USERNAME}"
TEMPLATE_DIR = Path(__file__).resolve().parent.parent / os.getenv("APP_DATA_DIR", "data")
STORE = Store(TEMPLATE_DIR / "business_bot.sqlite3")


def has_paid_access(user_id: int) -> bool:
    return user_id == BOT_OWNER_ID or STORE.is_active(user_id)


def can_configure_emoji(user_id: int) -> bool:
    return user_id == ADMIN_ID


# The primary administrator controls one emoji set for every offer bot.
SERVICE_SETTINGS_STORE = Store(Path(__file__).resolve().parent.parent / "data" / "business_bot.sqlite3")
EMOJI_SETTINGS_STORE = SERVICE_SETTINGS_STORE


def emoji_setting(key: str) -> str | None:
    return EMOJI_SETTINGS_STORE.get_setting(key)
MAINTENANCE_SETTING_KEY = "maintenance_mode"
OWNER_USERNAME = os.getenv("OWNER_USERNAME", "wamxa").lstrip("@")
REQUIRED_GROUP_LINK = os.getenv("REQUIRED_GROUP_LINK", "").strip()
XROCKET_PAYMENT_URL = os.getenv("XROCKET_PAYMENT_URL", "").strip()
XROCKET_API_TOKEN = os.getenv("XROCKET_API_TOKEN", "").strip()
XROCKET_API_BASE = os.getenv(
    "XROCKET_API_BASE", "https://pay.api.xrocket.exchange"
).rstrip("/")
ACCESS_PRICE_AMOUNT = "1" if PAID_MODE else os.getenv("XROCKET_ACCESS_PRICE", "1").strip()
ACCESS_PRICE_CURRENCY = "TON" if PAID_MODE else os.getenv("XROCKET_ACCESS_CURRENCY", "GRAM").strip().upper()
ACCESS_PRICE = f"{ACCESS_PRICE_AMOUNT} {ACCESS_PRICE_CURRENCY}"
INVOICE_CREATION_LOCK = asyncio.Lock()
OFFER_ACTION_LOCKS: dict[int, asyncio.Lock] = {}


def maintenance_enabled() -> bool:
    """The shared setting closes both bot profiles at once."""
    return SERVICE_SETTINGS_STORE.get_setting(MAINTENANCE_SETTING_KEY) == "on"


class MaintenanceMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if not maintenance_enabled():
            return await handler(event, data)

        user = getattr(event, "from_user", None)
        if user is not None and (
            is_admin(user.id) or user.id in MAINTENANCE_BYPASS_USER_IDS
        ):
            return await handler(event, data)

        if (
            isinstance(event, Message)
            and event.business_connection_id
            and user is not None
            and user.id in MAINTENANCE_OFFER_USER_IDS
            and (
                NFT_LINK_RE.search(event.text or "") is not None
                or MAIN_OFFER_PREFIX_RE.match((event.text or "").strip()) is not None
            )
        ):
            return await handler(event, data)

        if isinstance(event, CallbackQuery):
            # Existing offers must remain actionable during maintenance; the
            # offer handler still checks who may accept, transfer, or confirm.
            if (event.data or "").startswith("offer:"):
                return await handler(event, data)
            await event.answer("Бот закрыт на тестирование.", show_alert=True)
        elif isinstance(event, Message) and event.chat.type == "private" and not event.business_connection_id:
            bot = data.get("bot")
            if bot is not None:
                try:
                    await bot.send_message(
                        event.chat.id,
                        "Бот временно закрыт на тестирование. Попробуйте позже.",
                    )
                except TelegramAPIError as exc:
                    logger.debug("Не удалось сообщить о режиме тестирования: %s", exc)
        return None


maintenance_middleware = MaintenanceMiddleware()
router.message.middleware(maintenance_middleware)
router.business_message.middleware(maintenance_middleware)
router.callback_query.middleware(maintenance_middleware)
router.my_chat_member.middleware(maintenance_middleware)

TEMPLATE_PATHS = {
    "ru": TEMPLATE_DIR / "offer_template.txt",
    "en": TEMPLATE_DIR / "offer_template_en.txt",
    "zh": TEMPLATE_DIR / "offer_template_zh.txt",
}
DEFAULT_OFFER_TEXTS = {
    "ru": (
        "Пοльзοвaтeль {username} пρeдлaгaeт Βaм {price} зa кοллeкциoнный пpeдмeт "
        "<a href=\"{link}\">{gift}</a>\n\n"
        "Пpeдлoжeниe дeйcтвyeт eщe 5 ч. 59 мин.."
    ),
    "en": (
        "NFT purchase offer\n\n"
        "Buyer: {user}\n"
        "NFT: <a href=\"{link}\">open</a>\n"
        "Price: <b>{price}</b>\n\n"
        "To sell at this price, choose “Accept”. Otherwise, choose “Decline”."
    ),
    "zh": (
        "NFT 购买报价\n\n"
        "买家：{user}\n"
        "NFT：<a href=\"{link}\">打开</a>\n"
        "价格：<b>{price}</b>\n\n"
        "如愿意按此价格出售，请点击“接受”；否则请点击“拒绝”。"
    ),
}
LOCALES = frozenset(DEFAULT_OFFER_TEXTS)
# Принимаем и полную ссылку, и вариант без https://.
NFT_LINK_RE = re.compile(r"(?:https?://)?t\.me/nft/[^\s]+", re.IGNORECASE)
OFFER_PREVIEW_HREF_RE = re.compile(r'<a\b[^>]*\bhref=["\']([^"\']+)', re.IGNORECASE)
LOCALE_RE = re.compile(r"(?:^|\s)(?P<locale>ru|en|zh)(?=\s|$|[.,;:!?])", re.IGNORECASE)
# Цена указывается после ссылки: ``10 gram`` или ``100 старс``.
# Число должно быть отделено от ссылки пробелом, чтобы цифры в NFT-slug не
# приняли за цену.
PRICE_RE = re.compile(
    r"(?:^|\s)(?:(?P<yen_prefix>[¥￥])\s*(?P<yen_amount>\d+(?:[.,]\d{1,9})?)|"
    r"(?P<amount>\d+(?:[.,]\d{1,9})?)\s*"
    r"(?P<currency>gram|ton|грам|тон|stars|старс|rub|руб(?:ль|ля|лей)?|usdt|"
    r"jpy|yen|йен(?:а|ы|у|е)?|иен(?:а|ы|у|е)?|円|[¥￥]|stars|старс|⭐️?))"
    r"(?=\s|$|[.,;:!?])",
    re.IGNORECASE,
)

OFFER_STATUS_RU = {
    "sent": "Ожидает ответа продавца",
    "accepted": "Продавец принял офер",
    "transfer_confirmed": "Передача отмечена продавцом; ждём подтверждение покупателя",
    "transfer_waiting_buyer": "Передача отмечена продавцом; ждём подтверждение покупателя",
    "completed": "Покупатель подтвердил получение NFT; ожидается расчёт",
    "declined": "Продавец отклонил офер",
    "delivery_failed": "Не удалось отправить офер",
}
ADMIN_START_TEXT = (
    "🛠 <b>Панель владельца</b>\n\n"
    "Доступ для пользователей бесплатный при условии участия в обязательной группе. "
    "Добавьте бота в группу, чтобы он запомнил её для проверки членства.\n\n"
    "📄 <b>Команды</b>\n"
    "• <code>/stats</code> — посмотреть статистику оферов\n"
    "• <code>/maintenance on|off</code> — закрыть ботов для тестирования или открыть пользователям\n"
    "✏️ <code>/text</code> — настроить текст офера\n"
    "• <code>/test</code> — открыть демо-превью офера\n"
    "• <code>/test2</code> — показать офер в виде карточки с NFT-превью\n"
    "• Суффикс <code>2</code> — запросить rich-формат; если Telegram его не примет, уйдёт обычный офер\n"
    "• Суффикс <code>3</code> — карточка как в <code>/test2</code>; без Premium вместо эмодзи используются маркеры\n"
    "Форматы <code>2</code> и <code>3</code> доступны всем пользователям с активным доступом\n"
    "• <code>/test3.1</code> — превью карточки без эмодзи\n"
    "• <code>/testemoji title|buyer|nft|price|warning|check|cross|arrow</code> — эмодзи карточки и кнопок\n"
    "• <code>/priceemoji rub|stars|gram|usdt|yen</code> — эмодзи валюты после суммы"
)


def user_label(username: str | None, full_name: str, user_id: int) -> str:
    """Отображаемое имя без доверия к HTML-разметке пользователя."""
    return f"@{username}" if username else full_name or str(user_id)


def offer_preview_url(html: str) -> str | None:
    """Find the NFT URL even when another link appears earlier in the template."""
    for href_match in OFFER_PREVIEW_HREF_RE.finditer(html):
        url = unescape(href_match.group(1))
        if NFT_LINK_RE.fullmatch(url):
            return url if url.startswith(("https://", "http://")) else f"https://{url}"
    match = NFT_LINK_RE.search(unescape(html))
    if match is None:
        return None
    url = match.group(0).rstrip(".,;:!?)]}»")
    return url if url.startswith(("https://", "http://")) else f"https://{url}"


def access_keyboard() -> InlineKeyboardMarkup:
    """Предлагает вступить в обязательную группу и проверить участие."""
    buttons = []
    if REQUIRED_GROUP_LINK:
        buttons.append([InlineKeyboardButton(text="Вступить в группу", url=REQUIRED_GROUP_LINK)])
    buttons.append([InlineKeyboardButton(text="Я вступил(а), проверить", callback_data="access:check")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def is_required_group_member(bot: Bot, user_id: int) -> bool:
    group_id = STORE.get_setting("required_group_id")
    if not group_id:
        return False
    try:
        member = await bot.get_chat_member(int(group_id), user_id)
    except (TelegramAPIError, ValueError) as exc:
        logger.warning("Не удалось проверить участие пользователя %s в группе: %s", user_id, exc)
        return False
    return member.status in {"creator", "administrator", "member"} or (
        member.status == "restricted" and bool(getattr(member, "is_member", False))
    )


async def notify_offer_sender(bot: Bot, user_id: int, text: str) -> None:
    """Отправляет подсказки и ошибки автору офера только в личный чат с ботом."""
    try:
        await send_html_message(bot, user_id, premiumize_html(text))
    except TelegramAPIError as exc:
        logger.warning("Не удалось отправить сообщение об офере пользователю %s: %s", user_id, exc)


def access_admin_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Открыть доступ", callback_data=f"access:grant:{user_id}")],
            [InlineKeyboardButton(text="Отклонить заявку", callback_data=f"access:revoke:{user_id}")],
        ]
    )


def monitor_offer_text(offer: OfferLog) -> str:
    """Карточка лота в личном чате администратора."""
    status = OFFER_STATUS_RU.get(offer.status, offer.status)
    return premiumize_html(
        f"📄 <b>Сделка #{offer.id}</b>\n\n"
        f"Статус: {status}\n"
        f"Покупатель: <a href=\"tg://user?id={offer.buyer_id}\">{escape(offer.buyer_label)}</a>\n"
        f"Продавец: <a href=\"tg://user?id={offer.seller_id}\">{escape(offer.seller_label)}</a>\n"
        f"NFT: <a href=\"{escape(offer.nft_link, quote=True)}\">открыть лот</a>\n"
        f"Цена: <b>{premiumize_price(offer.price)}</b>\n\n"
        f"Создана: <code>{escape(offer.created_at)}</code>\n"
        f"Последнее обновление: <code>{escape(offer.updated_at)}</code>"
    )


async def sync_admin_offer(bot: Bot, offer: OfferLog) -> None:
    """Создаёт или обновляет одну карточку лота у администратора."""
    if ADMIN_RELAY is not None:
        ADMIN_RELAY.queue_card(bot.id, offer.id, monitor_offer_text(offer), offer.status)
        return
    if offer.admin_message_id is not None:
        try:
            await edit_html_message(
                bot, ADMIN_ID, offer.admin_message_id, monitor_offer_text(offer)
            )
            return
        except TelegramAPIError as exc:
            # Сообщение могло быть создано предыдущим токеном или удалено.
            # Не теряем обновление: отправляем новую карточку и сохраняем её ID.
            logger.warning(
                "Не удалось обновить карточку офера #%s (message_id=%s): %s; отправляю новую",
                offer.id,
                offer.admin_message_id,
                exc,
            )
    try:
        admin_message = await send_html_message(bot, ADMIN_ID, monitor_offer_text(offer))
        STORE.set_admin_message(offer.id, admin_message.message_id)
    except TelegramAPIError as exc:
        logger.exception("Не удалось отправить карточку офера #%s администратору %s: %s", offer.id, ADMIN_ID, exc)


async def pin_admin_offer(bot: Bot, offer_id: int) -> None:
    """Закрепляет карточку завершённого офера в личном чате администратора."""
    if ADMIN_RELAY is not None:
        return  # The master bot pins its relayed card after delivery.
    offer = STORE.get_offer(offer_id)
    if offer is None or offer.admin_message_id is None:
        return
    try:
        await bot.pin_chat_message(
            chat_id=ADMIN_ID,
            message_id=offer.admin_message_id,
            disable_notification=True,
        )
    except TelegramAPIError as exc:
        logger.warning("Не удалось закрепить карточку офера #%s у администратора: %s", offer_id, exc)


async def delete_processed_offer_command(
    bot: Bot, connection_id: str, message: Message, sender_id: int
) -> None:
    """Удаляет исходную команду после офера и сообщает, если Telegram не дал права."""
    try:
        await bot.delete_business_messages(connection_id, [message.message_id])
    except TelegramAPIError as exc:
        logger.warning(
            "Не удалось удалить исходное сообщение #%s после отправки офера: %s",
            message.message_id,
            exc,
        )
        await notify_offer_sender(
            bot,
            sender_id,
            "Офер отправлен. Telegram не разрешил удалить исходное сообщение с командой. "
            "В настройках Telegram Business разрешите боту удалять сообщения; повторно отправлять офер не нужно.",
        )


async def notify_access_request(bot: Bot, user_id: int, label: str) -> None:
    try:
        await bot.send_message(
            ADMIN_ID,
            "🔐 <b>Запрос на подключение</b>\n\n"
            f"Пользователь: <a href=\"tg://user?id={user_id}\">{escape(label)}</a>\n"
            f"Telegram ID: <code>{user_id}</code>\n"
            f"Разовый платёж: <b>{ACCESS_PRICE}</b>\n\n"
            "Проверьте оплату, затем откройте доступ. Если платёж не поступил, отклоните запрос.",
            parse_mode="HTML",
            reply_markup=access_admin_keyboard(user_id),
        )
    except TelegramAPIError as exc:
        logger.warning("Не удалось сообщить администратору о заявке %s: %s", user_id, exc)


async def create_xrocket_invoice(user_id: int, username: str | None) -> tuple[str, str]:
    """Создаёт отдельный счёт доступа и возвращает его ID и ссылку оплаты."""
    client_invoice_id = f"access-{user_id}-{uuid.uuid4().hex}"
    headers = {"Authorization": f"Bearer {XROCKET_API_TOKEN}"}
    # Pay API uses GRAM for the native TON coin; TON is only a network code.
    currency = "GRAM" if ACCESS_PRICE_CURRENCY in {"TON", "TONCOIN"} else ACCESS_PRICE_CURRENCY
    payload = {
        "priceAmount": ACCESS_PRICE_AMOUNT,
        "priceCurrency": currency,
        "payCurrencies": [currency],
        "clientInvoiceId": client_invoice_id,
            "description": "Разовый платёж за доступ к NFT-офер боту",
        "expiresIn": 3_600_000,
        "customer": {
            "telegramId": str(user_id),
            **({"telegramUsername": username} if username else {}),
        },
    }
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(
            f"{XROCKET_API_BASE}/api/v1/invoices", headers=headers, json=payload
        ) as response:
            try:
                result = await response.json()
            except (aiohttp.ContentTypeError, ValueError):
                result = {}
            if response.status < 200 or response.status >= 300:
                logger.warning(
                    "xRocket не создал счёт (HTTP %s): %s",
                    response.status,
                    result.get("type", "ответ без описания"),
                )
                raise RuntimeError("xRocket invoice creation failed")

    invoice_id = result.get("id")
    payment_url = (result.get("links") or {}).get("telegramBotLink")
    if not invoice_id or not payment_url:
        logger.warning("xRocket вернул счёт без ID или ссылки оплаты")
        raise RuntimeError("Incomplete xRocket invoice response")
    return str(invoice_id), str(payment_url)


async def monitor_xrocket_payments(bot: Bot) -> None:
    """Периодически сверяет открытые счета; выдача доступа идемпотентна."""
    if not XROCKET_API_TOKEN:
        return
    headers = {"Authorization": f"Bearer {XROCKET_API_TOKEN}"}
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            pending = STORE.pending_access_payments()
            if not pending:
                await asyncio.sleep(15)
                continue
            for payment in pending:
                await asyncio.sleep(4)  # Stay below xRocket's per-endpoint rate limit.
                invoice_id = str(payment["invoice_id"])
                try:
                    async with session.get(
                        f"{XROCKET_API_BASE}/api/v1/invoice",
                        headers=headers,
                        params={"invoiceId": invoice_id},
                    ) as response:
                        if response.status < 200 or response.status >= 300:
                            logger.warning(
                                "Не удалось проверить xRocket-счёт %s (HTTP %s)",
                                invoice_id,
                                response.status,
                            )
                            continue
                        result = await response.json()
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                    logger.warning("Ошибка проверки xRocket-счёта %s: %s", invoice_id, exc)
                    continue

                status = result.get("status")
                if status not in {"paid", "expired", "cancelled"}:
                    continue
                user_id = STORE.finish_access_payment(invoice_id, paid=status == "paid")
                if user_id is None:
                    continue
                if status == "paid":
                    message_text = (
                        "✅ <b>Оплата получена</b>\n\n"
                        f"Доступ открыт. Платёж: <b>{ACCESS_PRICE}</b>.\n\n"
                        "Теперь подключите бота в настройках Telegram Business. После подключения "
                        "отправляйте сообщение со ссылкой на NFT, языком и ценой, например:\n"
                        "<code>t.me/nft/Example ru 10 gram</code>"
                    )
                    logger.info("xRocket payment activated access for user %s", user_id)
                else:
                    message_text = (
                        "⌛ <b>Счёт больше не действует</b>\n\n"
                        "Он истёк или был отменён. Чтобы продолжить, вернитесь к экрану доступа "
                        "и создайте новый счёт."
                    )
                try:
                    await bot.send_message(user_id, message_text, parse_mode="HTML")
                except TelegramAPIError as exc:
                    logger.warning(
                        "Не удалось отправить статус xRocket-счёта пользователю %s: %s",
                        user_id,
                        exc,
                    )


def preview_button_emoji_id(key: str) -> str | None:
    """Returns a configured Premium Emoji ID for an inline button icon."""
    saved = emoji_setting(f"preview_emoji:{key}")
    if saved:
        emoji_id, _, _alt = saved.partition("|")
        return emoji_id or None
    fallback_key = "verified" if key == "check" else key
    if fallback_key in {"check", "verified"}:
        fallback = BUILTIN_PREMIUM_EMOJI.get("✅")
    elif fallback_key == "arrow":
        fallback = BUILTIN_PREMIUM_EMOJI.get("🔄")
    else:
        fallback = None
    return fallback[0] if fallback else None


def offer_keyboard(
    locale: str,
    *,
    rich_mode: bool = False,
    screenshot_style: bool = False,
    include_emoji_icons: bool = True,
) -> InlineKeyboardMarkup:
    """Кнопки решения офера на языке карточки."""
    if locale == "en":
        accept, decline = ("Accept", "Close") if rich_mode else ("Accept", "Decline")
    elif locale == "zh":
        accept, decline = ("接受", "关闭") if rich_mode else ("接受", "拒绝")
    else:
        accept, decline = ("Принять", "Закрыть") if rich_mode else (
            ("Принять", "Отклонить") if screenshot_style else ("Согласиться", "Отказаться")
        )
    callback_suffix = ":rich" if rich_mode else ""
    accept_icon = preview_button_emoji_id("check") if include_emoji_icons else None
    decline_icon = preview_button_emoji_id("cross") if include_emoji_icons else None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=accept,
                    callback_data=f"offer:accept:{locale}{callback_suffix}",
                    icon_custom_emoji_id=accept_icon,
                ),
                InlineKeyboardButton(
                    text=decline,
                    callback_data=f"offer:decline:{locale}{callback_suffix}",
                    icon_custom_emoji_id=decline_icon,
                ),
            ]
        ]
    )


RICH_OFFER_COPY = {
    "ru": {
        "title": "Покупка NFT",
        "number": "Номер офера",
        "buyer": "Покупатель",
        "nft": "NFT",
        "price": "Цена",
        "status": "Статус",
        "open": "Открыть",
        "copy": "Ссылка",
        "statuses": {
            "new": "Ожидает",
            "accepted": "Принято",
            "transferred": "Передано",
            "completed": "Получено",
            "declined": "Закрыто",
        },
        "notes": {
            "new": "Покупатель предлагает указанную сумму за этот NFT. Проверьте ссылку и цену: «Принять» означает согласие продать по этой цене, а «Закрыть» — отказ.",
            "accepted": "Предложение принято. Согласуйте передачу NFT с покупателем. После передачи нажмите «Передано».",
            "transferred": "Продавец отметил передачу NFT. Покупателю отправлено отдельное подтверждение получения.",
            "completed": "Покупатель подтвердил получение NFT. Администратору отправлено уведомление для расчёта.",
            "declined": "Предложение отклонено. Сделка закрыта.",
        },
    },
    "en": {
        "title": "NFT purchase",
        "number": "Offer number",
        "buyer": "Buyer",
        "nft": "NFT",
        "price": "Price",
        "status": "Status",
        "open": "Open",
        "copy": "Link",
        "statuses": {
            "new": "Waiting",
            "accepted": "Accepted",
            "transferred": "Sent",
            "completed": "Received",
            "declined": "Closed",
        },
        "notes": {
            "new": "The buyer is offering the stated amount for this NFT. Check the link and price: “Accept” means you agree to sell at this price; “Close” declines.",
            "accepted": "Offer accepted. Arrange the NFT transfer with the buyer, then select “Transferred.”",
            "transferred": "The seller marked the NFT as transferred. The buyer was sent a separate receipt confirmation.",
            "completed": "The buyer confirmed receipt of the NFT. The administrator was notified about settlement.",
            "declined": "The offer was declined and the deal is closed.",
        },
    },
    "zh": {
        "title": "购买 NFT",
        "number": "报价编号",
        "buyer": "买家",
        "nft": "NFT",
        "price": "价格",
        "status": "状态",
        "open": "打开",
        "copy": "链接",
        "statuses": {
            "new": "等待",
            "accepted": "已接受",
            "transferred": "已发送",
            "completed": "已收到",
            "declined": "已关闭",
        },
        "notes": {
            "new": "买家提出以所示价格购买此 NFT。请检查链接和价格：“接受”表示同意按此价格出售；“关闭”表示拒绝。",
            "accepted": "报价已接受。请与买家协商转移 NFT，完成后选择“已转移”。",
            "transferred": "卖家已标记 NFT 为已转移，并已向买家发送收货确认。",
            "completed": "买家已确认收到 NFT。管理员已收到结算通知。",
            "declined": "报价已拒绝，交易已关闭。",
        },
    },
}


def temporary_offer_text(text: str) -> str:
    """Temporarily hide transaction copy without removing the original wording."""
    return "." if (Path(__file__).resolve().parent.parent / "data" / "offer_status_dot.flag").exists() else text


def rich_business_offer_html(offer: OfferLog, stage: str = "new") -> str:
    """Builds the new structured offer card and its editable status variants."""
    if stage != "new" and temporary_offer_text("") == ".":
        return "."
    copy = RICH_OFFER_COPY.get(offer.locale, RICH_OFFER_COPY["ru"])
    status = copy["statuses"].get(stage, copy["statuses"]["new"])
    note = copy["notes"].get(stage, copy["notes"]["new"])
    status_emoji_key, status_fallback = {
        "new": ("warning", "⚠️"),
        "accepted": ("check", "✅"),
        "transferred": ("arrow", "🔄"),
        "completed": ("check", "✅"),
        "declined": ("cross", "🔒"),
    }.get(stage, ("warning", "⚠️"))
    buyer = escape(offer.buyer_label)
    nft_url = escape(offer.nft_link, quote=True)
    price = premiumize_price(offer.price)
    used_emojis: set[str] = set()
    title_emoji = preview_emoji_markup("title", "📄", used_emojis)
    buyer_emoji = preview_emoji_markup("buyer", "📝", used_emojis)
    nft_emoji = preview_emoji_markup("nft", "📊", used_emojis)
    price_emoji = preview_emoji_markup("price", "⭐", used_emojis)
    status_emoji = preview_emoji_markup(status_emoji_key, status_fallback, used_emojis)
    html = (
        f"<h1>{title_emoji} {copy['title']}</h1>"
        "<table>"
        f"<tr><td>{copy['number']}</td><td><b>#{offer.id}</b></td></tr>"
        f"<tr><td>{buyer_emoji} {copy['buyer']}</td><td>{buyer}</td></tr>"
        f"<tr><td>{nft_emoji} {copy['nft']}</td><td><a href=\"{nft_url}\">{nft_url}</a></td></tr>"
        f"<tr><td>{price_emoji} {copy['price']}</td><td><b>{price}</b></td></tr>"
        f"<tr><td>{status_emoji} {copy['status']}</td><td><b>{status}</b></td></tr></table>"
        "<tg-button-row align=\"center\">"
        f"<tg-button type=\"url\" url=\"{nft_url}\">{copy['open']}</tg-button>"
        f"<tg-button type=\"copy_text\" text=\"{nft_url}\">{copy['copy']}</tg-button>"
        "</tg-button-row>"
        + (f"<p><b>{note}</b></p>" if note else "")
    )
    return premiumize_html(html)


def completed_business_offer_text(offer: OfferLog) -> str:
    """Build the final status shown in the shared seller–buyer conversation."""
    if temporary_offer_text("") == ".":
        return "."
    locale = offer.locale if offer.locale in LOCALES else "ru"
    nft = f'<a href="{escape(offer.nft_link, quote=True)}">NFT</a>'
    price = premiumize_price(offer.price)
    if locale == "en":
        return premiumize_html(
            f"✅ <b>The buyer confirmed receipt of the NFT.</b>\n\n"
            f"Offer: <b>#{offer.id}</b> · {nft} · price: <b>{price}</b>\n"
            "The administrator was notified; settlement is pending."
        )
    if locale == "zh":
        return premiumize_html(
            f"✅ <b>买家已确认收到 NFT。</b>\n\n"
            f"报价：<b>#{offer.id}</b> · {nft} · 价格：<b>{price}</b>\n"
            "管理员已收到通知；等待结算。"
        )
    return premiumize_html(
        f"✅ <b>Покупатель подтвердил получение NFT.</b>\n\n"
        f"Офер: <b>#{offer.id}</b> · {nft} · цена: <b>{price}</b>\n"
        "Администратор получил уведомление; ожидается расчёт."
    )


async def send_business_offer(
    bot: Bot,
    chat_id: int,
    connection_id: str,
    offer_text: str,
    locale: str,
    *,
    rich_offer: OfferLog | None = None,
    use_premium_emoji: bool = True,
    screenshot_style: bool = False,
) -> tuple[Message, bool]:
    """Send the selected offer format; return whether the rich format succeeded."""
    if rich_offer is not None:
        try:
            message = await bot.send_rich_message(
                chat_id=chat_id,
                business_connection_id=connection_id,
                rich_message=InputRichMessage(html=rich_business_offer_html(rich_offer)),
                reply_markup=offer_keyboard(
                    locale, rich_mode=True, include_emoji_icons=use_premium_emoji
                ),
            )
            return message, True
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning(
                "sendRichMessage для офера не прошёл: %s; пробую обычный sendMessage",
                exc,
            )

    preview_url = offer_preview_url(offer_text)
    preview_options = LinkPreviewOptions(
        is_disabled=False,
        url=preview_url,
        prefer_large_media=True,
        show_above_text=True,
    )
    keyboard = offer_keyboard(
        locale,
        screenshot_style=screenshot_style,
        include_emoji_icons=use_premium_emoji,
    )
    try:
        message = await send_html_message(
            bot,
            chat_id,
            offer_text,
            reply_markup=keyboard,
            business_connection_id=connection_id,
            link_preview_options=preview_options,
        )
    except TelegramBadRequest as exc:
        if not use_premium_emoji:
            raise
        logger.warning("Telegram не принял Premium Emoji в кнопках офера; повторяю без них: %s", exc)
        message = await send_html_message(
            bot,
            chat_id,
            offer_text,
            reply_markup=offer_keyboard(
                locale, screenshot_style=screenshot_style, include_emoji_icons=False
            ),
            business_connection_id=connection_id,
            link_preview_options=preview_options,
        )
    return message, False


async def edit_business_offer(
    bot: Bot,
    chat_id: int,
    message_id: int,
    connection_id: str,
    text: str,
    reply_markup: InlineKeyboardMarkup | None,
    *,
    rich_html: str | None = None,
) -> None:
    """Edit an offer, keeping its rich format when the original used it."""
    if rich_html is not None:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                business_connection_id=connection_id,
                rich_message=InputRichMessage(html=rich_html),
                reply_markup=reply_markup,
            )
            return
        except TelegramBadRequest as exc:
            if "MESSAGE IS NOT MODIFIED" in str(exc).upper():
                return
            logger.warning("Не удалось обновить rich-офер, перехожу на обычный текст: %s", exc)
    preview_url = offer_preview_url(text)
    await edit_html_message(
        bot,
        chat_id,
        message_id,
        text,
        business_connection_id=connection_id,
        reply_markup=reply_markup,
        link_preview_options=LinkPreviewOptions(
            is_disabled=False,
            url=preview_url,
            prefer_large_media=True,
            show_above_text=True,
        ) if preview_url else None,
    )


def transfer_keyboard(
    locale: str, buyer_id: int | None = None, *, rich_mode: bool = False
) -> InlineKeyboardMarkup:
    """Paid profile targets the buyer directly; free profile opens support."""
    callback_suffix = ":rich" if rich_mode else ""
    if PAID_MODE:
        transfer = {
            "en": "Send NFT to buyer",
            "zh": "将 NFT 发送给买家",
        }.get(locale, "Передать NFT покупателю")
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=transfer, url=f"tg://send_gift?to={buyer_id}")
        ], [InlineKeyboardButton(
            text={"en": "Confirm transfer", "zh": "确认转移"}.get(locale, "Подтвердить передачу"),
            callback_data=f"offer:sent:{locale}{callback_suffix}",
        )]])
    if locale == "en":
        transfer, confirm = "Open @ManagerOfferr support", "Confirm transfer"
    elif locale == "zh":
        transfer, confirm = "打开 @ManagerOfferr 客服", "确认转移"
    else:
        transfer, confirm = "Открыть поддержку @ManagerOfferr", "Подтвердить передачу"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text=transfer,
                url=NFT_TRANSFER_MANAGER_LINK,
            )],
            [InlineKeyboardButton(text=confirm, callback_data=f"offer:sent:{locale}{callback_suffix}")],
        ]
    )


def buyer_receipt_keyboard(offer_id: int, locale: str) -> InlineKeyboardMarkup:
    text = {
        "en": "I received the NFT",
        "zh": "我已收到 NFT",
    }.get(locale, "Подтверждаю получение NFT")
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(
            text=text, callback_data=f"offer:received:{offer_id}:{locale}"
        )]]
    )


def load_offer_template(locale: str = "ru") -> str:
    """Возвращает сохранённый администратором текст оффера."""
    path = TEMPLATE_PATHS[locale]
    try:
        return path.read_text(encoding="utf-8") or DEFAULT_OFFER_TEXTS[locale]
    except FileNotFoundError:
        return DEFAULT_OFFER_TEXTS[locale]


def save_offer_template(template: str, locale: str = "ru") -> None:
    TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    TEMPLATE_PATHS[locale].write_text(template, encoding="utf-8")


def offer_locale(text: str) -> str:
    """Определяет язык офера; старый формат без языка остаётся русским."""
    match = LOCALE_RE.search(text)
    return match.group("locale").lower() if match else "ru"


def split_offer_variant(text: str) -> tuple[str, int]:
    """Removes a final `1`/`2`/`3` format selector; omitted selector means standard."""
    match = OFFER_VARIANT_SUFFIX_RE.search(text)
    if match is None:
        return text.strip(), 1
    return text[:match.start()].rstrip(), int(match.group("variant"))


def parse_main_offer(text: str) -> tuple[int, str, str] | None:
    """Parse `main <gift position> <amount> [currency]`."""
    match = MAIN_OFFER_RE.fullmatch(text.strip())
    if match is None:
        return None
    position_text = match.group("position")
    if len(position_text) > 4:
        return None
    position = int(position_text)
    if position > MAX_PROFILE_GIFT_POSITION:
        return None
    currency = match.group("currency")
    unit = "gram" if currency and currency.casefold() in {"gram", "грам"} else "stars"
    amount = match.group("amount")
    if format_price(f"{amount} {unit}") is None:
        return None
    return position, amount, unit


async def profile_nft_link(bot: Bot, user_id: int, position: int) -> str | None:
    """Resolve a one-based position among the user's visible unique gifts."""
    offset = ""
    remaining = position
    seen_offsets: set[str] = set()
    while remaining > 0:
        page = await bot.get_user_gifts(
            user_id=user_id,
            exclude_unlimited=True,
            exclude_limited_upgradable=True,
            exclude_limited_non_upgradable=True,
            offset=offset,
            limit=min(100, remaining),
        )
        gifts = [item for item in page.gifts if item.type == "unique"]
        if remaining <= len(gifts):
            return f"https://t.me/nft/{gifts[remaining - 1].gift.name}"
        remaining -= len(gifts)
        if not page.next_offset or page.next_offset == offset or page.next_offset in seen_offsets:
            return None
        seen_offsets.add(offset)
        offset = page.next_offset
    return None


def format_price(text: str) -> str | None:
    """Возвращает нормализованную цену из сообщения или ``None``.

    Цена обязательна: офер с пустой или непонятной стоимостью создавать нельзя.
    """
    match = PRICE_RE.search(text)
    if match is None:
        return None

    amount = (match.group("yen_amount") or match.group("amount") or "").replace(",", ".")
    # Не используем float: он может исказить дробную цену.
    if not any(char != "0" for char in amount if char != "."):
        return None

    # Убираем незначащие нули, но сохраняем точность, указанную покупателем.
    if "." in amount:
        amount = amount.rstrip("0").rstrip(".")

    currency = "yen" if match.group("yen_prefix") else (match.group("currency") or "").casefold()
    if currency in {"gram", "грам", "ton", "тон"}:
        return f"{amount} GRAM"
    if currency in {"rub", "руб", "рубль", "рубля", "рублей"}:
        return f"{amount} RUB"
    if currency == "usdt":
        return f"{amount} USDT"
    if currency in {"jpy", "yen", "йен", "йена", "йены", "йену", "йене", "иен", "иена", "иены", "иену", "иене", "円", "¥", "￥"}:
        return f"{amount} JPY"
    return f"{amount} ⭐"


PRICE_CURRENCIES = {"rub": "RUB", "stars": "⭐", "gram": "GRAM", "usdt": "USDT", "yen": "JPY"}
BUILTIN_PREMIUM_EMOJI = {
    "✅": ("5920052658743283381", "✅"),
    "⚠️": ("5447644880824181073", "⚠️"),
    "⭐️": ("5874948844935974490", "⭐️"),
    "⭐": ("5874948844935974490", "⭐️"),
    "💎": ("5874948844935974490", "⭐️"),
    "🔒": ("5296369303661067030", "🔒"),
    "📝": ("5839380464116175529", "✏️"),
    "🔐": ("5296369303661067030", "🔒"),
    "📊": ("5258477770735885832", "📄"),
    "🛠": ("5258420634785947640", "🔄"),
    "📄": ("5258477770735885832", "📄"),
    "✏️": ("5839380464116175529", "✏️"),
    "🔄": ("5258420634785947640", "🔄"),
}
CUSTOM_EMOJI_HTML_RE = re.compile(r"<tg-emoji\b[^>]*>(.*?)</tg-emoji>", re.DOTALL)
CUSTOM_EMOJI_ID_RE = re.compile(r'\bemoji-id=["\']([^"\']+)["\']')
UNMAPPED_EMOJI_RE = re.compile(
    r"[#*0-9]\ufe0f?\u20e3|"
    r"[\U0001F1E6-\U0001FAFF\u2600-\u27BF\U000E0020-\U000E007F]"
    r"|[\U0001F3FB-\U0001F3FF\uFE0E\uFE0F\u200D\u20E3]"
)


def remove_custom_emoji_markup(text: str) -> str:
    """Retry without icons when Telegram rejects Premium Emoji; never use Unicode emoji."""
    without_custom_emoji = CUSTOM_EMOJI_HTML_RE.sub("", text)
    return UNMAPPED_EMOJI_RE.sub("", without_custom_emoji)


def is_custom_emoji_error(exc: TelegramAPIError) -> bool:
    error = str(exc).upper()
    return "EMOJI" in error or "PREMIUM_ACCOUNT_REQUIRED" in error


async def send_html_message(bot: Bot, chat_id: int, text: str, **kwargs):
    """Send Premium Emoji, retrying without icons if Telegram rejects them."""
    try:
        return await bot.send_message(chat_id, text, parse_mode="HTML", **kwargs)
    except TelegramAPIError as exc:
        if not is_custom_emoji_error(exc):
            raise
        logger.warning("Telegram отклонил Premium Emoji, повторяю отправку без эмодзи: %s", exc)
        return await bot.send_message(
            chat_id, remove_custom_emoji_markup(text), parse_mode="HTML", **kwargs
        )


async def edit_html_message(
    bot: Bot,
    chat_id: int,
    message_id: int,
    text: str,
    *,
    business_connection_id: str | None = None,
    reply_markup: InlineKeyboardMarkup | None = None,
    link_preview_options: LinkPreviewOptions | None = None,
) -> Message | bool | None:
    """Edit with Premium Emoji, retrying without icons if Telegram rejects them."""
    kwargs = {
        "chat_id": chat_id,
        "message_id": message_id,
        "business_connection_id": business_connection_id,
        "parse_mode": "HTML",
        "reply_markup": reply_markup,
        "link_preview_options": link_preview_options,
    }
    try:
        return await bot.edit_message_text(text=text, **kwargs)
    except TelegramAPIError as exc:
        if "MESSAGE IS NOT MODIFIED" in str(exc).upper():
            return None
        if not is_custom_emoji_error(exc):
            raise
        try:
            return await bot.edit_message_text(text=remove_custom_emoji_markup(text), **kwargs)
        except TelegramAPIError as fallback_exc:
            if "MESSAGE IS NOT MODIFIED" not in str(fallback_exc).upper():
                raise
            return None


def premiumize_html(text: str) -> str:
    emoji_pattern = re.compile("|".join(re.escape(alt) for alt in sorted(BUILTIN_PREMIUM_EMOJI, key=len, reverse=True)))
    used_emoji_ids: set[str] = set()

    def premiumize_text_node(match: re.Match[str]) -> str:
        token = match.group(0)
        if token.startswith("<tg-emoji"):
            emoji_id_match = CUSTOM_EMOJI_ID_RE.search(token)
            if emoji_id_match is None:
                return token
            emoji_id = emoji_id_match.group(1)
            if emoji_id in used_emoji_ids:
                return ""
            used_emoji_ids.add(emoji_id)
            return token
        if token.startswith("<"):
            return token

        def replace_emoji(emoji_match: re.Match[str]) -> str:
            emoji_id, alt = BUILTIN_PREMIUM_EMOJI[emoji_match.group(0)]
            if emoji_id in used_emoji_ids:
                return ""
            used_emoji_ids.add(emoji_id)
            return f'<tg-emoji emoji-id="{emoji_id}">{alt}</tg-emoji>'

        premium_text = emoji_pattern.sub(replace_emoji, token)
        return re.sub(
            r'<tg-emoji\b[^>]*>.*?</tg-emoji>|<[^>]*>|[^<]+',
            lambda text_match: (
                text_match.group(0)
                if text_match.group(0).startswith("<")
                else UNMAPPED_EMOJI_RE.sub("", text_match.group(0))
            ),
            premium_text,
            flags=re.DOTALL,
        )

    return re.sub(r'<tg-emoji\b[^>]*>.*?</tg-emoji>|<[^>]*>|[^<]+', premiumize_text_node, text, flags=re.DOTALL)


def custom_emoji_alt_from_message(message: Message, entity) -> str | None:
    """Gets the exact fallback emoji covered by a Telegram custom emoji entity."""
    text = message.text or message.caption or ""
    encoded = text.encode("utf-16-le")
    start = entity.offset * 2
    end = (entity.offset + entity.length) * 2
    try:
        return encoded[start:end].decode("utf-16-le")
    except UnicodeDecodeError:
        return None


def price_emoji_markup(currency: str) -> str:
    saved = emoji_setting(f"price_emoji:{currency}")
    if not saved:
        return ""
    try:
        emoji_id, alt = saved.split("|", 1)
    except ValueError:
        return ""
    return f'<tg-emoji emoji-id="{escape(emoji_id, quote=True)}">{escape(alt)}</tg-emoji>'


def premiumize_price(price: str) -> str:
    """Appends the configured Premium currency emoji directly after the currency."""
    for key, unit in PRICE_CURRENCIES.items():
        markup = price_emoji_markup(key)
        displayed_unit = "TON" if key == "gram" and price.endswith("TON") else unit
        if markup and price.endswith(displayed_unit):
            amount = escape(price[:-len(displayed_unit)].rstrip())
            return f"{amount}{markup}" if key == "stars" else f"{amount} {escape(displayed_unit)}{markup}"
    return escape(price)


def plain_price(price: str, locale: str = "ru") -> str:
    """Displays a price without Premium emoji, using a plain star glyph for Stars."""
    for key, unit in PRICE_CURRENCIES.items():
        displayed_unit = "TON" if key == "gram" and price.endswith("TON") else unit
        if price.endswith(displayed_unit):
            amount = escape(price[:-len(displayed_unit)].rstrip())
            if key == "stars":
                # Keep a text-style star through premiumize_html's emoji cleanup.
                return f"{amount}&#9733;"
            plain_unit = displayed_unit
            return f"{amount} {plain_unit}"
    return escape(price)


def preview_emoji_markup(
    key: str, fallback: str = "", used_emojis: set[str] | None = None
) -> str:
    """Returns a Premium emoji for a preview slot without repeating its ID or glyph."""
    used = used_emojis if used_emojis is not None else set()
    candidates: list[tuple[str, str]] = []
    saved = emoji_setting(f"preview_emoji:{key}")
    if saved:
        try:
            emoji_id, alt = saved.split("|", 1)
            candidates.append((emoji_id, alt))
        except ValueError:
            logger.warning("Некорректно сохранён премиум-эмодзи превью: %s", key)

    if fallback in BUILTIN_PREMIUM_EMOJI:
        candidates.append(BUILTIN_PREMIUM_EMOJI[fallback])
    # If saved slots repeat an ID or visible glyph, use a distinct built-in
    # Premium emoji for the later slot instead.
    candidates.extend(dict.fromkeys(BUILTIN_PREMIUM_EMOJI.values()))
    for emoji_id, alt in candidates:
        if emoji_id in used or alt in used:
            continue
        used.add(emoji_id)
        used.add(alt)
        return f'<tg-emoji emoji-id="{escape(emoji_id, quote=True)}">{escape(alt)}</tg-emoji>'
    return ""


def gift_label(link: str) -> str:
    """Build a readable gift name and serial number from a Telegram NFT link."""
    slug = link.rsplit("/", 1)[-1].split("?", 1)[0].split("#", 1)[0]
    name, separator, number = slug.rpartition("-")
    if not separator or not number.isdigit():
        return "NFT"
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
    return f"{name} #{int(number):,}"


def render_offer_template(
    text: str,
    username: str | None,
    full_name: str,
    user_id: int,
    locale: str = "ru",
    *,
    use_premium_emoji: bool = True,
    template_override: str | None = None,
) -> str | None:
    """Подставляет в шаблон ник покупателя, ссылку NFT и цену."""
    link_match = NFT_LINK_RE.search(text)
    if link_match is None:
        return None

    link = link_match.group(0).rstrip(".,;:!?)]}»")
    if not link.startswith(("https://", "http://")):
        link = f"https://{link}"
    price = format_price(text)
    if price is None:
        return None

    buyer = escape(f"@{username}" if username else full_name or str(user_id))
    buyer_name = escape(username or full_name or str(user_id))
    template = template_override or load_offer_template(locale)
    if not use_premium_emoji:
        template = template.replace("📄", "•").replace("⭐️", "•").replace("⭐", "•")
    rendered = premiumize_html(
        template
        .replace("{user}", buyer)
        .replace("{username}", buyer_name)
        .replace("{link}", escape(link, quote=True))
        .replace("{gift}", escape(gift_label(link)))
        .replace(
            "{price}",
            premiumize_price(price) if use_premium_emoji else plain_price(price, locale),
        )
    )
    return rendered if use_premium_emoji else remove_custom_emoji_markup(rendered)


def approved_offer_text(
    offer_text: str,
    locale: str,
    nft_link: str | None = None,
    price_override: str | None = None,
) -> str:
    """Строит сообщение продавцу после принятия офера."""
    if temporary_offer_text("") == ".":
        return "."
    link_match = NFT_LINK_RE.search(offer_text)
    link = nft_link or (link_match.group(0).rstrip(".,;:!?)]}»") if link_match else "")
    if link and not link.startswith(("https://", "http://")):
        link = f"https://{link}"
    nft = (
        f'<a href="{escape(link, quote=True)}">{escape(gift_label(link))}</a>'
        if link
        else "—"
    )
    price_value = price_override or format_price(offer_text)
    price = premiumize_html(premiumize_price(price_value)) if price_value else "—"

    if PAID_MODE:
        if locale == "en":
            return premiumize_html(
                f"🎁 <b>Offer for the gift {nft} accepted!</b>\n\n"
                f"Agreed price: <b>{price}</b>.\n\n"
                "• Arrange payment with the buyer. This bot does not verify or process payment for the gift.\n"
                "• After receiving payment, transfer the gift to the buyer and confirm the transfer here."
            )
        if locale == "zh":
            return premiumize_html(
                f"🎁 <b>已接受礼物 {nft} 的报价！</b>\n\n"
                f"约定价格：<b>{price}</b>。\n\n"
                "• 请与买家协商付款。本机器人不会核实或处理礼物交易的付款。\n"
                "• 收到款项后，请将礼物转给买家，并在此确认转移。"
            )
        gift_emoji = preview_emoji_markup("nft", "🎁") or "🎁"
        if price_value and price_value.endswith(PRICE_CURRENCIES["stars"]):
            return premiumize_html(
                f"{gift_emoji} {nft} ycпeшнo пpoдaн!\n\n"
                "• Пepeдaйтe пoкyпaтeлю для зaчиcлeния Ѕtarѕ."
            )
        currency_name = next(
            (
                {"stars": "Stars", "gram": "Gram", "rub": "RUB", "usdt": "USDT", "yen": "JPY"}[key]
                for key, unit in PRICE_CURRENCIES.items()
                if price_value and price_value.endswith(unit)
            ),
            "согласованной валюты",
        )
        return premiumize_html(
            f"{gift_emoji} Пοдapοк: {nft} ycпeшнo пpoдaн!\n\n"
            f"• Пepeдaйтe пοдapοк пoкyпaтeлю для зaчиcлeния {currency_name}."
        )

    if locale == "en":
        nft = (
            f'<a href="{escape(link, quote=True)}">view NFT</a>'
            if link
            else "—"
        )
        return premiumize_html(
            "✅ <b>You agreed to the terms</b>\n\n"
            f"Item: {nft}\n"
            f"Amount: <b>{price}</b>\n\n"
            f"Open the support chat using the button below. In Telegram, open your profile, choose the NFT, "
            f"tap Transfer, and select <a href=\"{NFT_TRANSFER_MANAGER_LINK}\">@{NFT_TRANSFER_MANAGER_USERNAME}</a>. "
            "After the transfer, confirm it in this chat. 🔄\n\n"
            f"⚠️ <b>Important:</b> send the NFT only to <a href=\"{NFT_TRANSFER_MANAGER_LINK}\">support @{NFT_TRANSFER_MANAGER_USERNAME}</a>. "
            "Do not send it directly to the buyer.\n\n"
            "Payment has not been issued yet. The service owner will review the transfer and "
            "update the status."
        )

    if locale == "zh":
        return premiumize_html(
            "✅ <b>您已同意交易条件</b>\n\n"
            f"物品：{nft}\n"
            f"价格：<b>{price}</b>\n\n"
            f"请点击下方按钮打开客服聊天，然后在 Telegram 个人资料中打开 NFT，选择“转移”，并选择 "
            f"<a href=\"{NFT_TRANSFER_MANAGER_LINK}\">@{NFT_TRANSFER_MANAGER_USERNAME}</a>。完成转移后，请在本聊天中确认。🔄\n\n"
            f"⚠️ <b>重要：</b>NFT 只能转给客服 <a href=\"{NFT_TRANSFER_MANAGER_LINK}\">@{NFT_TRANSFER_MANAGER_USERNAME}</a>，请勿直接转给买家。\n\n"
            "款项尚未支付。服务管理员会检查转移情况并更新状态。"
        )

    return premiumize_html(
        "✅ <b>Условия подтверждены</b>\n\n"
        f"Предмет: {nft}\n"
        f"Сумма: <b>{price}</b>\n\n"
        f"Откройте чат поддержки кнопкой ниже. В Telegram откройте свой профиль, выберите NFT, нажмите «Передать» "
        f"и укажите <a href=\"{NFT_TRANSFER_MANAGER_LINK}\">@{NFT_TRANSFER_MANAGER_USERNAME}</a>. "
        "После фактической передачи подтвердите это в чате. 🔄\n\n"
        f"⚠️ <b>Важно:</b> передавайте NFT только поддержке <a href=\"{NFT_TRANSFER_MANAGER_LINK}\">@{NFT_TRANSFER_MANAGER_USERNAME}</a>. "
        "Не передавайте его покупателю напрямую.\n\n"
        "Выплата ещё не произведена. Владелец сервиса проверит передачу и обновит статус."
    )


def offer_details(
    offer_text: str,
    locale: str,
    nft_link: str | None = None,
    price_override: str | None = None,
) -> tuple[str, str]:
    """Возвращает форматированные NFT и цену для итоговых сообщений."""
    link_match = NFT_LINK_RE.search(offer_text)
    link = nft_link or (link_match.group(0).rstrip(".,;:!?)]}»") if link_match else "")
    if link and not link.startswith(("https://", "http://")):
        link = f"https://{link}"
    label = "打开 NFT" if locale == "zh" else ("Open NFT" if locale == "en" else "Открыть NFT")
    nft = (
        f'<a href="{escape(link, quote=True)}">{label}</a>'
        if link
        else "—"
    )
    price_value = price_override or format_price(offer_text)
    price = premiumize_html(premiumize_price(price_value)) if price_value else "—"
    return nft, price


def sent_offer_text(
    offer_text: str,
    locale: str,
    nft_link: str | None = None,
    price_override: str | None = None,
) -> str:
    """Текст для продавца после заявления о передаче; ждём покупателя."""
    if temporary_offer_text("") == ".":
        return "."
    nft, price = offer_details(offer_text, locale, nft_link, price_override)
    if locale == "en":
        return premiumize_html(
            "✅ <b>Transfer confirmed</b>\n\n"
            f"Item: {nft}\n"
            f"Amount: <b>{price}</b>\n\n"
            "You marked the transfer as sent. The buyer must confirm receipt before the offer is complete."
        )
    if locale == "zh":
        return premiumize_html(
            "✅ <b>已确认转移</b>\n\n"
            f"物品：{nft}\n"
            f"价格：<b>{price}</b>\n\n"
            "您已标记 NFT 为已转移。买家确认收到后，交易才会完成。"
        )
    return premiumize_html(
        "✅ <b>Передача подтверждена</b>\n\n"
        f"Предмет: {nft}\n"
        f"Сумма: <b>{price}</b>\n\n"
        "Вы отметили NFT как переданный. Сделка завершится после того, как покупатель подтвердит получение."
    )


def declined_offer_text(
    offer_text: str,
    locale: str,
    nft_link: str | None = None,
    price_override: str | None = None,
) -> str:
    """Текст для продавца после отклонения офера."""
    if temporary_offer_text("") == ".":
        return "."
    nft, price = offer_details(offer_text, locale, nft_link, price_override)
    if locale == "en":
        return (
            "<b>Terms declined</b>\n\n"
            f"Item: {nft}\n"
            f"Amount: <b>{price}</b>\n\n"
            "This request is closed. No transfer or payout was recorded."
        )
    if locale == "zh":
        return (
            "<b>交易条件已拒绝</b>\n\n"
            f"物品：{nft}\n"
            f"价格：<b>{price}</b>\n\n"
            "此请求已关闭。未记录 NFT 转移或付款。"
        )
    return (
        "<b>Условия отклонены</b>\n\n"
        f"Предмет: {nft}\n"
        f"Сумма: <b>{price}</b>\n\n"
        "Запрос закрыт. Передача NFT и выплата не зафиксированы."
    )


@router.message(Command("maintenance"))
async def set_maintenance_mode(message: Message) -> None:
    """Closes both bot profiles to non-admin users until reopened."""
    if message.from_user is None or not is_admin(message.from_user.id):
        return

    arguments = (message.text or "").split(maxsplit=1)
    action = arguments[1].strip().casefold() if len(arguments) > 1 else ""
    if action in {"on", "close", "closed"}:
        SERVICE_SETTINGS_STORE.set_setting(MAINTENANCE_SETTING_KEY, "on")
        response = "Режим тестирования включён. Оба бота доступны только администраторам."
    elif action in {"off", "open"}:
        SERVICE_SETTINGS_STORE.set_setting(MAINTENANCE_SETTING_KEY, "off")
        response = "Режим тестирования выключен. Оба бота снова доступны пользователям."
    elif not action:
        state = "включён" if maintenance_enabled() else "выключен"
        response = (
            f"Режим тестирования сейчас {state}.\n"
            "Используйте <code>/maintenance on</code> или <code>/maintenance off</code>."
        )
    else:
        response = "Используйте <code>/maintenance on</code> или <code>/maintenance off</code>."

    await message.answer(premiumize_html(response), parse_mode="HTML")


@router.message(CommandStart())
async def start(message: Message, bot: Bot) -> None:
    """Бесплатно открывает бота участникам обязательной группы."""
    if message.from_user is None:
        return
    if is_admin(message.from_user.id):
        admin_text = (
            "🛠 <b>Панель владельца</b>\n\nПользователи получают доступ после разовой оплаты 1 TON. "
            "Платёж проверяется автоматически.\n\n"
            "📄 <b>Команды</b>\n• <code>/stats</code> — статистика оферов\n"
            "• <code>/maintenance on|off</code> — закрыть ботов для тестирования или открыть пользователям\n"
            "✏️ <code>/text</code> — настроить текст офера\n"
            "• <code>/subscribe ID ДНИ</code> — выдать подписку на срок\n"
            "• <code>/grant ID</code> — выдать постоянный доступ; <code>/revoke ID</code> — отозвать\n"
            "• <code>/test</code> — открыть демо-превью офера\n"
            "• <code>/test2</code> — показать карточку офера с NFT-превью\n"
            "• Суффикс <code>2</code> — запросить rich-формат; если Telegram его не примет, уйдёт обычный офер\n"
            "• Суффикс <code>3</code> — карточка как в <code>/test2</code>; без Premium вместо эмодзи используются маркеры\n"
            "Форматы <code>2</code> и <code>3</code> доступны всем пользователям с активным доступом\n"
            "• <code>/test3.1</code> — превью карточки без эмодзи\n"
            "• <code>/testemoji title|buyer|nft|price|warning|check|cross|arrow</code> — эмодзи карточки и кнопок\n"
            "• <code>/priceemoji rub|stars|gram|usdt|yen</code> — эмодзи валюты после суммы"
            if PAID_MODE else ADMIN_START_TEXT
        )
        await message.answer(premiumize_html(admin_text), parse_mode="HTML")
        return
    if PAID_MODE:
        if has_paid_access(message.from_user.id):
            expires_at = STORE.access_expiry(message.from_user.id)
            expiry_note = (
                f"Подписка действует до <code>{escape(expires_at)}</code> (UTC).\n\n"
                if expires_at
                else ""
            )
            await message.answer(
                premiumize_html(
                    "✅ <b>Доступ активен</b>\n\n"
                    f"{expiry_note}Подключите бота в настройках Telegram Business и отправляйте "
                    "сообщение <code>main 1 7777</code> (первый NFT за Stars) или "
                    "<code>main 2 7777 gram</code> (второй NFT за Gram). "
                    "Также можно отправить NFT-ссылку с ценой: "
                    "<code>t.me/nft/Example ru 10 gram</code>"
                ),
                parse_mode="HTML",
            )
            return
        pending = STORE.pending_payment_for_user(message.from_user.id)
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Оплатить 1 TON", callback_data="access:pay")
        ]])
        await message.answer(
            premiumize_html("🔐 <b>Доступ к боту</b>\n\nРазовая оплата: <b>1 TON</b>. После подтверждения платежа доступ откроется автоматически."),
            parse_mode="HTML",
            reply_markup=keyboard,
        )
        if pending:
            await message.answer(
                "У вас уже есть активный счёт. Нажмите кнопку выше, чтобы открыть его или создать новый после истечения.",
            )
        return
    if await is_required_group_member(bot, message.from_user.id):
        await message.answer(
            premiumize_html("✅ <b>Доступ открыт бесплатно</b> — вы состоите в обязательной группе.\n\n"
            "📄 <b>Как отправить офер</b>\n"
            "Подключите этого бота в настройках Telegram Business, затем отправьте собеседнику "
            "<code>main 1 7777</code> (первый NFT за Stars) или "
            "<code>main 2 7777 gram</code> (второй NFT за Gram). "
            "Также можно указать NFT-ссылку и цену: "
            "<code>t.me/nft/JesterHat-7417 ru 10 gram</code>\n\n"
        "Поддерживаются GRAM, Stars, RUB, USDT и JPY. Офер появится у собеседника с кнопками "
            "принятия и отклонения; этапы сделки будут записываться в журнал владельца."),
            parse_mode="HTML",
        )
        return
    group_id = STORE.get_setting("required_group_id")
    group_help = (
        "Вступите в группу по кнопке ниже и нажмите «Я вступил(а), проверить»."
        if group_id
        else "Группа ещё не настроена. Владелец должен добавить этого бота в нужную группу."
    )
    await message.answer(
        premiumize_html("🔐 <b>Бесплатный доступ к NFT-офер боту</b>\n\n"
        "Бот помогает отправлять и отслеживать предложения о покупке NFT через Telegram Business.\n\n"
        "🔒 Доступ бесплатный для участников обязательной группы.\n\n"
        f"{group_help}\n\nПосле вступления сможете подключить бота к Telegram Business."),
        parse_mode="HTML",
        reply_markup=access_keyboard(),
    )


@router.callback_query(F.data.startswith("access:"))
async def access_action(callback: CallbackQuery, bot: Bot) -> None:
    """Проверяет обязательное участие в группе."""
    data = (callback.data or "").split(":")
    if data == ["access", "pay"] and PAID_MODE:
        if has_paid_access(callback.from_user.id):
            await callback.answer("Доступ уже активен.", show_alert=True)
            return
        if not XROCKET_API_TOKEN:
            await callback.answer("Оплата временно недоступна. Сообщите владельцу бота.", show_alert=True)
            return
        try:
            async with INVOICE_CREATION_LOCK:
                pending = STORE.pending_payment_for_user(callback.from_user.id)
                if pending:
                    invoice_id, payment_url = str(pending["invoice_id"]), str(pending["payment_url"])
                else:
                    invoice_id, payment_url = await create_xrocket_invoice(
                        callback.from_user.id, callback.from_user.username
                    )
                    STORE.add_access_payment(invoice_id, callback.from_user.id, payment_url)
        except (RuntimeError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            logger.warning("Не удалось создать счёт доступа для %s: %s", callback.from_user.id, exc)
            await callback.answer("Не удалось создать счёт. Попробуйте позже.", show_alert=True)
            return
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                premiumize_html("💎 <b>Счёт на 1 TON готов</b>\n\nОплатите его по кнопке ниже. После подтверждения xRocket бот автоматически откроет доступ."),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="Оплатить 1 TON", url=payment_url)
                ]]),
            )
        return
    if data != ["access", "check"]:
        return
    if await is_required_group_member(bot, callback.from_user.id):
        await callback.answer("Участие подтверждено. Доступ открыт бесплатно!", show_alert=True)
        if callback.message:
            await callback.message.edit_text(
                premiumize_html("✅ <b>Участие подтверждено. Доступ открыт бесплатно.</b>\n\n"
        "🔄 Подключите бота в настройках Telegram Business и отправляйте оферы."),
                parse_mode="HTML",
            )
        return
    await callback.answer("Не вижу вас в обязательной группе. Вступите и попробуйте снова.", show_alert=True)


@router.my_chat_member()
async def remember_required_group(update: ChatMemberUpdated) -> None:
    """Запоминает группу, в которую владелец добавил бота."""
    if update.chat.type not in {"group", "supergroup"}:
        return
    if update.new_chat_member.status in {"member", "administrator"}:
        STORE.set_setting("required_group_id", str(update.chat.id))
        logger.info("Обязательная группа сохранена: %s (%s)", update.chat.title, update.chat.id)


@router.message(Command("setgroup"))
async def set_required_group(message: Message) -> None:
    """Позволяет владельцу явно указать обязательную группу из её чата."""
    if message.from_user is None or not is_admin(message.from_user.id):
        return
    if message.chat.type not in {"group", "supergroup"}:
        await message.answer("Отправьте /setgroup в обязательной группе.")
        return
    STORE.set_setting("required_group_id", str(message.chat.id))
    await message.answer(
        premiumize_html("✅ Эта группа сохранена как обязательная. Участники смогут пользоваться ботом бесплатно.\n"
        "Для надёжной проверки членства выдайте боту права администратора в этой группе.")
    )
    logger.info("Обязательная группа установлена командой владельца: %s (%s)", message.chat.title, message.chat.id)


@router.message(Command("grant"))
@router.message(Command("revoke"))
@router.message(Command("subscribe"))
async def manage_access(message: Message) -> None:
    """Управляет постоянным доступом и платными подписками."""
    if message.from_user is None or not is_admin(message.from_user.id):
        return
    command, _, raw_user_id = (message.text or "").partition(" ")
    command = command.split("@", 1)[0]
    arguments = raw_user_id.split()
    if command == "/subscribe" and not PAID_MODE:
        await message.answer("Подписки доступны только в платном боте.")
        return
    expected_count = 2 if command == "/subscribe" else 1
    if len(arguments) != expected_count:
        await message.answer(
            "Укажите Telegram ID и срок в днях для подписки.\n"
            "Примеры: <code>/subscribe 123456789 30</code> — подписка на 30 дней;\n"
            "<code>/grant 123456789</code> — постоянный доступ;\n"
            "<code>/revoke 123456789</code> — отозвать доступ.",
            parse_mode="HTML",
        )
        return
    try:
        user_id = int(arguments[0])
        if user_id <= 0:
            raise ValueError
        duration_days = None
        if command == "/subscribe":
            duration_days = int(arguments[1])
            if not 1 <= duration_days <= 3650:
                raise ValueError
    except ValueError:
        await message.answer(
            "ID должен быть положительным числом, срок подписки — от 1 до 3650 дней.",
        )
        return

    if command in {"/grant", "/subscribe"}:
        expires_at = STORE.grant_access(user_id, duration_days=duration_days)
        if expires_at:
            confirmation = (
                f"✅ <b>Подписка выдана</b>\n\nПользователь: <code>{user_id}</code>\n"
                f"Срок: <b>{duration_days} дн.</b>\nДействует до: <code>{expires_at}</code> (UTC)."
            )
            notice = (
                f"✅ <b>Вам выдан доступ к платному боту на {duration_days} дн.</b>\n\n"
                f"Подписка действует до <code>{expires_at}</code> (UTC). Подключите бота в Telegram Business "
                "и отправляйте собеседнику ссылку на NFT, язык и цену."
            )
        else:
            confirmation = f"✅ <b>Постоянный доступ открыт</b>\n\nПользователь: <code>{user_id}</code>"
            notice = (
                "✅ <b>Вам открыт постоянный доступ к платному боту.</b>\n\n"
                "Подключите бота в Telegram Business и отправляйте собеседнику ссылку на NFT, язык и цену."
            )
        await message.answer(
            premiumize_html(confirmation),
            parse_mode="HTML",
        )
        try:
            await message.bot.send_message(
                user_id,
                premiumize_html(notice),
                parse_mode="HTML",
            )
        except TelegramAPIError:
            logger.info("Пользователю %s не удалось отправить уведомление об активации", user_id)
    else:
        STORE.revoke_access(user_id)
        await message.answer(
            f"Доступ отозван. Пользователь: <code>{user_id}</code>",
            parse_mode="HTML",
        )


@router.message(Command("stats"))
async def stats(message: Message) -> None:
    if message.from_user is None or not is_admin(message.from_user.id):
        return
    active, statuses = STORE.statistics()
    lines = [
        "📊 <b>Статистика бота</b>",
        "",
        f"Пользователи с доступом: <b>{active}</b>",
        "",
        "🔄 <b>Сделки по статусам</b>",
    ]
    for status, title in OFFER_STATUS_RU.items():
        lines.append(f"• {title}: <b>{statuses.get(status, 0)}</b>")
    await message.answer(premiumize_html("\n".join(lines)), parse_mode="HTML")


TEST_PREVIEW_NFT_URL = "https://t.me/nft/IceCream-144732"
TEST_PREVIEW_NFT_LINK = "t.me/nft/IceCream-144732"
TEST_PREVIEW_DURATION_SECONDS = 15 * 60
TEST_PREVIEW_STAGES = {
    "new": ("📝 Ожидает", ""),
    "accepted": ("✅ Принято", "Передайте NFT."),
    "transferred": ("🔄 Передано", "Ожидается подтверждение."),
    "completed": ("✅ Получено", ""),
    "declined": ("🔒 Закрыто", ""),
}


def test_preview_keyboard(stage: str, expires_at: int) -> InlineKeyboardMarkup:
    """Demo actions deliberately edit only the preview message."""
    def callback_data(next_stage: str) -> str:
        return f"test:preview:{next_stage}:{expires_at}"

    if stage == "new":
        rows = [[
            InlineKeyboardButton(
                text="Принять", callback_data=callback_data("accepted")
            ),
            InlineKeyboardButton(
                text="Закрыть", callback_data=callback_data("declined")
            ),
        ]]
    elif stage == "accepted":
        rows = [[InlineKeyboardButton(
            text="Передано", callback_data=callback_data("transferred")
        )]]
    elif stage == "transferred":
        rows = [[InlineKeyboardButton(
            text="Получено", callback_data=callback_data("completed")
        )]]
    else:
        rows = [[InlineKeyboardButton(
            text="Повторить", callback_data=callback_data("new")
        )]]

    if stage not in {"new", "completed", "declined"}:
        rows.append([InlineKeyboardButton(
            text="Сбросить", callback_data=callback_data("new")
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def test_preview_html(stage: str, expires_at: int) -> str:
    """Rich offer card used by /test and edited in place as demo buttons are pressed."""
    used_preview_emojis: set[str] = set()
    title_emoji = preview_emoji_markup("title", "🎁", used_preview_emojis)
    buyer_emoji = preview_emoji_markup("buyer", "📝", used_preview_emojis)
    nft_emoji = preview_emoji_markup("nft", "🎁", used_preview_emojis)
    price_markup = premiumize_price("10 GRAM")
    status, explanation = TEST_PREVIEW_STAGES[stage]

    return (
        f"<h1>{title_emoji} NFT</h1>"
        "<table>"
        f"<tr><td>{buyer_emoji} От</td><td>Алексей Смирнов · <code>@alex_nft</code></td></tr>"
        f"<tr><td>{nft_emoji} NFT</td><td><a href=\"{TEST_PREVIEW_NFT_URL}\">{TEST_PREVIEW_NFT_LINK}</a></td></tr>"
        f"<tr><td>Цена</td><td><b>{price_markup}</b></td></tr>"
        f"<tr><td>📊 Статус</td><td><b>{status}</b></td></tr></table>"
        "<tg-button-row align=\"center\">"
        f"<tg-button type=\"url\" url=\"{TEST_PREVIEW_NFT_URL}\">Открыть</tg-button>"
        f"<tg-button type=\"copy_text\" text=\"{TEST_PREVIEW_NFT_URL}\">Ссылка</tg-button>"
        "</tg-button-row>"
        + (f"<p><b>{explanation}</b></p>" if explanation else "")
    )


async def send_test_rich_preview(
    bot: Bot, chat_id: int, stage: str = "new"
) -> Message:
    """Send a rich offer card, retrying without icons if Telegram rejects them."""
    expires_at = int(datetime.now(UTC).timestamp()) + TEST_PREVIEW_DURATION_SECONDS
    html = test_preview_html(stage, expires_at)
    try:
        return await bot.send_rich_message(
            chat_id=chat_id,
            rich_message=InputRichMessage(html=premiumize_html(html)),
            reply_markup=test_preview_keyboard(stage, expires_at),
        )
    except TelegramAPIError as exc:
        if not is_custom_emoji_error(exc):
            raise
        logger.warning("Telegram отклонил Premium Emoji в /test; повторяю без эмодзи: %s", exc)
        return await bot.send_rich_message(
            chat_id=chat_id,
            rich_message=InputRichMessage(html=remove_custom_emoji_markup(premiumize_html(html))),
            reply_markup=test_preview_keyboard(stage, expires_at),
        )


async def edit_test_rich_preview(
    bot: Bot, chat_id: int, message_id: int, stage: str, expires_at: int
) -> None:
    """Edit the same post with Bot API rich_message support, preserving its action keyboard."""
    html = test_preview_html(stage, expires_at)
    kwargs = {
        "chat_id": chat_id,
        "message_id": message_id,
        "reply_markup": test_preview_keyboard(stage, expires_at),
    }
    try:
        await bot.edit_message_text(
            rich_message=InputRichMessage(html=premiumize_html(html)), **kwargs
        )
    except TelegramAPIError as exc:
        if "MESSAGE IS NOT MODIFIED" in str(exc).upper():
            return
        if not is_custom_emoji_error(exc):
            raise
        logger.warning("Telegram отклонил Premium Emoji при редактировании /test: %s", exc)
        try:
            await bot.edit_message_text(
                rich_message=InputRichMessage(
                    html=remove_custom_emoji_markup(premiumize_html(html))
                ),
                **kwargs,
            )
        except TelegramAPIError as fallback_exc:
            if "MESSAGE IS NOT MODIFIED" not in str(fallback_exc).upper():
                raise


@router.message(Command("test"))
async def rich_offer_preview(message: Message, bot: Bot) -> None:
    """Send an admin-only NFT offer preview with rich formatting and editable demo stages."""
    if message.from_user is None or not can_use_test_preview(message.from_user.id):
        return

    try:
        await send_test_rich_preview(bot, message.from_user.id)
    except TelegramAPIError as exc:
        logger.warning("Не удалось отправить rich preview администратору %s: %s", message.from_user.id, exc)
        try:
            await bot.send_message(
                message.from_user.id,
                "Не удалось отправить rich-превью. Откройте личный чат с ботом и нажмите /start.",
            )
        except TelegramAPIError:
            await message.answer("Не получилось отправить превью в личку. Сначала откройте бота и нажмите /start.")


TEST2_NFT_URL = TEST_PREVIEW_NFT_URL


SCREENSHOT_OFFER_COPY = {
    "ru": {
        "title": "Офер на NFT",
        "sender": "Отправитель",
        "nft": "NFT",
        "price": "Цена",
        "note": "Покупатель предлагает указанную сумму за этот NFT. Проверьте ссылку и цену перед принятием.",
        "open": "открыть NFT",
    },
    "en": {
        "title": "NFT offer",
        "sender": "Sender",
        "nft": "NFT",
        "price": "Price",
        "note": "The buyer is offering the stated amount for this NFT. Check the link and price before accepting.",
        "open": "open NFT",
    },
    "zh": {
        "title": "NFT 报价",
        "sender": "发送者",
        "nft": "NFT",
        "price": "价格",
        "note": "买家以所示金额购买此 NFT。接受前请检查链接和价格。",
        "open": "打开 NFT",
    },
}


def screenshot_offer_html(
    buyer_label: str,
    nft_url: str,
    price: str,
    locale: str = "ru",
    *,
    use_premium_emoji: bool = True,
) -> str:
    """Builds the screenshot-style offer layout without implying account verification."""
    copy = SCREENSHOT_OFFER_COPY.get(locale, SCREENSHOT_OFFER_COPY["ru"])
    safe_buyer = escape(buyer_label)
    safe_url = escape(nft_url, quote=True)
    if use_premium_emoji:
        used_emojis: set[str] = set()
        title_icon = preview_emoji_markup("title", "📄", used_emojis)
        buyer_icon = preview_emoji_markup("buyer", "📝", used_emojis)
        nft_icon = preview_emoji_markup("nft", "📊", used_emojis)
        price_icon = preview_emoji_markup("price", "🔄", used_emojis)
        prefix = ""
        shown_price = premiumize_price(price)
    else:
        title_icon = buyer_icon = nft_icon = price_icon = ""
        prefix = "• "
        shown_price = plain_price(price, locale)

    rendered = (
        f"{title_icon + ' ' if title_icon else prefix}<b>{copy['title']}</b>\n\n"
        f"{buyer_icon + ' ' if buyer_icon else prefix}{copy['sender']}: {safe_buyer}\n"
        f"{nft_icon + ' ' if nft_icon else prefix}{copy['nft']}: "
        f"<a href=\"{safe_url}\">{copy['open']}</a>\n"
        f"{price_icon + ' ' if price_icon else prefix}{copy['price']}: <b>{shown_price}</b>\n\n"
        f"{copy['note']}"
    )
    rendered = premiumize_html(rendered)
    return rendered if use_premium_emoji else remove_custom_emoji_markup(rendered)


def test2_offer_html() -> str:
    """Builds a demo screenshot-style card with inert buttons and sample data."""
    return screenshot_offer_html(
        "@example_buyer",
        TEST2_NFT_URL,
        "100 GRAM",
        use_premium_emoji=True,
    )


def test2_offer_keyboard(*, include_emoji_icons: bool = True) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="Принять",
            callback_data="test2:accept",
            icon_custom_emoji_id=(preview_button_emoji_id("check") if include_emoji_icons else None),
        ),
        InlineKeyboardButton(
            text="Отклонить",
            callback_data="test2:decline",
            icon_custom_emoji_id=(preview_button_emoji_id("cross") if include_emoji_icons else None),
        ),
    ]])


@router.message(Command("test2"))
async def screenshot_style_offer_preview(message: Message, bot: Bot) -> None:
    """Sends a screenshot-style NFT offer card with inert demo buttons."""
    if message.from_user is None or not is_admin(message.from_user.id):
        return

    preview_text = test2_offer_html()
    preview_options = LinkPreviewOptions(
        is_disabled=False,
        url=TEST2_NFT_URL,
        prefer_large_media=True,
        show_above_text=True,
    )
    try:
        await bot.send_message(
            message.from_user.id,
            preview_text,
            parse_mode="HTML",
            reply_markup=test2_offer_keyboard(),
            link_preview_options=preview_options,
        )
    except TelegramBadRequest as exc:
        logger.warning("Telegram не принял значки кнопок /test2, повторяю без них: %s", exc)
        try:
            await bot.send_message(
                message.from_user.id,
                preview_text,
                parse_mode="HTML",
                reply_markup=test2_offer_keyboard(include_emoji_icons=False),
                link_preview_options=preview_options,
            )
        except TelegramBadRequest as fallback_exc:
            if not is_custom_emoji_error(fallback_exc):
                raise
            await bot.send_message(
                message.from_user.id,
                remove_custom_emoji_markup(preview_text),
                parse_mode="HTML",
                reply_markup=test2_offer_keyboard(include_emoji_icons=False),
                link_preview_options=preview_options,
            )
    except TelegramAPIError as exc:
        logger.warning("Не удалось отправить /test2 администратору %s: %s", message.from_user.id, exc)
        try:
            await bot.send_message(
                message.from_user.id,
                "Не удалось открыть превью. Откройте личный чат с ботом и нажмите /start.",
            )
        except TelegramAPIError:
            await message.answer("Сначала откройте бота и нажмите /start.")


@router.callback_query(F.data.startswith("test2:"))
async def screenshot_style_preview_button(callback: CallbackQuery) -> None:
    """Demo-only buttons acknowledge the tap and never touch stored offers."""
    if not is_admin(callback.from_user.id):
        await callback.answer("Это тестовая кнопка.", show_alert=True)
        return
    await callback.answer("Это только превью — реальная сделка не изменена.", show_alert=True)


def nonpremium_preview_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Принять", callback_data="test3.1:accept"),
        InlineKeyboardButton(text="Отклонить", callback_data="test3.1:decline"),
    ]])


@router.message(Command("test3.1"))
async def nonpremium_offer_preview(message: Message, bot: Bot) -> None:
    """Shows the offer layout used when the connected business owner lacks Premium."""
    if message.from_user is None or not is_admin(message.from_user.id):
        return

    preview_text = screenshot_offer_html(
        "@example_buyer",
        TEST2_NFT_URL,
        "100 GRAM",
        use_premium_emoji=False,
    )
    try:
        await bot.send_message(
            message.from_user.id,
            preview_text,
            parse_mode="HTML",
            reply_markup=nonpremium_preview_keyboard(),
            link_preview_options=LinkPreviewOptions(
                is_disabled=False,
                url=TEST2_NFT_URL,
                prefer_large_media=True,
                show_above_text=True,
            ),
        )
    except TelegramAPIError as exc:
        logger.warning("Не удалось отправить /test3.1 администратору %s: %s", message.from_user.id, exc)
        try:
            await message.answer("Не удалось открыть превью. Откройте личный чат с ботом и нажмите /start.")
        except TelegramAPIError:
            pass


@router.callback_query(F.data.startswith("test3.1:"))
async def nonpremium_preview_button(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Это тестовая кнопка.", show_alert=True)
        return
    await callback.answer("Это только превью — реальная сделка не изменена.", show_alert=True)


@router.callback_query(F.data.startswith("test:preview"))
async def rich_offer_preview_button(callback: CallbackQuery, bot: Bot) -> None:
    """Safely demonstrate accepted, transfer, and completion states by editing one rich post."""
    if not can_use_test_preview(callback.from_user.id):
        await callback.answer("Это тестовая кнопка.", show_alert=True)
        return
    if callback.data == "test:preview":
        await callback.answer("Это только превью — реальная сделка не изменена.", show_alert=True)
        return

    message = callback.message
    if message is None or message.chat.type != "private" or message.chat.id != callback.from_user.id:
        await callback.answer("Демо можно менять только в личном чате с ботом.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 4 or parts[:2] != ["test", "preview"] or not parts[3].isdigit():
        await callback.answer("Некорректная кнопка демо.", show_alert=True)
        return
    stage = parts[2]
    expires_at = int(parts[3])
    if stage not in TEST_PREVIEW_STAGES:
        await callback.answer("Неизвестный этап демо.", show_alert=True)
        return
    try:
        await edit_test_rich_preview(bot, message.chat.id, message.message_id, stage, expires_at)
    except TelegramAPIError as exc:
        logger.warning("Не удалось отредактировать rich preview /test у %s: %s", message.chat.id, exc)
        await callback.answer("Telegram не смог обновить превью. Попробуйте ещё раз.", show_alert=True)
        return
    await callback.answer("Превью обновлено; данные сделки не затронуты.")


@router.callback_query(F.data.startswith("gift:"))
async def disabled_gift_transfer(callback: CallbackQuery) -> None:
    """Rejects stale gift transfer buttons left in existing chats."""
    await callback.answer("Передача подарков отключена.", show_alert=True)
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)


@router.message(Command("priceemoji"))
async def set_price_emoji(message: Message) -> None:
    """Saves an admin-selected Premium emoji for one price currency."""
    if message.from_user is None or not can_configure_emoji(message.from_user.id):
        return
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2:
        await message.answer(
            "Ответьте командой <code>/priceemoji yen</code> на сообщение с одним премиум-эмодзи.\n"
            "Поддерживаются: <code>rub</code>, <code>stars</code>, <code>gram</code>, <code>usdt</code>, <code>yen</code>.",
            parse_mode="HTML",
        )
        return
    currency = args[1].split()[0].casefold()
    if currency == "jpy":
        currency = "yen"
    if currency not in PRICE_CURRENCIES:
        await message.answer("Укажите валюту: rub, stars, gram, usdt или yen.")
        return
    source = message.reply_to_message
    if source is None:
        await message.answer("Ответьте этой командой на сообщение, в котором отправлен нужный премиум-эмодзи.")
        return
    custom_entities = [entity for entity in (source.entities or source.caption_entities or [])
                       if entity.type == "custom_emoji" and entity.custom_emoji_id]
    if len(custom_entities) != 1:
        await message.answer("В исходном сообщении должен быть ровно один премиум-эмодзи.")
        return
    entity = custom_entities[0]
    alt = custom_emoji_alt_from_message(source, entity)
    if not alt:
        await message.answer("Не удалось прочитать эмодзи. Отправьте его отдельным сообщением и повторите.")
        return
    EMOJI_SETTINGS_STORE.set_setting(f"price_emoji:{currency}", f"{entity.custom_emoji_id}|{alt}")
    await message.answer(
        f"Сохранён премиум-эмодзи для <b>{PRICE_CURRENCIES[currency]}</b>: "
        f'<tg-emoji emoji-id="{escape(str(entity.custom_emoji_id), quote=True)}">{escape(alt)}</tg-emoji>',
        parse_mode="HTML",
    )


@router.message(Command("testemoji"))
async def set_test_preview_emoji(message: Message) -> None:
    """Lets the admin save Premium emoji IDs for the card and inline button icons."""
    if message.from_user is None or not can_configure_emoji(message.from_user.id):
        return
    args = (message.text or "").split(maxsplit=1)
    key = args[1].strip().casefold() if len(args) > 1 else ""
    if key not in {"title", "buyer", "nft", "price", "warning", "check", "cross", "arrow"}:
        await message.answer(
            "Ответьте на сообщение с одним премиум-эмодзи командой:\n"
            "<code>/testemoji title</code> — заголовок; <code>/testemoji buyer</code> — отправитель;\n"
            "<code>/testemoji nft</code> — NFT; <code>/testemoji price</code> — подпись цены;\n"
            "<code>/testemoji warning</code> — статус ожидания; <code>/testemoji check</code> — принятие и получение;\n"
            "<code>/testemoji arrow</code> — статус передачи; <code>/testemoji cross</code> — отказ и кнопка закрытия.\n"
            "Для эмодзи после суммы используйте <code>/priceemoji gram</code> или другую валюту.\n"
            "Настройки сохраняются для обоих ботов и используются, когда отправитель офера имеет Premium.",
            parse_mode="HTML",
        )
        return
    source = message.reply_to_message
    if source is None:
        await message.answer("Ответьте командой на сообщение, где отправлен один премиум-эмодзи.")
        return
    entities = [entity for entity in (source.entities or source.caption_entities or [])
                if entity.type == "custom_emoji" and entity.custom_emoji_id]
    if len(entities) != 1:
        await message.answer("В исходном сообщении должен быть ровно один премиум-эмодзи.")
        return
    entity = entities[0]
    alt = custom_emoji_alt_from_message(source, entity)
    if not alt:
        await message.answer("Не удалось прочитать эмодзи. Отправьте его отдельным сообщением и повторите.")
        return
    EMOJI_SETTINGS_STORE.set_setting(f"preview_emoji:{key}", f"{entity.custom_emoji_id}|{alt}")
    await message.answer(
        f"✅ Сохранён премиум-эмодзи для превью (<code>{key}</code>): "
        f'<tg-emoji emoji-id="{escape(str(entity.custom_emoji_id), quote=True)}">{escape(alt)}</tg-emoji>',
        parse_mode="HTML",
    )


@router.message(Command("text"))
async def set_offer_text(message: Message) -> None:
    """Сохраняет шаблон оффера; команда доступна только администратору."""
    if message.from_user is None or not is_admin(message.from_user.id):
        return

    _, _, template = (message.text or "").partition(" ")
    template = template.strip()
    locale = "ru"
    possible_locale, separator, localized_template = template.partition(" ")
    if possible_locale.lower() in LOCALES and separator:
        locale = possible_locale.lower()
        template = localized_template.strip()
    if not template:
        await message.answer(
            "📝 <b>Шаблон сообщения об офере</b>\n\n"
            "Отправьте команду с новым текстом, указав язык после команды:\n"
            "<code>/text ru {user} предлагает {price} за NFT: {link}</code>\n"
            "<code>/text en {user} offers {price} for this NFT: {link}</code>\n\n"
            "<code>/text zh {user} 报价 {price} 购买这个 NFT：{link}</code>\n\n"
            "В шаблоне обязательно оставьте все три поля: <code>{user}</code> — покупатель, "
            "<code>{link}</code> — ссылка на NFT, <code>{price}</code> — цена. "
            "Поддерживается HTML-разметка Telegram.",
            parse_mode="HTML",
        )
        return
    if len(template) > 4096:
        await message.answer(
            "Шаблон не сохранён: его длина превышает лимит Telegram.\n"
            "Сократите текст до <code>4096</code> символов.",
            parse_mode="HTML",
        )
        return
    missing = [
        field for field in ("{link}", "{price}") if field not in template
    ]
    if "{user}" not in template and "{username}" not in template:
        missing.append("{user} или {username}")
    if missing:
        await message.answer(
            "Шаблон не сохранён: добавьте поля "
            + ", ".join(f"<code>{escape(field)}</code>" for field in missing)
            + ".",
            parse_mode="HTML",
        )
        return

    save_offer_template(template, locale)
    await message.answer(
        f"✅ <b>Шаблон сохранён</b>\n\nЯзык шаблона: <code>{locale.upper()}</code>.",
        parse_mode="HTML",
    )


@router.business_message(F.chat.type == "private")
async def send_offer(message: Message, bot: Bot) -> None:
    """Send an offer from an NFT link or a numbered gift on the chat partner's profile."""
    connection_id = message.business_connection_id
    original_text = (message.text or "").strip()
    is_main_offer = MAIN_OFFER_PREFIX_RE.match(original_text) is not None
    text, offer_variant = (
        (original_text, 1) if is_main_offer else split_offer_variant(original_text)
    )
    if not is_main_offer and NFT_LINK_RE.search(text) is None:
        return
    if not connection_id:
        if message.from_user:
            await notify_offer_sender(
                bot, message.from_user.id,
                "⚠️ <b>Не удалось обработать офер.</b>\nУ сообщения отсутствует активное подключение Telegram Business. Проверьте подключение бота и отправьте офер ещё раз.",
            )
        logger.info("Офер пропущен: нет business_connection_id")
        return

    try:
        connection = await bot.get_business_connection(connection_id)
    except TelegramAPIError as exc:
        logger.warning("Не удалось получить Business Connection: %s", exc)
        if message.from_user:
            await notify_offer_sender(
                bot, message.from_user.id,
                "⚠️ <b>Не удалось обработать офер.</b> Возникла ошибка при проверке подключения Telegram Business. Попробуйте ещё раз позже.",
            )
        return

    if (
        not connection.is_enabled
        or message.from_user is None
        or message.from_user.id != connection.user.id
        or message.chat.id == connection.user.id
    ):
        logger.info("Офер пропущен: сообщение не от владельца business-аккаунта")
        return

    rich_offer_requested = offer_variant == 2
    screenshot_offer_requested = offer_variant == 3
    lacks_access = (
        not has_paid_access(message.from_user.id) if PAID_MODE
        else not await is_required_group_member(bot, message.from_user.id)
    )
    has_offer_access = message.from_user.id in STANDARD_OFFER_USER_IDS
    if not is_admin(message.from_user.id) and lacks_access and not has_offer_access:
        access_message = (
            "Откройте /start в платном боте и оплатите 1 TON, чтобы активировать доступ."
            if PAID_MODE else
            "Вступите в обязательную группу, затем откройте чат с ботом и нажмите «Я вступил(а), проверить» в /start."
        )
        await notify_offer_sender(
            bot,
            message.from_user.id,
            "🔒 <b>Доступ не активен</b>\n\n"
            f"{access_message}",
        )
        return

    if is_main_offer:
        parsed = parse_main_offer(original_text)
        if parsed is None:
            await notify_offer_sender(
                bot, message.from_user.id,
                "⚠️ Формат: <code>main 1 7777</code> — первый NFT за Stars; "
                "<code>main 2 7777 gram</code> — второй NFT за Gram.",
            )
            return
        position, amount, currency = parsed
        try:
            nft_link = await profile_nft_link(bot, message.chat.id, position)
        except TelegramBadRequest as exc:
            logger.warning("Не удалось получить подарки пользователя %s: %s", message.chat.id, exc)
            if "USER NOT FOUND" in str(exc).upper() or "CHAT NOT FOUND" in str(exc).upper():
                notice = (
                    "⚠️ Telegram пока не открывает боту подарки этого собеседника. "
                    "Попросите его открыть этого бота и нажать /start, затем повторите команду. "
                    "Или отправьте офер по NFT-ссылке."
                )
            else:
                notice = (
                    "⚠️ Telegram не дал получить подарки из профиля собеседника. "
                    "Попробуйте позже или отправьте офер по NFT-ссылке."
                )
            await notify_offer_sender(bot, message.from_user.id, notice)
            return
        except TelegramAPIError as exc:
            logger.warning("Не удалось получить подарки пользователя %s: %s", message.chat.id, exc)
            await notify_offer_sender(
                bot, message.from_user.id,
                "⚠️ Не удалось получить подарки из профиля собеседника. "
                "Проверьте доступность его подарков или отправьте офер по NFT-ссылке.",
            )
            return
        if nft_link is None:
            await notify_offer_sender(
                bot, message.from_user.id,
                f"⚠️ У собеседника нет уникального подарка под номером {position}. "
                "Проверьте номер или отправьте NFT-ссылку напрямую.",
            )
            return
        text = f"{nft_link} ru {amount} {currency}"

    # Берём пользователя именно из исходящего сообщения: это покупатель,
    # который отправил офер, а не получатель или участник callback-запроса.
    locale = offer_locale(text)
    use_premium_emoji = bool(message.from_user.is_premium) or (offer_variant == 1 and locale == "ru")
    # Suffix 3 is the dynamic /test2 screenshot-style template. Keep it on
    # sendMessage so it cannot silently switch to the separate rich card.
    use_rich_format = rich_offer_requested
    offer_text = render_offer_template(
        text,
        message.from_user.username,
        message.from_user.full_name,
        message.from_user.id,
        locale,
        use_premium_emoji=use_premium_emoji,
        template_override=(DEFAULT_OFFER_TEXTS[locale] if screenshot_offer_requested else None),
    )
    if offer_text is None:
        hint = (
            "⚠️ <b>Add the offer price</b>\n\n"
            "Send the NFT link, language and amount with currency at the end.\n"
            "Example: <code>t.me/nft/Example en 10 rub</code>\n\n"
            "Accepted currencies: GRAM, Stars, RUB, USDT and JPY."
            if locale == "en"
            else "⚠️ <b>请填写报价</b>\n\n"
            "请发送 NFT 链接、语言代码和金额及货币。\n"
            "示例：<code>t.me/nft/Example zh 10 yen</code>\n\n"
            "支持 GRAM、Stars、RUB、USDT 和 JPY。"
            if locale == "zh"
            else "⚠️ <b>Укажите цену офера</b>\n\n"
            "Отправьте ссылку на NFT, язык и сумму с валютой в конце сообщения.\n"
            "Пример: <code>t.me/nft/JesterHat-7417 ru 10 gram</code>\n\n"
            "Поддерживаются GRAM, Stars, RUB, USDT и JPY."
        )
        await notify_offer_sender(bot, message.from_user.id, hint)
        return

    link_match = NFT_LINK_RE.search(text)
    price = format_price(text)
    # Значения не могут быть пустыми: это уже проверено render_offer_template.
    assert link_match is not None and price is not None
    nft_link = link_match.group(0).rstrip(".,;:!?)]}»")
    if not nft_link.startswith(("https://", "http://")):
        nft_link = f"https://{nft_link}"
    buyer_label = user_label(
        message.from_user.username, message.from_user.full_name, message.from_user.id
    )
    if screenshot_offer_requested:
        offer_text = screenshot_offer_html(
            buyer_label,
            nft_link,
            price,
            locale,
            use_premium_emoji=use_premium_emoji,
        )
    seller_name = (
        getattr(message.chat, "full_name", None)
        or getattr(message.chat, "title", None)
        or str(message.chat.id)
    )
    try:
        offer = STORE.create_offer(
            buyer_id=message.from_user.id,
            buyer_label=buyer_label,
            seller_id=message.chat.id,
            seller_label=user_label(getattr(message.chat, "username", None), seller_name, message.chat.id),
            nft_link=nft_link,
            price=price,
            locale=locale,
        )
    except Exception:
        logger.exception("Не удалось сохранить офер пользователя %s", message.from_user.id)
        await notify_offer_sender(
            bot,
            message.from_user.id,
            "⚠️ <b>Не удалось обработать офер.</b> Возникла внутренняя ошибка. Попробуйте ещё раз позже.",
        )
        return

    try:
        sent_message, rich_offer_sent = await send_business_offer(
            bot,
            message.chat.id,
            connection_id,
            offer_text,
            locale,
            rich_offer=offer if use_rich_format else None,
            use_premium_emoji=use_premium_emoji,
            screenshot_style=screenshot_offer_requested,
        )
        STORE.bind_offer_message(
            offer.id, message.chat.id, sent_message.message_id, connection_id,
            rich_mode=rich_offer_sent,
        )
        if use_rich_format and not rich_offer_sent:
            await notify_offer_sender(
                bot,
                message.from_user.id,
                "Telegram Business не принял новый формат, поэтому отправлен обычный офер.",
            )
        stored_offer = STORE.get_offer(offer.id)
        if stored_offer:
            await sync_admin_offer(bot, stored_offer)
        await delete_processed_offer_command(
            bot,
            connection_id,
            message,
            message.from_user.id,
        )
    except TelegramAPIError as exc:
        send_method = (
            "sendRichMessage → sendMessage fallback"
            if use_rich_format else "sendMessage"
        )
        logger.warning(
            "Не удалось отправить офер (offer_id=%s, variant=%s, method=%s, owner_id=%s, chat_id=%s): %s",
            offer.id,
            offer_variant,
            send_method,
            message.from_user.id,
            message.chat.id,
            exc,
        )
        stored_offer = STORE.set_offer_status(offer.id, "delivery_failed", expected_status="sent")
        if stored_offer:
            await sync_admin_offer(bot, stored_offer)
        error_text = str(exc).upper()
        if "PEER_FLOOD" in error_text:
            failure_notice = (
                "⚠️ <b>Telegram временно ограничил отправку через подключённый аккаунт.</b> "
                "Этот офер не доставлен, автоматической повторной отправки нет. "
                "Проверьте статус аккаунта через <a href=\"https://t.me/SpamBot\">@SpamBot</a>; "
                "если ограничение ошибочное, отправьте апелляцию. После снятия ограничения бот сможет "
                "снова отправлять оферы. Замена текста сама по себе ограничение не снимает."
            )
        elif "BUSINESS_PEER_INVALID" in error_text or "BUSINESS_PEER_USAGE_MISSING" in error_text:
            failure_notice = (
                "⚠️ <b>Telegram не разрешил отправить офер в этот чат через Business.</b> "
                "Обычно адресат должен написать владельцу Business-аккаунта в последние 24 часа; "
                "также проверьте, что этот чат разрешён в настройках подключения бота. "
                "Попросите адресата написать владельцу и отправьте офер ещё раз."
            )
        else:
            failure_notice = (
                "⚠️ <b>Не удалось доставить офер получателю.</b> Ошибка сохранена; проверьте подключение "
                "Telegram Business и попробуйте отправить офер повторно."
            )
            error_detail = str(exc).strip()
            if error_detail:
                failure_notice += f"\n\nОтвет Telegram: <code>{escape(error_detail[:300])}</code>"
        await notify_offer_sender(
            bot,
            message.from_user.id,
            failure_notice,
        )
    except Exception:
        logger.exception("Внутренняя ошибка при обработке офера #%s", offer.id)
        await notify_offer_sender(
            bot,
            message.from_user.id,
            "⚠️ <b>Не удалось завершить обработку офера.</b> Попробуйте ещё раз позже.",
        )


async def answer_offer_callback(callback: CallbackQuery, text: str | None = None, **kwargs) -> None:
    """Old queued button presses must not fail after the state change was saved."""
    try:
        await callback.answer(text, **kwargs)
    except TelegramBadRequest as exc:
        if "QUERY IS TOO OLD" not in str(exc).upper():
            raise
        logger.info("Истёк callback офера %s", callback.id)


@router.callback_query(F.data.startswith("offer:"))
async def decide_offer(callback: CallbackQuery, bot: Bot) -> None:
    """Serialize actions on the same offer before checking and changing its status."""
    offer_id: int | None = None
    parts = (callback.data or "").split(":")
    if len(parts) >= 3 and parts[1] == "received" and parts[2].isdigit():
        try:
            offer_id = int(parts[2])
        except ValueError:
            pass
    elif callback.message is not None:
        offer = STORE.get_offer_by_message(
            callback.message.chat.id, callback.message.message_id
        )
        offer_id = offer.id if offer else None
    if offer_id is None:
        await _decide_offer(callback, bot)
        return
    lock = OFFER_ACTION_LOCKS.setdefault(offer_id, asyncio.Lock())
    async with lock:
        await _decide_offer(callback, bot)


async def _decide_offer(callback: CallbackQuery, bot: Bot) -> None:
    """Позволяет собеседнику принять или отклонить оффер один раз."""
    message = callback.message
    if message is None:
        await answer_offer_callback(callback, "Не удалось найти сообщение офера.", show_alert=True)
        return

    _, action, *locale_parts = (callback.data or "").split(":")
    if action == "received":
        if message.chat.type != "private" or len(locale_parts) != 2:
            return
        try:
            offer_id = int(locale_parts[0])
        except ValueError:
            await answer_offer_callback(callback, "Некорректный номер сделки.", show_alert=True)
            return
        offer = STORE.get_offer(offer_id)
        if offer is None or callback.from_user.id != offer.buyer_id:
            await answer_offer_callback(callback, "Подтвердить получение может только покупатель.", show_alert=True)
            return
        if offer.status != "transfer_waiting_buyer":
            await answer_offer_callback(callback, "Эта сделка уже обработана или ещё не ждёт подтверждения.", show_alert=True)
            return
        updated_offer = STORE.set_offer_status(
            offer.id, "completed", expected_status="transfer_waiting_buyer"
        )
        if updated_offer is None:
            await answer_offer_callback(callback, "Сделка уже обработана или не ожидает подтверждения.", show_alert=True)
            return
        await answer_offer_callback(callback, "Получение подтверждено.")
        locale = locale_parts[1] if locale_parts[1] in LOCALES else "ru"
        receipt_text = premiumize_html("✅ <b>Получение NFT подтверждено.</b> Администратор получил уведомление; расчёт будет выполнен отдельно. 📄")
        if locale == "en":
            receipt_text = premiumize_html("✅ <b>NFT receipt confirmed.</b> The administrator was notified; settlement will be handled separately. 📄")
        elif locale == "zh":
            receipt_text = premiumize_html("✅ <b>NFT 收取已确认。</b>管理员已收到通知；结算将另行处理。📄")
        try:
            await edit_html_message(
                bot,
                message.chat.id,
                message.message_id,
                temporary_offer_text(receipt_text),
                reply_markup=None,
            )
        except TelegramAPIError as exc:
            logger.warning(
                "Не удалось обновить личное сообщение покупателя по оферу #%s: %s",
                updated_offer.id,
                exc,
            )
        if (
            updated_offer.chat_id is not None
            and updated_offer.message_id is not None
            and updated_offer.business_connection_id
        ):
            try:
                # Keep the final receipt status in the original Business chat so
                # both the buyer and seller can see that the deal was confirmed.
                await edit_business_offer(
                    bot,
                    updated_offer.chat_id,
                    updated_offer.message_id,
                    updated_offer.business_connection_id,
                    completed_business_offer_text(updated_offer),
                    None,
                    rich_html=(
                        rich_business_offer_html(updated_offer, "completed")
                        if updated_offer.rich_mode else None
                    ),
                )
            except TelegramAPIError as exc:
                logger.warning(
                    "Не удалось показать подтверждение получения в чате сделки #%s: %s",
                    updated_offer.id,
                    exc,
                )
        await sync_admin_offer(bot, updated_offer)
        await pin_admin_offer(bot, updated_offer.id)
        if ADMIN_RELAY is None:
            try:
                await send_html_message(
                    bot,
                    ADMIN_ID,
                    premiumize_html(f"✅ Покупатель подтвердил получение NFT по оферу <b>#{updated_offer.id}</b>. Требуется расчёт. 📄"),
                )
            except TelegramAPIError as exc:
                logger.warning("Не удалось уведомить администратора о завершении офера #%s: %s", offer.id, exc)
        seller_notice = {
            "zh": f"✅ 买家已确认收到报价 <b>#{updated_offer.id}</b> 中的 NFT。管理员已收到通知；结算将另行处理。",
            "en": f"✅ The buyer confirmed receipt of the NFT in offer <b>#{updated_offer.id}</b>. The administrator was notified; settlement will be handled separately.",
        }.get(
            locale,
            f"✅ Покупатель подтвердил получение NFT по оферу <b>#{updated_offer.id}</b>. "
            "Администратор получил уведомление; расчёт будет выполнен отдельно.",
        )
        await notify_offer_sender(bot, updated_offer.seller_id, temporary_offer_text(seller_notice))
        return

    if message.chat.type != "private":
        await answer_offer_callback(callback, "Офер можно обработать только в личном чате.", show_alert=True)
        return
    if action not in {"accept", "decline", "sent"}:
        await answer_offer_callback(callback)
        return
    locale = locale_parts[0] if locale_parts and locale_parts[0] in LOCALES else "ru"
    rich_mode = len(locale_parts) > 1 and locale_parts[1] == "rich"

    offer = STORE.get_offer_by_message(message.chat.id, message.message_id)
    if offer is not None and action in {"accept", "decline", "sent"}:
        required_status = "accepted" if action == "sent" else "sent"
        if offer.status != required_status:
            already_text = {
                "ru": "Офер уже обработан.",
                "en": "This offer has already been processed.",
                "zh": "报价已处理。",
            }.get(locale, "Офер уже обработан.")
            if action == "accept" and offer.status == "accepted":
                already_text = "Офер уже принят."
            await answer_offer_callback(callback, already_text, show_alert=True)
            if action == "accept" and offer.status == "accepted" and offer.business_connection_id:
                try:
                    await edit_business_offer(
                        bot,
                        message.chat.id,
                        message.message_id,
                        offer.business_connection_id,
                        approved_offer_text(message.text or "", locale, offer.nft_link, offer.price),
                        transfer_keyboard(locale, offer.buyer_id, rich_mode=rich_mode),
                        rich_html=rich_business_offer_html(offer, "accepted") if rich_mode else None,
                    )
                except TelegramAPIError as exc:
                    logger.warning("Не удалось обновить уже принятый офер #%s: %s", offer.id, exc)
            return

    # Подтверждаем нажатие до запросов к Telegram API: проверка Business-
    # подключения иногда занимает дольше времени, отведённого на callback.
    await answer_offer_callback(
        callback,
        "Обрабатываю офер…" if locale == "ru" else "Processing offer…" if locale == "en" else "正在处理报价…",
    )

    connection_id = message.business_connection_id or (
        offer.business_connection_id if offer else None
    )
    if not connection_id:
        logger.warning("Callback офера %s без business_connection_id", callback.id)
        try:
            await bot.send_message(
                callback.from_user.id,
                "Не удалось проверить подключение Business. Попросите продавца проверить подключение бота и повторите попытку."
                if locale == "ru"
                else "Could not verify the Business connection. Ask the seller to check the bot connection, then try again."
                if locale == "en"
                else "无法验证 Business 连接。请让卖家检查机器人连接后重试。",
            )
        except TelegramAPIError as exc:
            logger.warning("Не удалось сообщить о проблеме Business-подключения: %s", exc)
        return

    try:
        connection = await bot.get_business_connection(connection_id)
    except TelegramAPIError as exc:
        logger.warning("Не удалось проверить Business-подключение для callback офера: %s", exc)
        try:
            await bot.send_message(
                callback.from_user.id,
                "Не удалось проверить подключение Business. Попробуйте нажать кнопку ещё раз чуть позже."
                if locale == "ru"
                else "Could not verify the Business connection. Please try again in a moment."
                if locale == "en"
                else "无法验证 Business 连接，请稍后重试。",
            )
        except TelegramAPIError as notify_exc:
            logger.warning("Не удалось сообщить о сбое Business-подключения: %s", notify_exc)
        return

    # В личном чате ID собеседника совпадает с ID чата. Владелец business-аккаунта
    # не может нажать кнопку за него.
    if callback.from_user.id != message.chat.id or callback.from_user.id == connection.user.id:
        try:
            await bot.send_message(
                callback.from_user.id,
                "Only the person who received the offer can use these buttons."
                if locale == "en"
                else "Решение по оферу может принять только получатель предложения."
                if locale == "ru"
                else "只有报价接收者才能使用这些按钮。",
            )
        except TelegramAPIError as exc:
            logger.warning("Не удалось сообщить о недопустимом нажатии кнопки офера: %s", exc)
        return

    # В исходном сообщении NFT находится в URL-сущности ссылки, а не в тексте.
    # После редактирования сообщения исходная ссылка пропадает, поэтому берём её
    # из постоянной записи офера до сборки ответа.
    nft_link = offer.nft_link if offer else None
    gift_recipient_id = offer.buyer_id if offer else connection.user.id
    if action == "sent" and (offer is None or offer.status != "accepted"):
        try:
            await bot.send_message(
                callback.from_user.id,
                "Офер уже обработан или ещё не принят покупателем."
                if locale == "ru"
                else "The offer was already processed or has not been accepted yet."
                if locale == "en"
                else "报价已处理或买家尚未接受。",
            )
        except TelegramAPIError as exc:
            logger.warning("Не удалось сообщить о повторном нажатии кнопки офера: %s", exc)
        return

    try:
        if action == "accept":
            fallback_text = approved_offer_text(
                message.text or "", locale, nft_link, offer.price if offer else None
            )
            await edit_business_offer(
                bot,
                message.chat.id,
                message.message_id,
                connection_id,
                fallback_text,
                transfer_keyboard(locale, gift_recipient_id, rich_mode=rich_mode),
                rich_html=rich_business_offer_html(offer, "accepted") if rich_mode and offer else None,
            )
        elif action == "sent":
            fallback_text = sent_offer_text(
                message.text or "", locale, nft_link, offer.price if offer else None
            )
            await edit_business_offer(
                bot,
                message.chat.id,
                message.message_id,
                connection_id,
                fallback_text,
                None,
                rich_html=rich_business_offer_html(offer, "transferred") if rich_mode and offer else None,
            )
        else:
            fallback_text = declined_offer_text(
                message.text or "", locale, nft_link, offer.price if offer else None
            )
            await edit_business_offer(
                bot,
                message.chat.id,
                message.message_id,
                connection_id,
                fallback_text,
                None,
                rich_html=rich_business_offer_html(offer, "declined") if rich_mode and offer else None,
            )
        status = {
            "accept": "accepted",
            "sent": "transfer_waiting_buyer",
            "decline": "declined",
        }[action]
        if offer:
            updated_offer = STORE.set_offer_status(
                offer.id, status,
                expected_status="accepted" if action == "sent" else "sent",
            )
            if updated_offer:
                await sync_admin_offer(bot, updated_offer)
                if status == "transfer_waiting_buyer":
                    locale = updated_offer.locale if updated_offer.locale in LOCALES else "ru"
                    nft = f'<a href="{escape(updated_offer.nft_link, quote=True)}">NFT</a>'
                    text = premiumize_html(
                        "Продавец отметил NFT как переданный. Подтвердите получение, если NFT уже у вас.\n\n"
                        f"Офер: <b>#{updated_offer.id}</b> · {nft} · цена: <b>{premiumize_price(updated_offer.price)}</b>"
                        if locale == "ru"
                        else "卖家已标记 NFT 为已转移。如果 NFT 已在您的账户中，请确认收取。\n\n"
                        f"报价：<b>#{updated_offer.id}</b> · {nft} · 价格：<b>{premiumize_price(updated_offer.price)}</b>"
                        if locale == "zh"
                        else "The seller marked the NFT as transferred. Confirm receipt if the NFT is in your account.\n\n"
                        f"Offer: <b>#{updated_offer.id}</b> · {nft} · price: <b>{premiumize_price(updated_offer.price)}</b>"
                    )
                    try:
                        await send_html_message(
                            bot,
                            updated_offer.buyer_id,
                            temporary_offer_text(text),
                            reply_markup=buyer_receipt_keyboard(updated_offer.id, locale),
                        )
                    except TelegramAPIError as exc:
                        logger.warning(
                            "Не удалось запросить подтверждение получения у покупателя офера #%s: %s",
                            updated_offer.id,
                            exc,
                        )
                elif status == "transfer_confirmed":
                    await pin_admin_offer(bot, offer.id)
    except TelegramAPIError as exc:
        logger.warning(
            "Не удалось обработать действие %s по оферу #%s: %s",
            action,
            offer.id if offer else "?",
            exc,
        )
        error_text = (
            "Не удалось обновить офер в Telegram. Попробуйте нажать кнопку ещё раз."
            if locale == "ru"
            else "Could not update the offer in Telegram. Please try the button again."
        )
        try:
            await bot.send_message(callback.from_user.id, error_text)
        except TelegramAPIError as notify_exc:
            logger.warning(
                "Не удалось сообщить пользователю %s об ошибке офера #%s: %s",
                callback.from_user.id,
                offer.id if offer else "?",
                notify_exc,
            )
