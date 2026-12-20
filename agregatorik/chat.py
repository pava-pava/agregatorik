"""A conversation per private chat with durable, owner-scoped drafts."""

import re
import secrets
import sqlite3
import time
from dataclasses import dataclass, field

from .model import format_fees, kopecks, parse, rub, size, split_list, tokens
from .purchases import saved_selection
from .service import Market
from .storage import DraftChanged, Lists
from .stores import StoreError

DEMO = "Москва, Тверская улица, 13"
SAMPLE = "молоко 3,2% 2 л, яйца С1 10 шт, бананы 1 кг, творог 5% две пачки"
MONEY = re.compile(r"\d{1,6}([.,]\d{1,2})?")
FEE_PROMPTS = (
    "Сколько стоит доставка в рублях?",
    "Какая сумма остальных сборов в рублях?",
    "Какой минимум заказа по стоимости товаров в рублях?",
)
ADDRESS_LABEL = "Как назвать адрес? Например, Дом или Работа."
ADDRESS_VALUE = "Напишите улицу и номер дома в Москве, без квартиры и телефона."
GUIDED_QUESTIONS = {ADDRESS_LABEL, ADDRESS_VALUE, *FEE_PROMPTS}
HELP = """Agregatorik · Москва

Напишите список через запятую или с новой строки. Например
молоко 3,2% 2 л, яйца С1 10 шт, бананы 1 кг

Покажу варианты из Ленты и ВкусВилла. Список для поиска передам магазинам, улицу и дом в Москве — геокодеру Photon, при уточнении дома название улицы — Overpass VK Maps (данные OpenStreetMap), а полученные координаты — Ленте. Не указывайте квартиру, телефон или код домофона.
Для общего названия вроде «молоко» сначала покажу марки, фасовки и цены. Можно выбрать товары по магазинам или оставить предложенные.

/address Тверская 13 — сменить адрес
/addresses — адресная книга
/drafts — продолжить незавершённую покупку
/saved — сохранённые списки
/edit 2 яйца С1 10 шт — заменить вторую строку и обновить цены
/fees 1 99 49 1500 — магазин 1, доставка, сборы и минимум в рублях. Для ВкусВилла укажите 2.
/clear — удалить текущий черновик с подтверждением

Оплату и подтверждение заказа выполняете в магазине."""


@dataclass
class Reply:
    text: str
    keys: list = field(default_factory=list)
    screen: str = ""
    notice: str = ""
    prompt: str = ""


@dataclass
class Input:
    kind: str
    key: int | None
    version: str
    values: list = field(default_factory=list)
    token: str = ""
    message_id: int | None = None


def normalize_address(value):
    value = re.sub(r"^\s*москва(?:\s|,)+", "", value.strip(), flags=re.IGNORECASE)
    if (
        not re.search(r"\d", value)
        or not re.search("[а-яё]", value, re.IGNORECASE)
        or len(value) > 100
        or re.search(r"\b(кв|квартира|подъезд|домофон)\b|[\r\n@]|\d{10}|[+][78]\s*\d", value, re.IGNORECASE)
    ):
        raise ValueError("Укажите улицу и дом без номера квартиры. Например, Тверская 13.")
    return "Москва, " + " ".join(value.split())


