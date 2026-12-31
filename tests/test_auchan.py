"""Small projections of guest catalog responses from Marfino, plus error cases."""

import io
import json
from email.message import Message
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from agregatorik.auchan import AuchanClient
from agregatorik.model import parse
from agregatorik.service import Market
from agregatorik.stores import LIVE_STORE_IDS, STORES, StoreError


MILK = {
    "id": 4516, "productId": 5172, "code": "moloko-selo-zelenoe-ultrapasterizovannoe-3-2-950-ml",
    "name": "Молоко «Село зеленое» 3,2%, 950 мл", "active": True, "basketStep": 1,
    "stock": {"qty": 532, "storeId": 18, "not_available": False},
    "price": {"per": "item", "currency": "RUB", "value": 99.99},
    "oldPrice": {"per": "item", "currency": "RUB", "value": 119.99},
    "discount": {"is_pl_discount": False},
}
EGGS = {
    "id": 5319, "productId": 4951, "code": "yayco-okskoe-stolovoe-s1-10-sht",
    "name": "Яйцо куриное «Окское» С1 белое столовое, 10 шт", "active": True, "basketStep": 1,
    "stock": {"qty": 531, "storeId": 18, "not_available": False},
    "price": {"per": "item", "currency": "RUB", "value": 119.99},
}
BANANAS = {
    "id": 4413325, "productId": 55846, "code": "banany_ves", "name": "Бананы, вес",
    "active": True, "basketStep": 0.4,
    "stock": {"qty": 1055.09, "storeId": 18, "not_available": False},
    "price": {"per": "weight_kg", "currency": "RUB", "value": 149.99},
}
DETAIL = {**MILK, "title": MILK["name"], "saleActive": True,
          "stock": {**MILK["stock"], "storeId": 3, "shops": [{"id": 18, "applied": True, "qty": 532}]},
          "catalogImageUrl": "https://www.auchan.ru/files/original/36216561"}
del DETAIL["name"]


def page(*rows):
    return {"items": [{"products": list(rows)}] if rows else [], "products_counter": len(rows)}


