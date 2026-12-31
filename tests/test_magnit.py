"""Small synthetic Nuxt pages using the public Magnit catalog structure."""

import gzip
import io
import json
from email.message import Message
from unittest import TestCase
from unittest.mock import patch

from agregatorik.magnit import MagnitClient
from agregatorik.model import parse
from agregatorik.service import Market
from agregatorik.stores import LIVE_STORE_IDS, STORES, StoreError


SHOP = "012345"
SLUG = "64039-testmmmoloko_i_slivki"
IMAGE = "https://images-foodtech.magnit.ru/a/plain/s3://img-dostavka/1.jpeg@webp"
MILK = {"id": "41", "title": "Молоко 3.2% 950мл", "link": "/product/41-milk", "price": "95.99",
        "quantity": 3, "weighted": {"isWeighted": False}, "image": IMAGE, "badges": [], "isPromo": False}
EGGS = {**MILK, "id": "42", "title": "Куриное яйцо C1 10шт", "link": "/product/42-eggs"}
FRUIT = {**MILK, "id": "43", "title": "Бананы", "link": "/product/43-fruit", "quantity": 1250,
         "weighted": {"isWeighted": True, "minStep": 1, "step": 400, "shelfWeight": 400,
                      "unitLabel": "1кг", "unitPrice": 22999}, "price": "91.99"}


def page(*goods, number=1, total=None, size=33, shop=SHOP, category=64039, detail=None):
    table = [["ShallowReactive", 1], {}, ["ShallowReactive", 3], {}]

    def ref(value):
        if isinstance(value, dict):
            value = {k: ref(v) for k, v in value.items()}
        elif isinstance(value, list):
            value = [ref(v) for v in value]
        table.append(value)
        return len(table) - 1

    blocks = {f"category-trees:{shop}:dostavka:3": True, "recommendations": {"goods": [EGGS]}}
    if detail is not None:
        path = goods[0]["link"]
        blocks[f"magnit-personal:goods-detail:0:{goods[0]['id']}:{shop}:dostavka:3:"] = detail
    else:
        path = "/catalog/" + SLUG + (f"?page={number}" if number > 1 else "")
        blocks["magnit-personal:goods-search:magnit:0:goods-search:key"] = {
            "category": {"id": category}, "goods": list(goods),
            "pagination": {"page": number, "total": len(goods) if total is None else total, "pageSize": size}}
    path += ("&" if "?" in path else "?") + f"shopCode={SHOP}&shopType=dostavka"
    table[1] = {"data": 2, "path": ref(path), "serverRendered": ref(True)}
    table[3] = table[ref(blocks)]
    return b'<script type="application/json" id="__NUXT_DATA__">' + json.dumps(table).encode() + b'</script>'


def detail(row, **changes):
    item = {**row, "storeCode": SHOP, "name": row["title"], "price": 9599, "isMissing": False,
            "pickupOnly": False, "gallery": [{"type": "IMAGE", "url": IMAGE}], **changes}
    if "isPromo" not in changes:
        item.pop("isPromo", None)
    return page(row, detail=item)


def market():
    return Market(magnit_pilot_client=MagnitClient(shop_code=SHOP, categories=[SLUG]))


