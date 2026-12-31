"""Small projections of public guest responses plus synthetic packs and failures."""

import io
import json
from email.message import Message
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from agregatorik.lavka import LavkaClient
from agregatorik.model import parse
from agregatorik.service import Market
from agregatorik.stores import LIVE_STORE_IDS, STORES, StoreError

ADDRESS = "Москва, Тверская улица, 13"
POINT = (37.6085, 55.7602)
MILK = {
    "type": "good", "id": "67ef395f3201430785353aafe641ea15000200010000",
    "longTitle": "Молоко 3,2% «Домик в деревне» ультрапастеризованное",
    "deepLink": "moloko-32percent-domik-v-derevne-ultrapasterizovannoe-950-gram",
    "amount": "950 г", "currentPrice": 72, "currentPriceSigned": "145", "oldPrice": 145,
    "discountPricing": {"discountCategory": "discount_for_beginners",
                        "discountAnalyticsCategories": [{"discountType": "menu_discount_for_beginners"}]},
    "available": True, "comingSoon": False, "quantityLimit": "9", "maxAmount": 9,
    "baseStep": 1, "incrementStep": 1, "assortmentType": "regular", "hasModifiers": False,
    "options": {"quantityType": "unit", "pricePerCount": "1", "incrementStep": "950"},
}
EGGS = {**MILK, "id": "0" * 42 + "ab", "deepLink": "eggs", "longTitle": "Яйцо куриное С1",
        "amount": "10 шт.", "currentPrice": 135, "discountPricing": None, "oldPrice": None,
        "currentPriceSigned": "135", "options": {**MILK["options"], "incrementStep": "10"}}
BANANA = {**EGGS, "id": "b" * 44, "deepLink": "banana", "longTitle": "Банан", "amount": "1 шт",
          "currentPrice": 39, "currentPriceSigned": "39", "options": {**EGGS["options"], "incrementStep": "1"}}


def page(*rows):
    return {"layoutItems": [{"type": "good", "id": row["id"], "depotType": "regular", "isSupermarket": False}
                            for row in rows], "cacheProducts": list(rows)}


def response(data):
    html = isinstance(data, bytes)
    res = io.BytesIO(data if html else json.dumps(data).encode())
    res.status = 200
    res.headers = Message()
    res.headers["Content-Type"] = "text/html" if html else "application/json"
    return res


