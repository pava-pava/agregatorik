"""Quantities in base units, money in kopecks, shop quantity in sale units."""

import html
import math
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from urllib.parse import urlsplit

from .stores import LENTA, LOCAL_PILOTS, VV, StoreError, store_spec

NUM = r"\d+(?:[.,]\d+)?"
_VV_STORES = (VV, "vv")
_PYATEROCHKA_STORES = (store_spec("5ka").label, "5ka")
_REQUIRE_AVAILABILITY = _PYATEROCHKA_STORES + tuple(key for spec in LOCAL_PILOTS for key in (spec.id, spec.label))
UNITS = r"килограмм(?:а|ов)?|кг|грамм(?:а|ов)?|гр?|миллилитр(?:а|ов)?|мл|литр(?:а|ов)?|л|штук[аи]?|шт|пач(?:ка|ки|ек)|упаков(?:ка|ки|ок)|уп|бутыл(?:ка|ки|ок)"
AMOUNT = re.compile(rf"(?<![\w.,])({NUM})\s*({UNITS})\b\.?", re.IGNORECASE)
PACK = re.compile(rf"(?:(\d+)\s*[*хx×]\s*)?({NUM})\s*(кг|мл|шт|гр?|л)\b", re.IGNORECASE)
QUANTITY_PROMO = re.compile(
    rf"при покупке от ({NUM}) (кг|г|шт)(?: по (\d{{1,2}})\.(\d{{1,2}}))?(?: только онлайн)?"
)
WORDS = {
    "один": 1,
    "одна": 1,
    "одну": 1,
    "два": 2,
    "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    "полтора": 1.5,
    "полторы": 1.5,
}
DEFAULT_KG = {
    "бананы",
    "яблоки",
    "помидоры",
    "картофель",
    "морковь",
    "огурцы",
    "груши",
    "мандарины",
    "апельсины",
    "лук",
}
LABEL = {"г": "кг", "мл": "л", "шт": "шт", "уп": "уп"}