class MagnitTests(TestCase):
    @patch("agregatorik.magnit._html")
    def test_paged_catalog_one_read_per_search_and_no_handoff(self, html):
        self.assertNotIn("magnit", STORES)
        self.assertNotIn("magnit", LIVE_STORE_IDS)
        needs = parse("молоко 3,2% 1 л; яйца С1 30 шт")
        with self.assertRaises(StoreError):
            Market().search_store("Магнит", needs)
        shop = market()
        with self.assertRaises(ValueError):
            shop.search_store("magnit", needs, address="Москва, Тверская, 13")
        html.assert_not_called()
        html.side_effect = [page(MILK, size=1, total=2), page(EGGS, number=2, size=1, total=2),
                            detail(MILK), detail(MILK), page()]
        basket = shop.search_store("Магнит", needs, include_images=True)
        self.assertEqual(html.call_count, 2)
        self.assertEqual(html.call_args.args[0], f"/catalog/{SLUG}?page=2&shopCode={SHOP}&shopType=dostavka")
        self.assertEqual((basket.quantities, basket.subtotal), ({41: 2, 42: 3}, 47995))
        self.assertEqual(basket.at(0).image, IMAGE)
        self.assertIsNone(basket.total)
        self.assertIn("сборы — неизвестно", basket.summary())
        with self.assertRaisesRegex(StoreError, "Передача состава"):
            shop.share(basket)
        adapter = shop.adapters["magnit"]
        self.assertEqual(adapter.detail_offer(needs[0], 41, SHOP).cost, 19198)
        self.assertEqual(adapter.photo(41), IMAGE)
        for pid, store in ((41, "000000"), (41.0, SHOP), (99, SHOP)):
            with self.assertRaises(StoreError):
                adapter.details(pid, store)
        empty = shop.search_store("magnit", needs)
        self.assertEqual((empty.choices, empty.errors), ([[], []], {}))

    @patch("agregatorik.magnit._html")
    def test_catalog_binding_and_partial_results(self, html):
        for response in (page(MILK, shop="999999"), page(MILK, category=999), page(MILK, MILK),
                         page({**MILK, "link": "/product/42-eggs"}), page({**MILK, "id": "041"}),
                         page(total=2), page(MILK, size=True), b"captcha",
                         page().replace(b'"data": 2', b'"data": -2')):
            html.reset_mock()
            html.return_value = response
            basket = market().search_store("magnit", parse("молоко; яйца"))
            self.assertEqual(set(basket.errors), {0, 1})
            self.assertFalse(basket.selected)
            html.assert_called_once()
        html.return_value = page(MILK, total=2)
        basket = market().search_store("magnit", parse("молоко; яйца"))
        self.assertEqual(basket.quantities, {41: 1})
        self.assertIn("неполной", basket.errors[1])
        html.side_effect = [page(MILK, total=2, size=1), page(EGGS, number=2, size=1, total=3)]
        self.assertIn(0, market().search_store("magnit", parse("молоко")).errors)

    @patch("agregatorik.magnit._html")
    def test_overlapping_categories_compare_product_data_only(self, html):
        milk = {**MILK, "ratings": {"rating": 4.5, "commentsCount": 3}}
        client = MagnitClient(shop_code=SHOP, categories=[SLUG, "64040-other"])
        shop = Market(magnit_pilot_client=client)
        for change in ({}, {"price": "99.99"}, {"quantity": 0}):
            second = page(FRUIT, {**milk, **change}, category=64040)
            html.side_effect = [page(milk), second.replace(SLUG.encode(), b"64040-other")]
            basket = shop.search_store("magnit", parse("молоко; бананы"))
            if change:
                self.assertIn("расхождение", basket.errors[0])
                self.assertFalse(basket.selected)
            else:
                self.assertEqual(basket.quantities, {41: 1, 43: 1.2})
                self.assertEqual(len(basket.choices[0]), 1)

    @patch("agregatorik.magnit._html")
    def test_detail_identity_stock_and_price(self, html):
        html.return_value = page(MILK)
        shop = market()
        need, = parse("молоко 3,2%")
        shop.search_store("magnit", [need])
        adapter = shop.adapters["magnit"]
        for change in ({"id": "42"}, {"storeCode": "999999"}, {"name": "Молоко 3.2% 1л"},
                       {"isMissing": True}, {"pickupOnly": True}, {"weighted": {"isWeighted": True}}):
            html.return_value = detail(MILK, **change)
            with self.assertRaises(StoreError):
                adapter.detail_offer(need, 41)
        html.return_value = detail(MILK, price=10299, quantity=1)
        updated = adapter.detail_offer(need, 41)
        self.assertEqual((updated.cost, updated.stock), (10299, 1))
        html.return_value = detail(MILK, isPromo=True)
        self.assertIsNone(adapter.detail_offer(need, 41).cost)

    @patch("agregatorik.magnit._html")
    def test_weight_uses_grams_and_kopecks_per_kg(self, html):
        html.side_effect = [page(FRUIT), detail(FRUIT, price=9199), page(FRUIT)]
        shop = market()
        basket = shop.search_store("magnit", parse("бананы 1 кг; бананы 100 г; бананы 2 кг"))
        item = basket.at(0)
        self.assertEqual((item.count, item.amount, item.sale_step, item.cost), (1.2, 1200, 0.4, 27599))
        self.assertEqual(shop.adapters["magnit"].detail_offer(basket.needs[0], 43), item)
        self.assertIn("Недостаточно", basket.errors[2])
        self.assertIn("превышено", shop.search_store("Магнит", basket.needs[:2]).issue)

    @patch("agregatorik.magnit._html")
    def test_unknowns_absent_and_irrelevant(self, html):
        for update in ({"price": "0"}, {"price": "12.123"}, {"price": True}, {"isPromo": True},
                       {"badges": [{"text": "Скидка от 2 шт"}]}):
            html.return_value = page({**MILK, **update})
            basket = market().search_store("magnit", parse("молоко"))
            self.assertIsNone(basket.at(0).cost)
            self.assertIn("цен", basket.issue)
        for stock in (None, -1, True, 1.5):
            html.return_value = page({**MILK, "quantity": stock})
            self.assertIn("наличие не подтверждено", market().search_store("magnit", parse("молоко")).issue)
        html.return_value = page({**MILK, "quantity": 0})
        basket = market().search_store("magnit", parse("молоко; молоко 2,5%; яйца С1; абракадабраqxz719"))
        self.assertEqual(basket.errors, {0: "Товар отсутствует в Магните"})
        self.assertFalse(basket.selected)
        html.return_value = page({**FRUIT, "weighted": {**FRUIT["weighted"], "step": 0}})
        self.assertIn("шаг", market().search_store("magnit", parse("бананы")).errors[0])

    @patch("agregatorik.magnit.HTTPSConnection")
    def test_transport(self, connect):
        conn = connect.return_value
        for status in (200, 302, 401, 403, 429, 503):
            res = io.BytesIO(gzip.compress(page(MILK)))
            res.status = status
            res.headers = Message()
            res.headers["Content-Type"] = "text/html"
            res.headers["Content-Encoding"] = "gzip"
            conn.getresponse.return_value = res
            basket = market().search_store("magnit", parse("молоко; яйца"))
            if status == 200:
                self.assertEqual(basket.subtotal, 9599)
                connect.assert_called_with("magnit.ru", timeout=12)
                self.assertEqual(conn.request.call_args.args, ("GET", f"/catalog/{SLUG}?shopCode={SHOP}&shopType=dostavka"))
            else:
                self.assertEqual(basket.errors, {0: f"HTTP {status}", 1: f"HTTP {status}"})
        conn.getresponse.side_effect = TimeoutError("private")
        self.assertEqual(market().search_store("magnit", parse("молоко")).errors, {0: "сбой соединения с Магнитом"})
        self.assertEqual(conn.close.call_count, 7)