class LavkaTests(TestCase):
    def setUp(self):
        self.client = LavkaClient()
        self.market = Market(lavka_pilot_client=self.client)
        geocoder = patch("agregatorik.lavka.geocode_moscow", return_value=(*reversed(POINT), ADDRESS))
        self.geocode = geocoder.start()
        self.addCleanup(geocoder.stop)

    def search(self, query, *rows):
        with patch.object(self.client, "search", return_value=page(*rows)):
            return self.market.search_store("lavka", parse(query), address=ADDRESS)

    def test_explicit_pilot_only_and_no_handoff(self):
        self.assertNotIn("lavka", STORES)
        self.assertNotIn("lavka", LIVE_STORE_IDS)
        with self.assertRaises(StoreError):
            Market().search_store("lavka", parse("молоко"), address=ADDRESS)
        with self.assertRaises(ValueError):
            self.market.search_store("Яндекс Лавка", parse("молоко"))
        self.geocode.assert_not_called()
        basket = self.search("молоко 3,2% 2 уп; яйца С1 30 шт; бананы 1 шт", MILK, EGGS, BANANA)
        self.assertEqual([o.count for o in basket.selected], [2, 3, 1])
        self.assertEqual(basket.subtotal, 73400)
        self.assertIsNone(basket.total)
        self.assertIn("сборы — неизвестно", basket.summary())
        with self.assertRaisesRegex(StoreError, "Передача состава"):
            self.market.share(basket)

    def test_guest_requests_share_location_and_verify_detail(self):
        html = b'<script id="__page_props__-data">{"authProxyCsrfToken":"guest","csrfToken":"other"}</script>'
        with patch.object(self.client._opener, "open", side_effect=[
            response(html), response(page(MILK)), response({"product": MILK}),
        ]) as send:
            basket = self.market.search_store("Яндекс Лавка", parse("молоко 3,2% 1 кг"), address=ADDRESS)
            offer = basket.at(0)
            self.assertEqual((offer.cost, offer.amount, offer.unit), (29000, 1900, "г"))
            self.assertIn("первый заказ", offer.promotion)
            detail = self.market.adapters["lavka"].detail_offer(basket.needs[0], offer.pid, POINT)
            self.assertEqual(offer, detail)
        self.geocode.assert_called_once_with(ADDRESS)
        home, search, card = [c.args[0] for c in send.call_args_list]
        self.assertEqual((home.get_method(), home.full_url), ("GET", "https://lavka.yandex.ru/"))
        for req, path in [(search, "search/v3/lavka"), (card, "v1/product")]:
            self.assertEqual(req.full_url, "https://lavka.yandex.ru/api/v1/providers/" + path)
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(req.get_header("X-csrf-token"), "guest")
            self.assertEqual(req.get_header("X-csrf-token-bff"), "other")
            self.assertEqual(json.loads(req.data)["position"]["location"], list(POINT))
            self.assertNotIn(ADDRESS, req.data.decode())
        self.assertEqual(json.loads(search.data)["text"], "молоко 3,2%")
        self.assertIs(json.loads(search.data)["isSupermarket"], False)
        self.assertEqual(json.loads(card.data)["productId"], MILK["deepLink"])

    def test_new_address_drops_old_selection_and_failure_clears_location(self):
        pid = self.search("яйца", EGGS).at(0).pid
        self.assertEqual(hex(pid)[3:], EGGS["id"])
        adapter = self.market.adapters["lavka"]
        for change in ({"id": MILK["id"]}, {"deepLink": "other"}, {"amount": "6 шт"}, {"type": "combo"}):
            with patch.object(self.client, "details", return_value={**EGGS, **change}), self.assertRaises(StoreError):
                adapter.details(pid, POINT)
        self.geocode.return_value = (55.66, 37.49, "Москва, проспект Вернадского, 86")
        other, _ = adapter.resolve("проспект Вернадского, 86")
        with self.assertRaises(StoreError):
            adapter.offers(parse("яйца")[0], POINT)
        with self.assertRaises(StoreError):
            adapter.details(pid, other)
        self.geocode.side_effect = StoreError("адрес не найден")
        with patch.object(self.client, "search") as search:
            basket = self.market.search_store("lavka", parse("яйца; молоко"), address=ADDRESS)
            search.assert_not_called()
        self.assertNotIn("lavka", self.market.resolved_stores)
        self.assertEqual(basket.errors, {0: "адрес не найден", 1: "адрес не найден"})

    def test_only_matching_regular_hits_and_compatible_units(self):
        data = page(MILK, EGGS)
        data["layoutItems"][0]["isSupermarket"] = True
        data["layoutItems"].append({"type": "widget", "items": [{"type": "good", "id": MILK["id"]}]})
        data["cacheProducts"].append(BANANA)
        with patch.object(self.client, "search", return_value=data):
            basket = self.market.search_store("lavka", parse("молоко; бананы 1 шт; яйца"), address=ADDRESS)
        self.assertEqual(basket.choices[:2], [[], []])
        self.assertEqual(basket.at(2).count, 1)
        basket = self.search("квантолёт фиолетовый 917263 1 уп; молоко 2,5%; молоко 1 л; бананы 1 кг", MILK, BANANA)
        self.assertEqual((basket.selected, basket.errors), ([], {}))
        self.assertIn("фасовка", self.search("молоко", {**MILK, "amount": "от 900 г"}).errors[0])
        for change in ({"incrementStep": 2}, {"hasModifiers": True}, {"options": {"quantityType": "weight"}},
                       {"options": {**MILK["options"], "incrementStep": "900"}}):
            self.assertIn(0, self.search("молоко", {**MILK, **change}).errors)

    def test_supplier_price_unknown_discounts_and_incomplete_first_order_prices(self):
        promo = {"discountAnalyticsCategories": [{"discountType": "suppliers_discounts"}]}
        item = self.search("молоко", {**MILK, "discountPricing": promo}).at(0)
        self.assertEqual(item.cost, 7200)
        for change in ({"oldPrice": None}, {"oldPrice": 72}, {"oldPrice": True},
                       {"currentPriceSigned": "72"}, {"currency": "USD"},
                       {"discountPricing": {"discountCategory": "plus"}}, {"discountPricing": None},
                       {"currentPrice": 0}, {"currentPrice": "72"}, {"currentPrice": True}):
            basket = self.search("молоко", {**MILK, **change})
            self.assertIsNone(basket.at(0).cost)
            self.assertIn("цен", basket.issue)

    def test_partial_promo_cannot_become_a_regular_price(self):
        partial = {**MILK, "oldPrice": None, "discountPricing": None}
        for change in ({}, {"currentPriceSigned": None, "oldPriceSigned": "145"},
                       {"currentPriceSigned": "72", "oldPriceTemplate": "145"}):
            self.assertIsNone(self.search("молоко", {**partial, **change}).at(0).cost)

    def test_pieces_of_fruit_are_not_packs_by_weight(self):
        apples = {**BANANA, "longTitle": "Яблоки Ред Чиф", "amount": "600 г",
                  "options": {**BANANA["options"], "incrementStep": "600"}}
        basket = self.search("ред чиф яблоки 2 шт; яблоки ред чиф 2 шт; яблоки 1 кг", apples)
        self.assertEqual(basket.choices[:2], [[], []])
        self.assertEqual((basket.at(2).amount, basket.at(2).count), (1200, 2))

    def test_missing_and_insufficient_stock_and_alternative(self):
        for change in ({"available": False}, {"comingSoon": True}, {"maxAmount": 0}, {"quantityLimit": "0"}):
            self.assertIn("отсутствует", self.search("яйца", {**EGGS, **change}).errors[0])
        for change in ({"available": None}, {"maxAmount": None}, {"quantityLimit": False}):
            self.assertIn("наличие", self.search("яйца", {**EGGS, **change}).issue)
        for change in ({"maxAmount": 2}, {"quantityLimit": "2"}):
            limited = {**EGGS, **change}
            self.assertIn("Недостаточно", self.search("яйца 30 шт", limited).errors[0])
            self.assertIn("превышено", self.search("яйца 20 шт; яйца 10 шт", limited).issue)
            other = {**EGGS, "id": "a" * 27, "deepLink": "other"}
            self.assertEqual(self.search("яйца 30 шт", limited, other).at(0).count, 3)

    def test_invalid_layout_and_missing_products_are_errors(self):
        for data in ({}, {**page(MILK), "cacheProducts": []}, page(MILK, MILK),
                     page({**MILK, "id": "invalid"}), page({**MILK, "deepLink": "../cart"}),
                     {**page(), "layoutItems": [None]}):
            with patch.object(self.client, "search", return_value=data):
                self.assertIn(0, self.market.search_store("lavka", parse("молоко"), address=ADDRESS).errors)
        self.assertEqual(self.search("молоко").errors, {})

    def test_json_denial_also_stops_remaining_queries(self):
        for code in (403, "429", "FORBIDDEN"):
            client = LavkaClient()
            html = b'<script id="__page_props__-data">{"authProxyCsrfToken":"guest","csrfToken":"other"}</script>'
            with patch.object(client._opener, "open", side_effect=[
                response(html), response({"code": code, "error": "private"}), response(page(EGGS)),
            ]) as send:
                basket = Market(lavka_pilot_client=client).search_store("lavka", parse("молоко; яйца"), address=ADDRESS)
            self.assertEqual(send.call_count, 2)
            self.assertEqual(basket.errors[0], basket.errors[1])
            self.assertNotIn("private", str(basket.errors))

    def test_refusal_stops_requests_without_exposing_session_or_body(self):
        for failure, reason in [(HTTPError("private", 403, "", None, None), "HTTP 403"),
                                (HTTPError("private", 429, "", None, None), "HTTP 429"),
                                (TimeoutError("private"), "сбой соединения"),
                                (response(b"private captcha"), "гостевая витрина недоступна"),
                                (response(b'<script id="__page_props__-data">{}</script>'), "гостевая сессия")]:
            with patch.object(self.client._opener, "open", side_effect=[failure]) as send:
                basket = self.market.search_store("lavka", parse("молоко; яйца"), address=ADDRESS)
            self.assertEqual(send.call_count, 1)
            self.assertIn(reason, basket.errors[0])
            self.assertEqual(basket.errors[0], basket.errors[1])
            self.assertNotIn("private", str(basket.errors))
