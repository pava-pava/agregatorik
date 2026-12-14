"""A conversation per private chat. Only explicitly saved shopping lists go to disk."""

import re
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from .model import kopecks, parse, rub, split_list, tokens
from .service import Market
from .stores import StoreError

DEMO = "Москва, Тверская улица, 13"
SAMPLE = "молоко 3,2% 2 л, яйца С1 10 шт, бананы 1 кг, творог 5% две пачки"
HELP = """Agregatorik · Москва

Напишите список через запятую или с новой строки. Например
молоко 3,2% 2 л, яйца С1 10 шт, бананы 1 кг

Покажу варианты из Ленты и ВкусВилла. Список для поиска передам магазинам, улицу и дом — только Ленте. Без квартиры и телефона.
Для общего названия вроде «молоко» сначала покажу марки, фасовки и цены. Можно выбрать товары по магазинам или оставить предложенные.

/address Тверская 13 — сменить адрес
/saved — сохранённые списки
/edit 2 яйца С1 10 шт — заменить вторую строку и обновить цены
/fees 1 99 49 1500 — магазин 1, доставка, сборы и минимум в рублях. Для ВкусВилла укажите 2.
/clear — сбросить текущий подбор

Оплату и подтверждение заказа выполняете в магазине."""


@dataclass
class Reply:
    text: str
    keys: list = field(default_factory=list)


class Lists:
    def __init__(self, path=".local/lists.sqlite"):
        self.path = path
        Path(path).parent.mkdir(exist_ok=True, parents=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS lists (id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, body TEXT, UNIQUE(owner, body))"
            )

    def save(self, owner, body):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR IGNORE INTO lists(owner,body) VALUES (?,?)", (owner, body))

    def saved(self, owner, offset=0):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(
                "SELECT id,body FROM lists WHERE owner=? ORDER BY id DESC LIMIT 6 OFFSET ?",
                (owner, offset),
            ).fetchall()

    def load(self, owner, key, remove=False):
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("SELECT body FROM lists WHERE owner=? AND id=?", (owner, key)).fetchone()
            if not row:
                raise ValueError("Такого списка уже нет.")
            if remove:
                db.execute("DELETE FROM lists WHERE owner=? AND id=?", (owner, key))
            return row[0]