class Chat:
    def __init__(self, owner, lists: Lists):
        self.owner, self.lists = owner, lists
        self.address = self.pending = self.raw = ""
        self.address_id = None
        self.baskets = []
        self.review = []
        self.version = ""
        self.expires = 0
        self.market = Market()
        self.draft = None
        self.draft_retry = False
        self.last_store = ""
        self.stale = {}
        self.fee_history = {}
        self.input = None
        self.address_delete = None

    def button(self, text, cmd):
        return text, f"{self.version}:{cmd}"

    def reset_buttons(self):
        self.version = secrets.token_hex(4)

    def forget_stale(self, store, index):
        if rows := self.stale.get(store):
            rows.pop(str(index), None)
            if not rows:
                self.stale.pop(store)

    def selection(self):
        if not self.baskets:
            return self.stale
        return saved_selection(self.baskets, self.stale)

    def newer_draft(self):
        if self.draft and not self.draft_retry:
            latest = self.lists.draft(self.owner, self.draft.id)
            if latest.revision != self.draft.revision:
                reply = self.open_draft(latest.id)
                reply.text = "Покупка изменилась в другом окне. Открыта актуальная версия.\n\n" + reply.text
                return reply
        return None

    def persist(self, reply):
        if not self.owner:
            return reply
        state = {
            "selected": self.selection(),
            "store": self.last_store,
            "review": self.review if self.baskets else None,
            "fees": self.fee_history,
            "address_id": self.address_id,
        }
        try:
            self.draft = self.lists.save_draft(
                self.owner, self.pending or self.raw, self.address, state, self.draft
            )
        except sqlite3.Error:
            self.draft_retry = True
            reply.screen = ""
            reply.text += "\n\nНе сохранено. Повторите запись черновика."
            reply.keys.append([("Повторить сохранение", "draft_retry")])
            return reply
        except DraftChanged:
            self.__init__(self.owner, self.lists)
            return Reply("Черновик изменился. Откройте актуальную версию.", [[("Черновики", "drafts:0")]])
        self.draft_retry = False
        reply.text += "\n\nЧерновик сохранён."
        return reply

    def compare(self, raw, *, update=False, selected=None, review=None, resume=False):
        needs = parse(raw)
        self.input = None
        if not update:
            self.draft = None
            self.draft_retry = False
            self.last_store = ""
            self.fee_history = {}
            if self.owner and not self.address:
                addresses = self.lists.addresses(self.owner)
                if addresses and addresses[0].primary:
                    self.address, self.address_id = addresses[0].value, addresses[0].id
        self.stale = {}
        self.reset_buttons()
        if not self.address:
            self.pending, self.raw, self.baskets, self.review = raw, "", [], []
            return self.persist(Reply(
                "Для Ленты нужен адрес в Москве. Пришлите /address улица и дом без квартиры. "
                "Улицу и дом передам геокодеру Photon, при уточнении дома название улицы — Overpass VK Maps (OpenStreetMap), координаты — Ленте. Для проверки можно выбрать публичный адрес.",
                [[("Пример · Тверская, 13", "demo")], [("Адресная книга", "addresses:0")]],
            ))
        self.raw, self.pending = raw, ""
        self.baskets = self.market.compare(needs, self.address)
        changed = 0
        for b in self.baskets:
            for key, old in (selected or {}).get(b.store, {}).items():
                i = int(key)
                expected = (old["pid"], old["amount"], old["unit"], old["count"])
                match = next(
                    (k for k, p in enumerate(b.choices[i]) if (p.pid, p.amount, p.unit, p.count) == expected),
                    None,
                )
                b.picks[i] = match
                if match is None:
                    self.stale.setdefault(b.store, {})[key] = old
                elif b.at(i).cost != old["cost"]:
                    changed += 1
        self.review = [
            i
            for i, need in enumerate(needs)
            if (i in review if review is not None else len(tokens(need.query)) == 1)
            and any(b.choices[i] for b in self.baskets)
        ]
        self.expires = time.monotonic() + 900
        if self.review:
            reply = self.line(self.review[0])
        elif resume and self.last_store:
            j = next((j for j, b in enumerate(self.baskets) if b.store == self.last_store), None)
            reply = self.view(j) if j is not None else self.summary()
        else:
            reply = self.summary()
        if changed:
            reply.notice = f"Цены изменились в {changed} сохранённых позициях."
            reply.text = reply.notice + " Проверьте обновлённый подбор.\n\n" + reply.text
        if self.stale:
            reply.text += "\n\nЧасть сохранённых товаров не удалось подтвердить. Проверьте позиции и выберите замену."
        return self.persist(reply)

    def summary(self):
        a, b = self.baskets
        lines = [self.market.place or self.address, "1. " + a.summary(), "2. " + b.summary()]
        if a.total is not None and b.total is not None:
            diff = a.total - b.total
            lines.append(
                f"По введённым условиям {b.store if diff > 0 else a.store} дешевле на {rub(abs(diff))}."
                if diff
                else "Суммы равны."
            )
        elif not a.issue and not b.issue:
            diff = a.subtotal - b.subtotal
            lines.append(
                f"По товарам {b.store if diff > 0 else a.store} дешевле на {rub(abs(diff))}."
                if diff
                else "Суммы за товары равны."
            )
        if not a.fees_known or not b.fees_known:
            lines.append("Сборы, доставка и минимум могут быть известны частично. Итог проверьте у продавца.")
        lines.append(
            "Это подбор по описанию, марки и фасовки могут отличаться. ВкусВилл показывает общий каталог без проверки наличия по адресу."
        )
        for basket in self.baskets:
            stale = self.stale.get(basket.store, {})
            missing = [need.query for i, need in enumerate(basket.needs)
                       if not basket.at(i) and i not in basket.errors and str(i) not in stale]
            if missing:
                lines.append(basket.store + " · не найдены подходящие товары для «" + "», «".join(missing) + "»")
            if stale:
                lines.append(f"{basket.store} · сохранённых позиций требуют проверки: {len(stale)}")
            if basket.errors:
                reasons = ", ".join(dict.fromkeys(basket.errors.values()))
                lines.append(f"{basket.store} · не удалось проверить {len(basket.errors)} поз. ({reasons})")
        return Reply(
            "\n\n".join(lines),
            [
                [self.button("Сравнить по позициям", "lines")],
                [self.button("Корзина Ленты", "view:0"), self.button("Корзина ВкусВилла", "view:1")],
                [self.button("Сохранить список", "save"), self.button("Обновить цены", "refresh")],
                [("Указать сборы", "fees"), ("Мои списки", "saved:0")],
                [("Адресная книга", "addresses:0")],
            ],
            screen="back",
        )

    def view(self, j):
        b = self.baskets[j]
        lines = [
            b.summary(),
            "Проверьте марки, фасовки и количество. Цены на весовые товары приблизительные.",
        ]
        for i, n in enumerate(b.needs):
            p = b.at(i)
            lines.append(
                f"{i + 1}. {n.label()}\n" + (p.describe() if p else self.unavailable(b, i))
            )
        keys = [[self.button("Изменить подбор", "lines"), self.button("К сравнению", "back")]]
        if not b.issue:
            keys.insert(0, [self.button("Подтверждаю состав · получить ссылку", f"share:{j}")])
        else:
            lines.append(
                "Чтобы исправить одну строку, напишите /edit 2 яйца С1 10 шт, подставив её номер и новый запрос."
            )
        return Reply("\n\n".join(lines), keys, screen=f"view:{j}")

    def by_line(self):
        a, b = self.baskets
        rows, keys = ["Лента  /  ВкусВилл\nВыберите строку для замены или проверки штрихкода."], []
        for i, n in enumerate(a.needs):
            x, y = a.at(i), b.at(i)
            same = bool(x and y and x.ean and x.ean == y.ean)
            prices = []
            for p, basket in ((x, a), (y, b)):
                if p is None:
                    prices.append("Не проверено" if i in basket.errors or str(i) in self.stale.get(basket.store, {}) else "Не найдено")
                else:
                    prices.append(rub(p.cost) if p.cost is not None else "Цена не подтверждена")
            rows.append(f"{i + 1}. {n.label()}\n" + "  /  ".join(prices) + (" · один штрихкод" if same else ""))
            keys.append(self.button(f"{i + 1} · {n.query[:13]}", f"line:{i}"))
        return Reply(
            "\n\n".join(rows),
            [keys[i : i + 2] for i in range(0, len(keys), 2)] + [[self.button("Назад", "back")]],
        )

    def unavailable(self, basket, i):
        if old := self.stale.get(basket.store, {}).get(str(i)):
            text = f"Сохранённый товар: {old['name']} · {size(old['amount'], old['unit'])}."
            reason = basket.errors.get(i, "Не подтверждён в свежем подборе")
            return f"{text} {reason}."
        if i in basket.errors:
            return f"Не удалось проверить ({basket.errors[i]})"
        return "Подходящего варианта нет"

    def line(self, i):
        lines = [self.baskets[0].needs[i].label()]
        reviewing = bool(self.review)
        if reviewing:
            lines.append("Выберите вариант в каждом магазине. Галочкой отмечен текущий выбор.")
            lines.append(f"Чтобы уточнить эту строку, отправьте /edit {i + 1} и новый запрос.")
        keys = []
        for j, b in enumerate(self.baskets):
            lines.append("\n" + b.store)
            choices = []
            for k, p in enumerate(b.choices[i]):
                mark = "✓" if p == b.at(i) else ""
                prefix = b.store[0] if reviewing else ""
                label = f"{mark}{prefix}{k + 1}"
                lines.append(f"{label}. {p.describe()}")
                choices.append(self.button(label, f"pick:{j}:{i}:{k}"))
            if choices:
                keys.append(choices if reviewing else [self.button(b.store, f"view:{j}"), *choices])
            if b.at(i) is None:
                lines.append(self.unavailable(b, i))
        if reviewing:
            if len(self.review) > 1:
                keys.append([self.button("Следующая позиция", "accept")])
                keys.append([self.button("Сравнить с текущим выбором", "auto")])
            else:
                keys.append([self.button("Сравнить с текущим выбором", "accept")])
            return Reply("\n".join(lines), keys)
        if self.baskets[0].at(i):
            keys.append([self.button("Найти во ВкусВилле по коду Ленты", f"ean:{i}")])
        keys.append([self.button("Все позиции", "lines"), self.button("К сравнению", "back")])
        return Reply("\n".join(lines), keys)

    def saved(self, offset):
        items = self.lists.saved(self.owner, offset)
        keys = [[(raw[:33], f"load:{key}"), ("Удалить", f"remove:{key}")] for key, raw in items[:5]]
        if len(items) > 5:
            keys.append([("Далее", f"saved:{offset + 5}")])
        if offset:
            keys.append([("В начало", "saved:0")])
        return Reply(
            "Выберите список для нового поиска." if items else "Сохранённых списков пока нет.", keys
        )

    def drafts(self, offset=0):
        items = self.lists.drafts(self.owner, offset)
        keys = [[(draft.body[:36], f"draft:{draft.id}")] for draft in items[:5]]
        if len(items) > 5:
            keys.append([("Далее", f"drafts:{offset + 5}")])
        if offset:
            keys.append([("В начало", "drafts:0")])
        return Reply("Откройте сохранённую покупку." if items else "Черновиков пока нет.", keys)

    def settings(self):
        return Reply("Настройки", [[("Адресная книга", "addresses:0"), ("Указать сборы", "fees")]])

    def addresses(self, offset=0):
        rows = self.lists.addresses(self.owner, offset)
        keys = [[(f"{item.label} · по умолчанию" if item.primary else item.label, f"address:show:{item.id}")]
                for item in rows[:5]]
        if len(rows) > 5:
            keys.append([("Далее", f"addresses:{offset + 5}")])
        if offset:
            keys.append([("В начало", "addresses:0")])
        keys.append([("Добавить адрес", "address_add"), ("Настройки", "settings")])
        return Reply("Адресная книга" if rows else "Адресная книга пока пуста.", keys)

    def address_card(self, item, notice=""):
        text = f"{item.label}\n{item.value}"
        if item.primary:
            text += "\nАдрес по умолчанию для новой покупки."
        keys = [[("Использовать в покупке", f"address:use:{item.id}")]]
        if not item.primary:
            keys.append([("Сделать адресом по умолчанию", f"address:primary:{item.id}")])
        keys.append([("Переименовать", f"address:rename:{item.id}"), ("Удалить", f"address:confirm:{item.id}")])
        keys.append([("К адресам", "addresses:0")])
        return Reply(f"{notice}\n\n{text}" if notice else text, keys)

    def use_address(self, address, key=None):
        self.input = None
        self.address_delete = None
        if self.address != address:
            self.fee_history = {}
        self.address, self.address_id = address, key
        self.reset_buttons()
        if self.pending or self.raw:
            return self.compare(self.pending or self.raw, update=True, selected=self.selection())
        return Reply("Адрес принят. Пришлите список продуктов.")

    def remove_address(self, key):
        value = self.lists.delete_address(self.owner, key)
        if self.address_id == key or self.address.casefold() == value.casefold():
            saved = self.selection()
            self.pending, self.raw = self.pending or self.raw, ""
            self.address, self.address_id = "", None
            self.baskets, self.review, self.expires = [], [], 0
            self.stale, self.fee_history = saved, {}
            self.input = None
            if self.draft:
                self.draft = self.lists.draft(self.owner, self.draft.id)
            self.reset_buttons()
        reply = self.addresses()
        reply.text = "Адрес удалён из книги и связанных черновиков. Товары сохранены.\n\n" + reply.text
        return reply

    def fee_menu(self):
        if not self.baskets or time.monotonic() >= self.expires:
            reply = Reply("Сначала нужен свежий подбор товаров.")
            if self.baskets:
                reply.keys = [[self.button("Обновить цены", "refresh")]]
            return reply
        if self.review:
            return self.line(self.review[0])
        buttons = [self.button(b.store, f"fee:{j}") for j, b in enumerate(self.baskets)]
        return Reply(
            "Для какой сети указать доставку, сборы и минимум?",
            [buttons, [self.button("К сравнению", "back")]],
        )

    def set_fees(self, j, amounts):
        self.input = None
        basket = self.baskets[j]
        basket.fees = amounts
        self.fee_history[basket.store] = {"amounts": amounts, "entered_at": int(time.time())}
        self.reset_buttons()
        return self.persist(self.summary())

    def input_prompt(self, error=""):
        flow = self.input
        flow.token, flow.message_id = secrets.token_hex(4), None
        keys = [[("Назад", f"input:{flow.token}:back"), ("Отмена", f"input:{flow.token}:cancel")]]
        if flow.kind == "fee":
            title = f"{self.baskets[flow.key].store} · расходы {len(flow.values) + 1}/3"
            prompt = FEE_PROMPTS[len(flow.values)]
            keys.insert(0, [("Не знаю", f"input:{flow.token}:unknown")])
            title += "\nУкажите 0, если магазин подтвердил отсутствие платежа или минимума."
        else:
            title = "Адресная книга"
            prompt = ADDRESS_VALUE if flow.values else ADDRESS_LABEL
        return Reply(f"{title}\n{error}" if error else title, keys, prompt=prompt)

    def end_input(self, back=False):
        if not self.input:
            return Reply("Нет открытого вопроса.")
        flow = self.input
        if back and flow.values:
            flow.values.pop()
            return self.input_prompt()
        self.input = None
        if flow.kind == "fee":
            return self.fee_menu()
        if flow.kind == "rename":
            return self.address_card(self.lists.address(self.owner, flow.key))
        return self.addresses()

    def receive_input(self, value):
        flow = self.input
        if flow.kind == "fee":
            if flow.version != self.version or time.monotonic() >= self.expires:
                self.input = None
                return self.fee_menu()
            if value is not None and not MONEY.fullmatch(value):
                return self.input_prompt("Введите сумму, например 99,50, или выберите «Не знаю».")
            flow.values.append(None if value is None else kopecks(value))
            if len(flow.values) == 3:
                return self.set_fees(flow.key, tuple(flow.values))
            return self.input_prompt()
        try:
            if flow.values:
                item = self.lists.add_address(self.owner, flow.values[0], normalize_address(value))
                notice = "Адрес сохранён."
            else:
                label = " ".join(value.split())
                if not 1 <= len(label) <= 24 or not any(c.isalpha() for c in label):
                    raise ValueError("Укажите название до 24 символов. Например, Дом.")
                if flow.kind == "add":
                    flow.values.append(label)
                    return self.input_prompt()
                self.lists.rename_address(self.owner, flow.key, label)
                item = self.lists.address(self.owner, flow.key)
                notice = "Название сохранено."
        except ValueError as exc:
            return self.input_prompt(str(exc))
        except sqlite3.Error:
            return self.input_prompt("Не удалось сохранить адрес. Повторите ввод.")
        self.input = None
        return self.address_card(item, notice)

    def open_draft(self, key):
        self.draft = self.lists.draft(self.owner, key)
        self.input = None
        self.address = self.draft.address
        self.address_id = self.draft.state.get("address_id")
        self.raw, self.pending = (self.draft.body, "") if self.address else ("", self.draft.body)
        self.stale = self.draft.state["selected"]
        self.last_store = self.draft.state["store"]
        self.fee_history = self.draft.state.get("fees", {})
        self.baskets, self.review, self.expires = [], [], 0
        self.draft_retry = False
        self.reset_buttons()
        needs = parse(self.draft.body)
        address = self.address or "Адрес ещё не выбран"
        if self.address_id is not None:
            address = f"{self.lists.address(self.owner, self.address_id).label} · {address}"
        text = ["Сохранённая покупка", address]
        if self.last_store:
            text.append(f"Последняя корзина — {self.last_store} · гость")
        for i, need in enumerate(needs):
            text.append(f"{i + 1}. {need.label()}")
            for store, rows in self.stale.items():
                if saved := rows.get(str(i)):
                    text.append(f"{store} · {saved['name'][:52]} · {size(saved['amount'], saved['unit'])}")
        if self.address:
            if self.fee_history:
                text.append("Последние введённые сборы нужно сверить заново.")
                for store, saved in self.fee_history.items():
                    text.append(f"{store} · {format_fees(saved['amounts'])}")
            text.append("Чтобы продолжить, обновите цены и наличие.")
            keys = [[self.button("Обновить и продолжить", "draft_refresh")]]
        else:
            text.append("Укажите улицу и дом командой /address или выберите пример.")
            keys = [[("Пример · Тверская, 13", "demo"), ("Адресная книга", "addresses:0")]]
        return Reply("\n".join(text), keys + [[("Другие черновики", "drafts:0")]])

    def message(self, body, prompt_id=None):
        body = body.strip()
        cmd, _, arg = body.partition(" ")
        if not body.startswith("/") and (prompt_id is not None or (not self.owner and self.input)):
            if self.input and self.input.message_id == prompt_id:
                return self.receive_input(body)
            return Reply("Этот вопрос уже закрыт. Откройте настройки, чтобы начать ввод заново.")
        if cmd == "/cancel":
            return self.end_input()
        if cmd in ("/help", "/start"):
            self.input = None
            keys = [[("Попробовать на примере", "sample"), ("Мои списки", "saved:0")], [("Настройки", "settings")]]
            if cmd == "/start" and self.owner and (drafts := self.lists.drafts(self.owner)):
                draft = drafts[0]
                store = draft.state["store"] or "Гость"
                keys.insert(0, [(f"Продолжить · {store} · {len(parse(draft.body))} поз.", f"draft:{draft.id}")])
                keys.insert(1, [("Все черновики", "drafts:0")])
            return Reply(HELP, keys)
        if cmd in ("/settings", "/addresses"):
            self.input = None
            self.address_delete = None
            return self.settings() if cmd == "/settings" else self.addresses()
        if cmd == "/drafts":
            return self.drafts()
        if cmd == "/clear":
            items = self.lists.drafts(self.owner) if self.owner and not (self.pending or self.raw) else []
            if draft := self.draft or (items[0] if items else None):
                return Reply(
                    "Удалить этот черновик вместе с его адресом и подбором?\n" + draft.body[:200],
                    [[("Удалить", f"draft_delete:{draft.id}:{draft.revision}"), ("Отмена", "drafts:0")]],
                )
            self.__init__(self.owner, self.lists)
            return Reply("Текущий подбор и адрес сброшены.")
        if cmd in ("/address", "/edit", "/fees") and (fresh := self.newer_draft()):
            return fresh
        if cmd == "/address":
            return self.use_address(normalize_address(arg)) if arg else self.addresses()
        if cmd == "/saved":
            return self.saved(0)
        if cmd == "/edit":
            number, _, product = arg.strip().partition(" ")
            lines = split_list(self.pending or self.raw)
            if not number.isdigit() or not 1 <= int(number) <= len(lines) or len(parse(product)) != 1:
                raise ValueError(
                    "Укажите номер строки текущего списка и новый продукт. Например, /edit 2 кефир 900 г"
                )
            lines[int(number) - 1] = product
            selected = {
                store: {key: value for key, value in rows.items() if int(key) != int(number) - 1}
                for store, rows in self.selection().items()
            }
            return self.compare("; ".join(lines), update=True, selected=selected)
        if cmd == "/fees":
            if not arg:
                self.input = None
                return self.fee_menu()
            if not self.baskets or time.monotonic() >= self.expires:
                raise ValueError("Сначала пришлите свежий список покупок.")
            if self.review:
                return self.line(self.review[0])
            args = arg.split()
            if (
                len(args) != 4
                or args[0] not in ("1", "2")
                or any(not MONEY.fullmatch(v) for v in args[1:])
            ):
                return self.fee_menu()
            return self.set_fees(int(args[0]) - 1, tuple(kopecks(v) for v in args[1:]))
        if body.startswith("/"):
            return Reply(HELP)
        return self.compare(body)

    def click(self, data):
        if data == "sample":
            return self.compare(SAMPLE)
        if data == "demo":
            if not self.pending:
                raise ValueError("Пришлите список или укажите новый адрес через /address.")
            return self.use_address(DEMO)
        if data == "fees":
            self.input = None
            return self.fee_menu()
        if data == "settings":
            self.input = None
            self.address_delete = None
            return self.settings()
        if data == "address_add":
            self.input = Input("add", None, self.version)
            return self.input_prompt()
        parts = data.split(":")
        if len(parts) == 2 and parts[0] == "addresses":
            self.input = None
            self.address_delete = None
            return self.addresses(int(parts[1]))
        if len(parts) == 4 and parts[:2] == ["address", "delete"]:
            key = int(parts[2])
            if self.address_delete != (key, parts[3]):
                return Reply("Подтверждение устарело. Откройте адрес в книге заново.")
            reply = self.remove_address(key)
            self.address_delete = None
            return reply
        if len(parts) == 3 and parts[0] == "address":
            self.input = None
            self.address_delete = None
            action, key = parts[1], int(parts[2])
            item = self.lists.address(self.owner, key)
            if action == "show":
                return self.address_card(item)
            if action == "use":
                return self.use_address(item.value, item.id)
            if action == "primary":
                self.lists.set_primary_address(self.owner, key)
                return self.address_card(self.lists.address(self.owner, key), "Адрес по умолчанию сохранён.")
            if action == "rename":
                self.input = Input("rename", key, self.version)
                return self.input_prompt()
            if action == "confirm":
                token = secrets.token_hex(4)
                self.address_delete = (key, token)
                return Reply(
                    f"Удалить адрес «{item.label}»? Он исчезнет и из связанных черновиков. Товары сохранятся.",
                    [[("Удалить", f"address:delete:{key}:{token}"), ("Отмена", f"address:show:{key}")]],
                )
        if len(parts) == 3 and parts[0] == "input":
            if not self.input or parts[1] != self.input.token:
                return Reply("Этот вопрос уже закрыт.")
            if parts[2] == "back":
                return self.end_input(back=True)
            if parts[2] == "cancel":
                return self.end_input()
            if parts[2] == "unknown" and self.input.kind == "fee":
                return self.receive_input(None)
        if data == "draft_retry" and self.draft_retry:
            if self.baskets:
                reply = self.line(self.review[0]) if self.review else self.summary()
            else:
                reply = Reply("Укажите адрес через /address.", [[("Пример · Тверская, 13", "demo")]])
            return self.persist(reply)
        if len(parts) == 2 and parts[0] == "draft":
            return self.open_draft(int(parts[1]))
        if len(parts) == 2 and parts[0] == "drafts":
            return self.drafts(int(parts[1]))
        if len(parts) == 3 and parts[0] == "draft_delete":
            try:
                self.lists.delete_draft(self.owner, int(parts[1]), int(parts[2]))
            except DraftChanged:
                return Reply("Черновик уже изменился или удалён.", [[("Черновики", "drafts:0")]])
            if self.draft is None or self.draft.id == int(parts[1]):
                self.__init__(self.owner, self.lists)
            return Reply("Черновик удалён.", [[("Черновики", "drafts:0")]])
        if parts == [self.version, "draft_refresh"] and self.draft and not self.baskets:
            revision = self.lists.draft(self.owner, self.draft.id)
            if revision.revision != self.draft.revision:
                return self.open_draft(revision.id)
            return self.compare(
                self.raw, update=True, selected=self.stale, review=self.draft.state["review"], resume=True
            )
        if len(parts) == 2 and parts[0] in ("saved", "load", "remove", "delete"):
            action, key = parts[0], int(parts[1])
            if action == "saved":
                return self.saved(key)
            raw = self.lists.load(self.owner, key, action == "delete")
            if action == "load":
                return self.compare(raw)
            if action == "delete":
                return self.saved(0)
            return Reply(
                f"Удалить сохранённый список?\n{raw[:300]}",
                [[("Да", f"delete:{key}"), ("Отмена", "saved:0")]],
            )
        if not self.baskets or parts[0] != self.version:
            raise ValueError(
                "Подбор изменился. Используйте кнопки последнего сообщения или пришлите список заново."
            )
        if fresh := self.newer_draft():
            return fresh
        action = parts[1]
        args = [int(x) for x in parts[2:]]
        if action == "refresh":
            return self.compare(self.raw, update=True, selected=self.selection(), review=self.review)
        if action == "save" and not self.review:
            self.lists.save(self.owner, self.raw)
            return Reply("Список сохранён в /saved.", [[self.button("Назад", "back")]])
        if time.monotonic() >= self.expires:
            return Reply("Прошло 15 минут. Обновите цены.", [[self.button("Обновить цены", "refresh")]])
        if self.review:
            if action in ("accept", "auto"):
                self.review = self.review[1:] if action == "accept" else []
                self.reset_buttons()
                return self.persist(self.line(self.review[0]) if self.review else self.summary())
            if action != "pick" or len(args) != 3 or args[1] != self.review[0]:
                raise ValueError("Сначала выберите варианты или перейдите к сравнению.")
        if action == "back":
            return self.summary()
        if action == "fee" and args in ([0], [1]):
            self.input = Input("fee", args[0], self.version)
            return self.input_prompt()
        if action == "lines":
            return self.by_line()
        if action == "view":
            (j,) = args
            reply = self.view(j)
            if self.last_store != self.baskets[j].store:
                self.last_store = self.baskets[j].store
                return self.persist(reply)
            return reply
        if action == "line":
            return self.line(*args)
        if action == "pick":
            j, i, k = args
            b = self.baskets[j]
            if 0 <= k < len(b.choices[i]):
                b.picks[i] = k
                b.fees = None
                self.forget_stale(b.store, i)
                self.reset_buttons()
                return self.persist(self.line(i))
            return self.line(i)
        if action == "ean":
            (i,) = args
            a, b = self.baskets
            if not (source := a.at(i)):
                raise ValueError("Сначала выберите товар Ленты.")
            try:
                x, y = self.market.identical(a.needs[i], source)
            except StoreError as exc:
                return Reply(
                    f"Совпадение не подтверждено. {exc}\nСостав сохранён.",
                    [[self.button("К вариантам", f"line:{i}")]],
                )
            a.choices[i][a.picks.get(i, 0)] = x
            b.choices[i] = [y] + [opt for opt in b.choices[i] if opt.pid != y.pid][:4]
            b.picks[i] = 0
            self.forget_stale(b.store, i)
            b.errors.pop(i, None)
            a.fees = b.fees = None
            self.reset_buttons()
            result = self.line(i)
            result.text = f"Совпадение по EAN {x.ean}. Выбран тот же товар.\n" + result.text
            return self.persist(result)
        if action == "share":
            if self.draft_retry:
                return Reply("Сначала сохраните черновик.", [[("Повторить сохранение", "draft_retry")]])
            if self.draft and self.lists.draft(self.owner, self.draft.id).revision != self.draft.revision:
                return self.open_draft(self.draft.id)
            (j,) = args
            b = self.baskets[j]
            link = self.market.share(b)
            return Reply(
                f"{b.store} · товары {rub(b.subtotal)}\nПроверьте адрес, наличие, сборы и итог в магазине. Заказ ещё не оформлен.",
                [[("Открыть корзину", link)], [self.button("Назад", "back")]],
            )
        raise ValueError("Неизвестная кнопка.")