class AuchanTests(TestCase):
    def setUp(self):
        self.client = AuchanClient(merchant_id=3, store_id=18)
        self.market = Market(auchan_pilot_client=self.client)

    def search(self, text, *rows):
        with patch.object(self.client, "_read", return_value=page(*rows)):
            return self.market.search_store("auchan", parse(text))

    def test_pilot_only_no_address_no_handoff(self):
        self.assertNotIn("auchan", STORES)
        self.assertNotIn("auchan", LIVE_STORE_IDS)
        with self.assertRaises(StoreError):
            Market().search_store("Ашан", parse("молоко"))
        with self.assertRaises(ValueError):
            self.market.search_store("auchan", parse("молоко"), address="Москва, Тверская, 13")
        with self.assertRaises(ValueError):
            AuchanClient(merchant_id=True, store_id=18)
        basket = self.search("молоко 3,2% 2 уп; яйца С1 30 шт", MILK, EGGS)
        self.assertEqual(basket.quantities, {4516: 2, 5319: 3})
        self.assertEqual(basket.subtotal, 55995)
        self.assertIsNone(basket.total)
        self.assertIn("сборы — неизвестно", basket.summary())
        with self.assertRaisesRegex(StoreError, "Передача состава"):
            self.market.share(basket)

    def test_http_search_and_detail_use_same_merchant_and_code(self):
        calls = []

        def response(req, timeout):
            url = urlsplit(req.full_url)
            calls.append((req.get_method(), url.path, parse_qs(url.query)))
            self.assertEqual((url.scheme, url.netloc, timeout), ("https", "www.auchan.ru", 12))
            if req.data:
                self.assertEqual(json.loads(req.data), {"query": "молоко 3,2%"})
            result = io.BytesIO(json.dumps(page(MILK) if req.data else DETAIL).encode())
            result.headers = Message()
            result.headers["Content-Type"] = "application/json"
            result.url = req.full_url
            return result

        with patch("urllib.request.urlopen", side_effect=response):
            basket = self.market.search_store("Ашан", parse("молоко 3,2% 1 л"))
            offer = basket.at(0)
            self.assertEqual((offer.amount, offer.cost, offer.count), (1900, 19998, 2))
            detail = self.market.adapters["auchan"].detail_offer(basket.needs[0], offer.pid, 18)
            self.assertEqual((detail.pid, detail.cost, detail.image), (4516, 19998, DETAIL["catalogImageUrl"]))
        self.assertEqual(calls, [
            ("POST", "/v1/search", {"merchantId": ["3"], "page": ["1"], "perPage": ["60"]}),
            ("GET", "/v1/catalog/product-detail", {"merchantId": ["3"], "code": [MILK["code"]]}),
        ])

    def test_mismatched_store_or_sku_and_unsafe_photo(self):
        wrong = {**MILK, "stock": {**MILK["stock"], "storeId": 3}}
        self.assertIn("магазин", self.search("молоко", wrong).errors[0])
        self.search("молоко", MILK)
        adapter = self.market.adapters["auchan"]
        for change in ({"id": 5172}, {"productId": 4516}, {"code": "wrong"},
                       {"stock": {**DETAIL["stock"], "storeId": 18}},
                       {"stock": {**DETAIL["stock"], "shops": [{"id": 18, "applied": True, "qty": 0}]}},
                       {"stock": {**DETAIL["stock"], "shops": [{"id": 20, "applied": True}]}}):
            with self.subTest(change=change), patch.object(self.client, "_read", return_value={**DETAIL, **change}):
                with self.assertRaises(StoreError):
                    adapter.details(4516)
        with self.assertRaises(StoreError):
            adapter.details(4516, 20)
        with self.assertRaises(StoreError):
            adapter.details(5172)
        with patch.object(self.client, "_read", return_value={**DETAIL, "catalogImageUrl": "https://example.org/1"}):
            self.assertEqual(adapter.photo(4516), "")

    def test_weight_rounding_price_per_100g_and_limits(self):
        fruit = self.search("бананы 1 кг", BANANAS).at(0)
        self.assertEqual((fruit.count, fruit.amount, fruit.cost), (1.2, 1200, 17999))
        cheese = {**BANANAS, "name": "Сыр полутвердый, вес", "basketStep": 0.25,
                  "price": {"per": "weight_100g", "currency": "RUB", "value": 89.99}}
        offer = self.search("сыр 300 г", cheese).at(0)
        self.assertEqual((offer.amount, offer.regular_unit_cost, offer.cost), (500, 89990, 44995))
        limited = {**BANANAS, "stock": {**BANANAS["stock"], "qty": 1.1}}
        self.assertIn("Недостаточно", self.search("бананы 1 кг", limited).errors[0])
        self.assertIn("превышено", self.search("бананы 500 г; бананы 300 г", limited).issue)
        self.assertIsNone(self.search("бананы 1 шт", BANANAS).at(0))
        for step in (0, True, 0.0001):
            self.assertIn(0, self.search("бананы", {**BANANAS, "basketStep": step}).errors)

    def test_card_price_missing_price_and_unknown_stock(self):
        card = {**MILK, "discount": {"is_pl_discount": True}}
        offer = self.search("молоко", card).at(0)
        self.assertEqual((offer.cost, offer.promotion), (11999, "Цена без карты"))
        for change in ({"oldPrice": None}, {"price": None}, {"discount": {}}, {"discount": None},
                       {"oldPrice": {**MILK["oldPrice"], "per": "weight_kg"}},
                       {"price": {**MILK["price"], "currency": "USD"}}):
            basket = self.search("молоко", {**card, **change})
            self.assertIsNone(basket.at(0).cost)
            self.assertIn("цен", basket.issue)
        unknown = self.search("молоко", {**MILK, "stock": {"storeId": 18}})
        self.assertEqual(unknown.issue, "наличие не подтверждено")
        for change in ({"active": False}, {"stock": {"storeId": 18, "qty": 0}},
                       {"stock": {"storeId": 18, "not_available": True}}):
            basket = self.search("молоко", {**MILK, **change})
            self.assertEqual(basket.choices, [[]])
            self.assertIn("отсутствует", basket.errors[0])

    def test_shortage_is_explicit_unless_an_alternative_covers_the_need(self):
        limited = {**MILK, "stock": {**MILK["stock"], "qty": 1}}
        self.assertIn("Недостаточно", self.search("молоко 2 уп", limited).errors[0])
        other = {**MILK, "id": 123, "productId": 321, "code": "other"}
        basket = self.search("молоко 2 уп", limited, other)
        self.assertEqual(basket.errors, {})
        self.assertEqual(basket.quantities, {123: 2})

    def test_conflicting_or_fractional_pack_only_supports_packages(self):
        for name, display in (("Кефир 930 г", "900 г"), ("Кефир 950 г", "950 мл"),
                              ("Кефир 13,6 г", None)):
            row = {**MILK, "name": name, "package_display": display}
            basket = self.search("кефир 2 уп; кефир 930 г", row)
            self.assertEqual(basket.errors, {})
            self.assertEqual((basket.at(0).amount, basket.at(0).unit), (2, "уп"))
            self.assertIsNone(basket.at(1))
            with patch.object(self.client, "_read", return_value={**DETAIL, "title": name}):
                adapter = self.market.adapters["auchan"]
                self.assertIsNone(adapter.detail_offer(basket.needs[1], 4516))

    def test_no_match_is_distinct_from_broken_response_and_http_failure(self):
        self.assertEqual(self.search("абракадабраqxz719").errors, {})
        self.assertIsNone(self.search("молоко 2,5%", MILK).at(0))
        with patch.object(self.client, "_read", return_value={**page(MILK), "meta": {"digi_is_zero_query": True}}):
            self.assertEqual(self.client.search("молоко"), [])
        for bad in ({}, {"items": [{}], "products_counter": 1}, {**page(), "products_counter": 1},
                    page({**MILK, "id": False}), page({**MILK, "code": "../cart"})):
            with patch.object(self.client, "_read", return_value=bad):
                self.assertIn(0, self.market.search_store("auchan", parse("молоко")).errors)
        with patch("urllib.request.urlopen", side_effect=HTTPError("private", 403, "", None, None)) as get:
            blocked = self.market.search_store("auchan", parse("молоко; яйца"))
            self.assertEqual(blocked.errors, {0: "HTTP 403", 1: "HTTP 403"})
            self.assertEqual(get.call_count, 1)
