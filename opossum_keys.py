"""Плагин FunPayCardinal: на каждый новый оплаченный заказ генерит ключ и отправляет покупателю.
Положи файл в папку plugins/ Cardinal. Проверь имена полей под свою версию Cardinal."""
from __future__ import annotations
import logging, os, re, requests
from urllib.parse import urlsplit
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from cardinal import Cardinal
from FunPayAPI.updater.events import NewOrderEvent

NAME = "Opossum Keys"
VERSION = "1.1"
DESCRIPTION = "Автовыдача лицензионных ключей Opossum"
CREDITS = "@you"
UUID = "d3f6dd18-9d23-45b8-929c-a59f88c095ea"
SETTINGS_PAGE = False
BIND_TO_DELETE = None

API = os.getenv("OPOSSUM_API_URL", "").rstrip("/")
ADMIN_SECRET = os.getenv("OPOSSUM_ADMIN_SECRET", "")
DISCORD_INVITE = os.getenv("OPOSSUM_DISCORD_INVITE", "")
# выдаём ключ только на лоты, в названии которых есть это слово (пусто = на все)
LOT_FILTER = "opossum"

logger = logging.getLogger("FPC.opossum")

def on_new_order(c: Cardinal, e: NewOrderEvent):
    order = e.order
    # Fail closed on unknown SDK/event shapes. The installed Cardinal version
    # must expose a PAID OrderStatuses enum or its equivalent string.
    status = getattr(order, "status", None)
    if getattr(status, "name", str(status)).upper() != "PAID":
        return
    if LOT_FILTER and LOT_FILTER.lower() not in (order.description or "").lower():
        return
    url = urlsplit(API)
    if url.scheme != "https" or not url.netloc or url.username or url.password or \
            url.query or url.fragment or url.path not in ("", "/") or \
            len(ADMIN_SECRET) < 32 or not DISCORD_INVITE.startswith("https://discord.gg/"):
        logger.error("Opossum API/secret/invite are not configured. No key was requested.")
        return
    try:
        r = requests.post(f"{API}/admin/generate_key", json={"order_id": str(order.id)},
                           headers={"X-Admin-Secret": ADMIN_SECRET}, timeout=15, allow_redirects=False)
        if r.status_code != 200:
            raise ValueError("unexpected_status")
        r.raise_for_status()
        key = r.json()["key"]
        if not isinstance(key, str) or not re.fullmatch(r"(?:OBSENS|OPSM)-(?:[A-Z2-9]{5}-){3}[A-Z2-9]{5}", key):
            raise ValueError("invalid_key_response")
    except Exception:
        logger.error("Не удалось получить ключ для заказа %s; секреты/ответ не журналируются.", order.id)
        return
    text = (f"Thank you for your purchase! / Спасибо за покупку Opossum! 🦝\n\n"
            f"Your key / Твой ключ: {key}\n\n"
            f"1) Join our Discord / Зайди в Discord: {DISCORD_INVITE}\n"
            f"2) Use / Введи: /key {key}\n"
            f"The bot will send you the launcher and full instructions. / "
            f"Бот пришлёт лаунчер и инструкцию.\n\n"
            f"The key is one-time use — do not share it. / Ключ одноразовый — не передавай его никому.")
    c.send_message(order.chat_id, text, order.buyer_username)

BIND_TO_NEW_ORDER = [on_new_order]
