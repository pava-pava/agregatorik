"""Telegram's in-message comparison. Catalog and draft state stay in Chat."""

import json
import re
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .model import rub, size

ACTION = re.compile(r"([0-9a-f]{8}):(back|view:[01]|refresh|buttons|page:[0-7]|fees|addresses)")
PAGE_SIZE = 2
STALE = "Виджет устарел. Откройте свежий подбор через /widget."
CAPTION = "Обычные кнопки — /buttons"


@dataclass(frozen=True)
class WidgetMessage:
    id: int
    version: str
    chat_version: str
    screen: str


def incoming(query):
    chat = query.get("chat") or {}
    owner = chat.get("id")
    kind = query.get("type")
    if (
        chat.get("type") == "private"
        and type(owner) is int
        and owner > 0
        and owner == (query.get("from") or {}).get("id")
        and type(query.get("message_id")) is int
        and query["message_id"] > 0
        and not query.get("widget_id")
        and isinstance(kind, dict)
        and kind.get("type") == "data"
    ):
        return owner
    return None


@lru_cache(maxsize=1)
def template():
    html = Path(__file__).with_name("comparison_widget.html").read_text(encoding="utf-8")
    raw = html.encode("utf-8")
    if len(raw) > 32768 or len(zlib.compress(raw, 9)) > 4096:
        raise ValueError("Шаблон виджета превышает лимит Telegram.")
    return html


def shorten(text, limit):
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def widget_data(chat, reply, version, page=0):
    notice = shorten(reply.notice, 55)
    if reply.screen == "back":
        title = "Сравнение корзин"
        rows = [
            shorten(b.summary() + (" · ошибка проверки" if b.errors else ""), 86)
            for b in chat.baskets
        ]
        hint = "Есть неизвестные условия доставки или сборов." if any(not b.fees_known for b in chat.baskets) else ""
        if chat.stale:
            hint += " Есть позиции для проверки."
        actions = [[b.store, f"view:{j}"] for j, b in enumerate(chat.baskets)]
        actions.extend([["Указать сборы", "fees"], ["Адресная книга", "addresses"]])
    else:
        basket = chat.baskets[int(reply.screen.split(":")[1])]
        title = basket.store
        hint = shorten(basket.summary().split(" · ", 1)[1].replace("\n", " · "), 75)
        if not basket.fees_known:
            hint += " · часть условий неизвестна"
        if basket.errors:
            hint += " · ошибка проверки"
        start = page * PAGE_SIZE
        rows = []
        for i in range(start, min(start + PAGE_SIZE, len(basket.needs))):
            if p := basket.at(i):
                price = "Цена не подтверждена" if p.cost is None else rub(p.cost)
                rows.append(f"{i + 1}. {shorten(p.name, 32)}\n{size(p.amount, p.unit)} · {price}")
            else:
                reason = "Не проверено" if i in basket.errors or str(i) in chat.stale.get(basket.store, {}) else "Нет подходящего товара"
                rows.append(f"{i + 1}. {shorten(basket.needs[i].query, 32)}\n{reason}")
        actions = [["Назад", "back"]]
        if page:
            actions.append(["Предыдущие товары", f"page:{page - 1}"])
        if start + PAGE_SIZE < len(basket.needs):
            actions.append(["Следующие товары", f"page:{page + 1}"])
    actions.extend([["Обновить цены", "refresh"], ["Обычные кнопки", "buttons"]])
    data = {"v": version, "title": title, "rows": rows, "hint": hint.strip(), "notice": notice, "actions": actions}
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > 1024:
        raise ValueError("Данные виджета превышают лимит Telegram.")
    return encoded