def kopecks(value):
    return int(
        (Decimal(str(value).replace(",", ".")) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )


def rub(value):
    return f"{value // 100} ₽" if value % 100 == 0 else f"{value // 100},{value % 100:02d} ₽"


def base(number, unit):
    n = Decimal(number.replace(",", "."))
    if unit.startswith(("кил", "кг")):
        n, u = n * 1000, "г"
    elif unit.startswith("л"):
        n, u = n * 1000, "мл"
    else:
        u = (
            "г"
            if unit.startswith("г")
            else "мл"
            if unit.startswith("м")
            else "шт"
            if unit.startswith("ш")
            else "уп"
        )
    if n != int(n) or not 1 <= n <= (100000 if u in ("г", "мл") else 100):
        raise ValueError(
            "Укажите положительное целое число г, мл, штук или упаковок в пределах 100 кг, л или штук."
        )
    return int(n), u


def size(n, unit):
    if unit in ("мл", "г") and n >= 1000:
        return f"{n / 1000:g} {LABEL[unit]}".replace(".", ",")
    return f"{n} {unit}"


@dataclass(frozen=True)
class Need:
    query: str
    amount: int
    unit: str

    def label(self):
        return f"{self.query} · {size(self.amount, self.unit)}"


GENITIVE = {
    "молока": "молоко",
    "кефира": "кефир",
    "сметаны": "сметана",
    "творога": "творог",
    "бананов": "бананы",
    "яблок": "яблоки",
    "огурцов": "огурцы",
    "помидоров": "помидоры",
    "картофеля": "картофель",
    "моркови": "морковь",
    "хлеба": "хлеб",
    "сахара": "сахар",
    "чеснока": "чеснок",
    "риса": "рис",
    "гречки": "гречка",
    "макарон": "макароны",
    "яиц": "яйца",
    "сыра": "сыр",
    "сливочного": "сливочное",
    "масла": "масло",
    "куриного": "куриное",
}


def split_list(text):
    return [part.strip() for line in text.splitlines()
            for part in re.split(r";+|(?<!\d),|,(?!\d)", line) if part.strip()]


def parse(text):
    needs = []
    for line in split_list(text.lower().replace("ё", "е")):
        line = line.strip(" •\t–—")
        line = re.sub(r"^(?:купи|купить|закажи|заказать|добавь|и)\s+", "", line)
        if not line:
            continue
        line = re.sub(r"\bдесяток\b", "10 шт", line)
        line = re.sub(r"\bполкило\b", "500 г", line)
        line = re.sub(r"\b(" + "|".join(WORDS) + r")\b", lambda m: str(WORDS[m[1]]), line)
        line = " ".join(GENITIVE.get(w, w) for w in line.split())
        counts = AMOUNT.findall(line)
        if len(counts) > 1:
            raise ValueError("Укажите одно количество на строку. Разделите продукты точкой с запятой.")
        q = " ".join(AMOUNT.sub(" ", line).split()).strip(" .-–—")
        if counts:
            amount, unit = base(*counts[0])
        else:
            match = re.search(r"^(\d+)\s+|\s+(\d+)$", q)
            if match:
                amount, unit = base(match[1] or match[2], "шт")
                q = (q[: match.start()] + q[match.end() :]).strip()
            elif q in DEFAULT_KG:
                amount, unit = 1000, "г"
            elif q == "чеснок":
                amount, unit = 100, "г"
            elif q.startswith("яйц"):
                amount, unit = 10, "шт"
            else:
                amount, unit = 1, "уп"
        if not re.search("[а-яa-z]", q) or len(q) > 70 or re.search(r"(^|\s)-\s*\d", line):
            raise ValueError("Проверьте название и количество. Например, молоко 3,2% 1 л.")
        needs.append(Need(q, amount, unit))
    if not 1 <= len(needs) <= 15:
        raise ValueError("Пришлите от 1 до 15 продуктов, по одному на строку или через запятую.")
    return needs


def norm(s):
    return " ".join(
        html.unescape(s).lower().replace("ё", "е").replace("c1", "с1").replace("c0", "с0").split()
    )


def _pack_size(name, display):
    sizes = set()
    for text in (name, display):
        if not isinstance(text, str):
            continue
        for match in PACK.finditer(norm(text)):
            try:
                amount, unit = base(match[2], match[3])
                sizes.add((amount * int(match[1] or 1), unit))
            except (ValueError, InvalidOperation):
                return 1, "уп"
    if len(sizes) == 1:
        amount, unit = sizes.pop()
        if amount > 0:
            return amount, unit
    return 1, "уп"


def pack_for_need(name, display, need):
    amount, unit = _pack_size(name, display)
    if need.unit == unit:
        target = (need.amount + amount - 1) // amount
    elif need.unit == "уп" or (need.unit == "шт" and "яйц" not in need.query
                              and need.query.split()[0] not in DEFAULT_KG):
        target = need.amount
    else:
        return None
    return target, amount, unit


def tokens(s):
    return re.findall(r"\d+(?:\.\d+)?%|[а-яa-z]+\d*|\d+", norm(s).replace(",", ".").replace(" %", "%"))


SYN = {
    "яйца": {"яйцо", "яйца"},
    "гречка": {"гречневая", "гречка"},
    "помидоры": {"томаты", "помидоры"},
    "куриное": {"куриное", "куриной", "цыпленка"},
    "макароны": {"макароны", "макаронные"},
    "йогурт": {"йогурт", "биойогурт"},
    "сливочное": {"сливочное", "сладкосливочное"},
    "яблоки": {"яблоки", "яблоко"},
    "хлеб": {"хлеб", "батон"},
    "бананы": {"банан", "бананы"},
    "яблоко": {"яблоки", "яблоко"},
}
SPECIAL_TYPES = {
    "сахар": (("ванил",), ("кокосов",), ("тростников", "демерар"), ("рафинад", "кусков"), ("пудр",)),
    "чеснок": (("сушен", "молот", "измельчен", "гранулирован", "порош", "мельниц"), ("маринован",)),
}


def relevant(query, name):
    wanted, words = tokens(query), tokens(name)
    if not wanted or not words:
        return False
    # Keep explicit brand, category and fat percentage. Never drop a missing word.
    if not all(SYN.get(w, {w}).intersection(words) for w in wanted):
        return False
    if not any(SYN.get(w, {w}).intersection(words[:3]) for w in wanted):
        return False
    if wanted[0] in DEFAULT_KG and words[0] not in SYN.get(wanted[0], {wanted[0]}):
        return False
    if category := next((word for word in wanted if word in SPECIAL_TYPES), None):
        for prefixes in SPECIAL_TYPES[category]:
            if any(w.startswith(prefixes) for w in words) and not any(w.startswith(prefixes) for w in wanted):
                return False
        if wanted[0] == category and words[0] not in wanted:
            return False
    if wanted[0] in {"йогурт", "ряженка", "творог", "молоко", "кефир", "сливки", "сметана", "сыр"}:
        extras = {
            "детский",
            "детская",
            "детское",
            "мягкий",
            "вишня",
            "манго",
            "клубника",
            "малина",
            "земляника",
            "шоколаде",
            "шоколадный",
            "печенье",
            "безлактозный",
            "сгущенное",
            "сухое",
        }
        if (set(words) - set(wanted)) & extras:
            return False
        if words[0] not in SYN.get(wanted[0], {wanted[0]}):
            return False
    return True


@dataclass(frozen=True)
class Offer:
    pid: int
    name: str
    count: float
    cost: int | None
    amount: int
    unit: str
    stock: float | None
    weighted: bool = False
    ean: str = ""
    promotion: str = ""
    image: str = ""
    promo_unit_cost: int | None = None
    # Catalog limits and quantities are expressed in the seller's sale units.
    available: bool | None = None
    stock_limit: float | None = None
    max_qty_per_order: float | None = None
    sale_step: float | None = None
    min_sale_qty: float | None = None
    initial_sale_qty: float | None = None
    regular_unit_cost: int | None = None
    promo_min_qty: float | None = None

    def describe(self):
        scale = 1000 if self.unit in ("г", "мл") else 1
        qty = f"{self.count:g} × " if self.count > 1 and not self.weighted else ""
        if self.cost is None:
            price = "цена не подтверждена"
        else:
            rate = round(self.cost * scale / self.amount)
            price = f"{rub(self.cost)} ({rub(rate)}/{LABEL[self.unit]})"
        condition = f" · {self.promotion[:64]}" if self.promotion else ""
        return f"{qty}{self.name[:78]} · {size(self.amount, self.unit)} · {price}{condition}"


def vv_price(price, count, weighted):
    current = price["current"]
    condition = " ".join(html.unescape(price.get("discount_info") or "").split())
    if not condition:
        if current and price.get("old") and price["old"] > current:
            return None, "Магазин не указал условия скидки"
        return current, ""
    match = QUANTITY_PROMO.fullmatch(norm(condition))
    if not match:
        return None, condition
    threshold, unit, day, month = match.groups()
    if day:
        today = datetime.now(timezone(timedelta(hours=3))).date()
        try:
            year = today.year + (today.month == 12 and int(month) == 1)
            if today > today.replace(year=year, month=int(month), day=int(day)):
                return None, condition
        except ValueError:
            return None, condition
    if weighted != (unit != "шт"):
        return None, condition
    minimum = Decimal(threshold.replace(",", "."))
    if unit == "г":
        minimum /= 1000
    return (current if Decimal(str(count)) >= minimum else None), condition


def catalog_photo_url(row, vv):
    images = [row.get("image")]
    if vv and isinstance(row.get("images"), list):
        for item in row["images"]:
            if isinstance(item, dict):
                images.extend((item.get("medium"), item.get("small")))
    expected_host = "img.vkusvill.ru" if vv else "cdn.api.lenta.com"
    for image in images:
        if not isinstance(image, str) or len(image) > 2000:
            continue
        try:
            url = urlsplit(image)
        except ValueError:
            continue
        if url.scheme == "https" and url.netloc == expected_host and url.path:
            return image
    return ""


def offer(store, need, row):
    store = store_spec(store).label
    if store not in (LENTA, VV):
        raise StoreError(f"Нет MCP-нормализации для {store}.")
    name = " ".join(html.unescape(row["name"]).split())
    vv = store == VV
    price = (
        row["price"]["current"]
        if vv
        else row.get("priceRegular")
        if row.get("priceType") == "card"
        else row["price"]
    )
    stock = row.get("available_quantity" if vv else "stock")
    if not price or price <= 0 or stock is not None and stock <= 0:
        return None
    weighted = row.get("unit") == "кг" if vv else bool(row.get("isWeight"))
    if weighted:
        if need.unit != "г":
            return None
        unit = "г"
        if vv:
            amount = math.ceil(need.amount / 10) * 10
            count = amount / 1000
        else:
            quantum = row.get("weightGrams")
            limits = row.get("saleLimit") or {}
            if not quantum or not limits.get("step"):
                return None
            count = (
                math.ceil(max(limits.get("min", 1), need.amount / quantum) / limits["step"])
                * limits["step"]
            )
            if count > limits.get("max", count):
                return None
            amount = count * quantum
    else:
        pack = PACK.search(norm(row.get("package") or name))
        if pack:
            try:
                per, unit = base(pack[2], pack[3])
            except ValueError:
                return None
            per *= int(pack[1] or 1)
        elif "яйц" in need.query and need.unit == "шт":
            return None
        elif (weight := row.get("weight")) and weight.get("unit") == "кг" and weight.get("value"):
            per, unit = round(weight["value"] * 1000), "г"
        else:
            per, unit = 1, "уп"
        if per <= 0:
            return None
        if need.unit == unit:
            count = math.ceil(need.amount / per)
        elif need.unit == "уп" or (
            need.unit == "шт" and need.query.split()[0] not in DEFAULT_KG and "яйц" not in need.query
        ):
            count = need.amount
        else:
            return None
        amount = per * count
    if (stock is not None and count > stock) or (vv and count > 40):
        return None
    promotion = ""
    promo_unit_cost = None
    if vv:
        price, promotion = vv_price(row["price"], count, weighted)
        if promotion:
            promo_unit_cost = kopecks(Decimal(str(row["price"]["current"])))
    return Offer(
        row["id"],
        name,
        count,
        None if price is None else kopecks(Decimal(str(price)) * Decimal(str(count))),
        amount,
        unit,
        stock,
        weighted,
        row.get("ean", ""),
        promotion,
        catalog_photo_url(row, vv),
        promo_unit_cost,
    )


def options(store, need, items, details):
    store = store_spec(store).label
    if store not in (LENTA, VV):
        raise StoreError(f"Нет MCP-нормализации для {store}.")
    out = []
    failed = False
    checks = 0
    for row in items:
        if not relevant(need.query, row["name"]):
            continue
        if store == LENTA and (not row.get("package") or "весов" in norm(row["name"])):
            if checks >= 2:
                continue
            checks += 1
            try:
                row = details(row["id"])
            except StoreError:
                failed = True
                continue
        candidate = offer(store, need, row)
        if candidate:
            out.append(candidate)
    if failed and not out:
        raise StoreError("нет данных о фасовке")
    return sorted(out, key=lambda a: (a.cost is None, a.cost or 0, a.amount))[:5]


@dataclass
class Basket:
    store: str
    needs: list[Need]
    choices: list[list[Offer]]
    errors: dict = field(default_factory=dict)
    fees: tuple[int | None, int | None, int | None] | None = None  # delivery, other charges, minimum
    picks: dict = field(default_factory=dict)
    extras: dict = field(default_factory=dict)
    originals: dict = field(default_factory=dict)

    def _raw_at(self, i):
        if i in self.errors:
            return None
        pick = self.picks.get(i, 0)
        return self.choices[i][pick] if self.choices[i] and pick is not None else None

    def _priced_rows(self):
        rows = [([chosen] if (chosen := self._raw_at(i)) else []) + self.extras.get(i, [])
                for i in range(len(self.needs))]
        if self.store in _PYATEROCHKA_STORES:
            return self._priced_quantity_promotions(rows)
        if self.store not in _VV_STORES:
            return rows
        groups = {}
        for index, row in enumerate(rows):
            for offset, item in enumerate(row):
                if item.promo_unit_cost is not None and item.promotion:
                    groups.setdefault((item.pid, item.promotion, item.weighted), []).append((index, offset, item))
        for group in groups.values():
            sample = group[0][2]
            total_count = sum(Decimal(str(item.count)) for _, _, item in group)
            price, _ = vv_price({
                "current": Decimal(sample.promo_unit_cost) / 100,
                "discount_info": sample.promotion,
            }, total_count, sample.weighted)
            if price is not None:
                for index, offset, item in group:
                    rows[index][offset] = replace(
                        item, cost=kopecks(Decimal(str(price)) * Decimal(str(item.count)))
                    )
        return rows

    def _priced_quantity_promotions(self, rows):
        groups = {}
        for index, row in enumerate(rows):
            for offset, item in enumerate(row):
                if item.available is True and item.promo_unit_cost is not None and item.promo_min_qty is not None:
                    key = (item.pid, item.regular_unit_cost, item.promo_unit_cost, item.promo_min_qty, item.weighted)
                    groups.setdefault(key, []).append((index, offset, item))
        for group in groups.values():
            sample = group[0][2]
            total_count = sum(Decimal(str(item.count)) for _, _, item in group)
            unit_cost = sample.promo_unit_cost if total_count >= Decimal(str(sample.promo_min_qty)) else sample.regular_unit_cost
            for index, offset, item in group:
                cost = None if unit_cost is None else kopecks(Decimal(unit_cost) * Decimal(str(item.count)) / 100)
                rows[index][offset] = replace(item, cost=cost)
        return rows

    def at(self, i):
        return self._priced_rows()[i][0] if self._raw_at(i) else None

    def all_at(self, i):
        return self._priced_rows()[i]

    def extras_at(self, i):
        if not self.extras.get(i):
            return []
        row = self.all_at(i)
        return row[1:] if self._raw_at(i) else row

    @property
    def selected(self):
        return [item for row in self._priced_rows() for item in row]

    @property
    def subtotal(self):
        return sum(p.cost for p in self.selected if p.cost is not None)

    @property
    def quantities(self):
        counts = Counter()
        for p in self.selected:
            counts[p.pid] += Decimal(str(p.count))
        return {k: int(v) if v == int(v) else float(v) for k, v in counts.items()}

    @property
    def issue(self):
        if any(not self.all_at(i) for i in range(len(self.needs))):
            return "неполная корзина"
        counts = self.quantities
        if any(
            (p.stock is not None and counts[p.pid] > p.stock)
            or any(limit is not None and Decimal(str(counts[p.pid])) > Decimal(str(limit))
                   for limit in (p.stock_limit, p.max_qty_per_order))
            or (self.store in _VV_STORES and counts[p.pid] > 40)
            for p in self.selected
        ):
            return "превышено доступное количество"
        if self.store in _REQUIRE_AVAILABILITY and any(p.available is not True for p in self.selected):
            return "наличие не подтверждено"
        if any(p.cost is None for p in self.selected):
            return "часть цен не подтверждена"
        minimum = self.fees[2] if self.fees else None
        if minimum is not None and self.subtotal < minimum:
            return f"до минимума ещё {rub(minimum - self.subtotal)}"
        return ""

    @property
    def fees_known(self):
        return self.fees is not None and None not in self.fees

    @property
    def total(self):
        if not self.issue and self.fees_known:
            return self.subtotal + sum(self.fees[:2])
        return None

    def summary(self):
        label = f"{self.store} · {sum(bool(self.all_at(i)) for i in range(len(self.needs)))}/{len(self.needs)}"
        if self.issue:
            if not any(p.cost is not None for p in self.selected):
                return f"{label} · {self.issue}"
            if any(p.cost is None for p in self.selected):
                return f"{label} · {self.issue}\nПо известным ценам {rub(self.subtotal)}"
            return f"{label} · {self.issue}\nНайдено на {rub(self.subtotal)}"
        if self.total is None:
            text = f"{label} · товары {rub(self.subtotal)}"
            return f"{text}\n{format_fees(self.fees)}" if self.fees else text
        return f"{label} · ≈ {rub(self.total)}\nТовары {rub(self.subtotal)}, {format_fees(self.fees)}"


def format_fees(amounts):
    return ", ".join(
        f"{label} {rub(value) if value is not None else '— неизвестно'}"
        for label, value in zip(("доставка", "сборы", "минимум"), amounts)
    )