class Chat:
    def __init__(self, owner, lists):
        self.owner, self.lists = owner, lists
        self.address = self.pending = self.raw = ""
        self.baskets = []
        self.review = []
        self.version = ""
        self.expires = 0
        self.market = Market()

    def button(self, text, cmd):
        return text, f"{self.version}:{cmd}"

    def reset_buttons(self):
        self.version = secrets.token_hex(4)

    def compare(self, raw):
        needs = parse(raw)
        if not self.address:
            self.pending = raw
            return Reply(
                "Для Ленты нужен адрес в Москве. Пришлите /address улица и дом без квартиры. "
                "Передам его только Ленте. Для проверки можно выбрать публичный адрес.",
                [[("Пример · Тверская, 13", "demo")]],
            )
        self.raw, self.pending = raw, ""
        self.baskets = self.market.compare(needs, self.address)
        self.review = [
            i
            for i, need in enumerate(needs)
            if len(tokens(need.query)) == 1 and any(b.choices[i] for b in self.baskets)
        ]
        self.reset_buttons()
        self.expires = time.monotonic() + 900
        return self.line(self.review[0]) if self.review else self.summary()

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
        if a.fees is None or b.fees is None:
            lines.append("Сборы, доставка и минимум без /fees неизвестны. Итог проверьте у продавца.")
        lines.append(
            "Это подбор по описанию, марки и фасовки могут отличаться. ВкусВилл показывает общий каталог без проверки наличия по адресу."
        )
        for basket in self.baskets:
            missing = [need.query for i, need in enumerate(basket.needs) if not basket.at(i) and i not in basket.errors]
            if missing:
                lines.append(basket.store + " · не найдены подходящие товары для «" + "», «".join(missing) + "»")
            if basket.errors:
                reasons = ", ".join(dict.fromkeys(basket.errors.values()))
                lines.append(f"{basket.store} · не удалось проверить {len(basket.errors)} поз. ({reasons})")
        return Reply(
            "\n\n".join(lines),
            [
                [self.button("Сравнить по позициям", "lines")],
                [self.button("Корзина Ленты", "view:0"), self.button("Корзина ВкусВилла", "view:1")],
                [self.button("Сохранить список", "save"), self.button("Обновить цены", "refresh")],
                [("Как учесть доставку", "fees"), ("Мои списки", "saved:0")],
            ],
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
        return Reply("\n\n".join(lines), keys)

    def by_line(self):
        a, b = self.baskets
        rows, keys = ["Лента  /  ВкусВилл\nВыберите строку для замены или проверки штрихкода."], []
        for i, n in enumerate(a.needs):
            x, y = a.at(i), b.at(i)
            same = bool(x and y and x.ean and x.ean == y.ean)
            prices = []
            for p, basket in ((x, a), (y, b)):
                if p is None:
                    prices.append("Не проверено" if i in basket.errors else "Не найдено")
                else:
                    prices.append(rub(p.cost) if p.cost is not None else "Цена не подтверждена")
            rows.append(f"{i + 1}. {n.label()}\n" + "  /  ".join(prices) + (" · один штрихкод" if same else ""))
            keys.append(self.button(f"{i + 1} · {n.query[:13]}", f"line:{i}"))
        return Reply(
            "\n\n".join(rows),
            [keys[i : i + 2] for i in range(0, len(keys), 2)] + [[self.button("Назад", "back")]],
        )

    @staticmethod
    def unavailable(basket, i):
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
            else:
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

    def message(self, body):
        body = body.strip()
        cmd, _, arg = body.partition(" ")
        if cmd in ("/help", "/start"):
            return Reply(HELP, [[("Попробовать на примере", "sample"), ("Мои списки", "saved:0")]])
        if cmd == "/clear":
            self.__init__(self.owner, self.lists)
            return Reply("Текущий подбор и адрес сброшены.")
        if cmd == "/address":
            if (
                not re.search(r"\d", arg)
                or not re.search("[а-яА-Я]", arg)
                or len(arg) > 100
                or re.search(r"\b(кв|квартира|подъезд|домофон)\b", arg.lower())
            ):
                raise ValueError(
                    "Укажите улицу и дом без номера квартиры. Например, /address Тверская 13"
                )
            self.address = arg if arg.lower().startswith("москва") else "Москва, " + arg
            self.reset_buttons()
            return (
                self.compare(self.pending or self.raw)
                if self.pending or self.raw
                else Reply("Адрес принят. Пришлите список продуктов.")
            )
        if cmd == "/saved":
            return self.saved(0)
        if cmd == "/edit":
            number, _, product = arg.strip().partition(" ")
            lines = split_list(self.raw)
            if not number.isdigit() or not 1 <= int(number) <= len(lines) or len(parse(product)) != 1:
                raise ValueError(
                    "Укажите номер строки текущего списка и новый продукт. Например, /edit 2 кефир 900 г"
                )
            lines[int(number) - 1] = product
            return self.compare("; ".join(s.strip() for s in lines))
        if cmd == "/fees":
            if not self.baskets or time.monotonic() >= self.expires:
                raise ValueError("Сначала пришлите свежий список покупок.")
            if self.review:
                return self.line(self.review[0])
            args = arg.split()
            if (
                len(args) != 4
                or args[0] not in ("1", "2")
                or any(not re.fullmatch(r"\d{1,6}([.,]\d{1,2})?", v) for v in args[1:])
            ):
                return self.click("fees")
            self.baskets[int(args[0]) - 1].fees = tuple(kopecks(v) for v in args[1:])
            self.reset_buttons()
            return self.summary()
        if body.startswith("/"):
            return Reply(HELP)
        return self.compare(body)

    def click(self, data):
        if data == "sample":
            return self.compare(SAMPLE)
        if data == "demo":
            if not self.pending:
                raise ValueError("Пришлите список или укажите новый адрес через /address.")
            self.address = DEMO
            return self.compare(self.pending)
        if data == "fees":
            return Reply(
                "Введите номер магазина, доставку, все остальные сборы и минимальную сумму товаров в рублях. "
                "Примеры для Ленты и ВкусВилла\n/fees 1 99 49 1500\n/fees 2 0 8 0\n"
                "Замените числа условиями из приложения. Ноль означает подтверждённое отсутствие платежа или минимума."
            )
        parts = data.split(":")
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
        action = parts[1]
        args = [int(x) for x in parts[2:]]
        if action == "refresh":
            return self.compare(self.raw)
        if action == "save" and not self.review:
            self.lists.save(self.owner, self.raw)
            return Reply("Список сохранён в /saved.", [[self.button("Назад", "back")]])
        if time.monotonic() >= self.expires:
            return Reply("Прошло 15 минут. Обновите цены.", [[self.button("Обновить цены", "refresh")]])
        if self.review:
            if action in ("accept", "auto"):
                self.review = self.review[1:] if action == "accept" else []
                self.reset_buttons()
                return self.line(self.review[0]) if self.review else self.summary()
            if action != "pick" or len(args) != 3 or args[1] != self.review[0]:
                raise ValueError("Сначала выберите варианты или перейдите к сравнению.")
        if action == "back":
            return self.summary()
        if action == "lines":
            return self.by_line()
        if action == "view":
            return self.view(*args)
        if action == "line":
            return self.line(*args)
        if action == "pick":
            j, i, k = args
            b = self.baskets[j]
            if 0 <= k < len(b.choices[i]):
                b.picks[i] = k
                b.fees = None
                self.reset_buttons()
            return self.line(i)
        if action == "ean":
            (i,) = args
            a, b = self.baskets
            try:
                x, y = self.market.identical(a.needs[i], a.at(i))
            except StoreError as exc:
                return Reply(
                    f"Совпадение не подтверждено. {exc}\nСостав сохранён.",
                    [[self.button("К вариантам", f"line:{i}")]],
                )
            a.choices[i][a.picks.get(i, 0)] = x
            b.choices[i] = [y] + [opt for opt in b.choices[i] if opt.pid != y.pid][:4]
            b.picks[i] = 0
            b.errors.pop(i, None)
            a.fees = b.fees = None
            self.reset_buttons()
            result = self.line(i)
            result.text = f"Совпадение по EAN {x.ean}. Выбран тот же товар.\n" + result.text
            return result
        if action == "share":
            (j,) = args
            b = self.baskets[j]
            link = self.market.share(b)
            return Reply(
                f"{b.store} · товары {rub(b.subtotal)}\nПроверьте адрес, наличие, сборы и итог в магазине. Заказ ещё не оформлен.",
                [[("Открыть корзину", link)], [self.button("Назад", "back")]],
            )
        raise ValueError("Неизвестная кнопка.")
