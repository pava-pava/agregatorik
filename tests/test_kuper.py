"""Synthetic Kuper Fulfillment feeds and delivery-store responses."""

import io
import json
from decimal import Decimal
from email.message import Message
from http.client import IncompleteRead
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from agregatorik.kuper import KuperClient
from agregatorik.model import parse
from agregatorik.service import Market
from agregatorik.stores import LIVE_STORE_IDS, STORES, StoreError


STORE = "6dd599cb-afa3-42c5-b2dc-930286b05221"
OTHER = "7dd599cb-afa3-42c5-b2dc-930286b05221"
ADDRESS = "Москва, Тверская, 13"
MILK = {"id": "41", "productId": "51", "productType": "Штучный", "name": "Молоко 3,2% 950 мл"}
EGGS = {"id": "42", "productId": "52", "productType": "Штучный", "name": "Яйцо С1, 10 шт"}
FRUIT = {"id": "43", "productId": "53", "productType": "Весовой", "name": "Бананы"}
PRICE = {"id": 41, "productId": 51, "quantity": 3,
         "pricePerUnit": {"ccy": "RUB", "value": 9999, "discountValue": 8999}}
STOCK = {"id": 43, "productId": 53, "quantity": 1.2, "pricePerUnit": {"ccy": "RUB", "value": 14999}}


def feed(*rows, **kwargs):
    return {"status": "OK", "data": {"retailer": "test", "products": list(rows), **kwargs}}


def market(products=(MILK,), prices=(PRICE,), **kwargs):
    client = KuperClient(retailer="test", store_id=STORE, products=feed(*products),
                         prices=feed(*prices, storeId=STORE), **kwargs)
    return Market(kuper_pilot_client=client)


def response(data, status=200):
    result = io.BytesIO(json.dumps(data).encode())
    result.status = status
    result.headers = Message()
    result.headers["Content-Type"] = "application/json"
    return result


class KuperTests(TestCase):
    def test_explicit_pilot_local_prices_and_no_handoff(self):
        self.assertNotIn("kuper", STORES)
        self.assertNotIn("kuper", LIVE_STORE_IDS)
        with self.assertRaises(StoreError):
            Market().search_store("Купер", parse("молоко"))
        shop = market((MILK, EGGS), (PRICE, {**PRICE, "id": 42, "productId": 52}))
        basket = shop.search_store("kuper", parse("молоко 3,2% 1 л; яйца С1 30 шт"))
        self.assertEqual(basket.quantities, {41: 2, 42: 3})
        self.assertEqual(basket.subtotal, 49995)
        self.assertIsNone(basket.total)
        self.assertIn("сборы — неизвестно", basket.summary())
        with self.assertRaisesRegex(StoreError, "Передача состава"):
            shop.share(basket)
        adapter = shop.adapters["kuper"]
        self.assertEqual(adapter.detail_offer(basket.needs[0], 41, STORE), basket.at(0))
        for pid, store in ((41, OTHER), (51, STORE), (41.0, STORE)):
            with self.assertRaises(StoreError):
                adapter.detail_offer(basket.needs[0], pid, store)

    def test_reject_mixed_feeds_bad_skus_and_duplicates(self):
        for products, prices in (
            (feed(MILK, retailer="other"), feed(PRICE, storeId=STORE)),
            (feed(MILK), feed(PRICE, retailer="other", storeId=STORE)),
            (feed(MILK), feed(PRICE, storeId=OTHER)),
            (feed(MILK), feed(PRICE)), (feed(MILK), {"status": "ERROR"}),
            (feed(MILK), feed({**PRICE, "productId": 52}, storeId=STORE)),
            (feed(MILK, MILK), feed(PRICE, storeId=STORE)),
            (feed(MILK), feed(PRICE, PRICE, storeId=STORE)),
            (feed({**MILK, "id": "041"}), feed(PRICE, storeId=STORE)),
            (feed(MILK), feed({**PRICE, "id": True}, storeId=STORE)),
        ):
            with self.subTest(products=products, prices=prices), self.assertRaises(StoreError):
                KuperClient(retailer="test", store_id=STORE, products=products, prices=prices)

    def test_missing_unknown_and_insufficient_are_distinct(self):
        basket = market().search_store("kuper", parse("молоко 2,5%; абракадабраqxz719"))
        self.assertEqual((basket.choices, basket.errors), ([[], []], {}))
        unlinked = market(prices=()).search_store("kuper", parse("молоко"))
        self.assertEqual((unlinked.choices, unlinked.errors), ([[]], {}))
        for qty, reason in ((0, "отсутствует"), (1, "Недостаточно")):
            basket = market(prices=({**PRICE, "quantity": qty},)).search_store("Купер", parse("молоко 2 уп"))
            self.assertIn(reason, basket.errors[0])
        for qty in (None, True, -2, 1.5, float("nan")):
            shop = market(prices=({**PRICE, "quantity": qty},))
            self.assertEqual(shop.search_store("kuper", parse("молоко")).issue, "наличие не подтверждено")
        for price in (None, {"ccy": "USD", "value": 50}, {"ccy": "RUB", "value": True},
                      {"ccy": "RUB", "value": 19.9}):
            basket = market(prices=({**PRICE, "pricePerUnit": price},)).search_store("Купер", parse("молоко"))
            self.assertIsNone(basket.at(0).cost)
            self.assertIn("цен", basket.issue)
        zero = market(({**MILK, "productId": "0"},), ({**PRICE, "productId": 0},))
        self.assertIn("карточки", zero.search_store("kuper", parse("молоко")).errors[0])
        self.assertIn("превышено", market().search_store("kuper", parse("молоко 2 уп; молоко 2 уп")).issue)

    def test_alternative_and_conditions(self):
        for change in ({"isOptions": True}, {"saleConditions": ["1"]}, {"option_groups": [{}]},
                       {"productType": "Фасованный"}):
            first = {**MILK, **change}
            self.assertIn(0, market((first,)).search_store("kuper", parse("молоко")).errors)
            shop = market((first, {**MILK, "id": "54"}), (PRICE, {**PRICE, "id": 54}))
            self.assertEqual(shop.search_store("Купер", parse("молоко")).quantities, {54: 1})

    def test_pack_multiplier_after_volume(self):
        for size in ("1 л × 6", "1лх6 шт", "6 × 1 л", "6 шт × 1 л"):
            shop = market(({**MILK, "name": f"Молоко 3,2% {size}"},))
            item = shop.search_store("kuper", parse("молоко 3,2% 6 л")).at(0)
            self.assertIsNotNone(item, size)
            self.assertEqual((item.amount, item.count, item.cost), (6000, 1, 9999))

        for size in ("6 шт × 500 мл", "500 мл × 6 шт", "6x500мл"):
            shop = market(({**MILK, "name": f"Молоко 3,2% {size}"},))
            item = shop.search_store("kuper", parse("молоко 3,2% 12 шт")).at(0)
            self.assertEqual((item.amount, item.unit, item.count, item.cost), (12, "шт", 2, 19998), size)

    def test_weight_requires_confirmed_kg_and_step(self):
        needs = parse("бананы 1 кг")
        self.assertIn("шаг", market((FRUIT,), (STOCK,)).search_store("kuper", needs).errors[0])
        shop = market((FRUIT,), (STOCK,), kg_steps_g={43: 400})
        item = shop.search_store("kuper", needs).at(0)
        self.assertEqual((item.count, item.amount, item.cost), (1.2, 1200, 17999))
        self.assertIn("Недостаточно", shop.search_store("kuper", parse("бананы 1300 г")).errors[0])
        with self.assertRaises(ValueError):
            market(kg_steps_g={43: True})

    def test_combined_weight_does_not_round_stock_up(self):
        needs = parse("бананы 500 г; бананы 300 г")
        for qty, issue in ((Decimal("1.19999999999999999"), "превышено доступное количество"),
                           (Decimal("1.200"), "")):
            shop = market((FRUIT,), ({**STOCK, "quantity": qty},), kg_steps_g={43: 400})
            self.assertEqual(shop.search_store("kuper", needs).issue, issue)

    @patch("agregatorik.kuper.HTTPSConnection")
    @patch("agregatorik.kuper.geocode_moscow", return_value=(55.76, 37.61, ADDRESS))
    def test_delivery_is_optional_and_rechecked_on_address_change(self, geocode, connect):
        needs = parse("молоко")
        self.assertIn("доступ", market().search_store("kuper", needs, address=ADDRESS).errors[0])
        geocode.assert_not_called()
        shop = market(client_token="partner")
        self.assertEqual(shop.search_store("kuper", needs).subtotal, 9999)
        connect.assert_not_called()
        conn = connect.return_value
        shop_id = {"id": STORE, "retailer": {"slug": "test"}}
        match = {**shop_id, "shipping_methods": [{"type": "by_courier", "title": "Курьером"}]}
        conn.getresponse.return_value = response([match])
        self.assertEqual(shop.search_store("kuper", needs, address=ADDRESS).subtotal, 9999)
        self.assertEqual(shop.resolved_stores["kuper"], (STORE, ADDRESS))
        connect.assert_called_once_with("api.kuper.ru", timeout=12)
        method, path = conn.request.call_args.args
        self.assertEqual((method, urlsplit(path).path), ("GET", "/api/integrations/v1/stores"))
        self.assertEqual(parse_qs(urlsplit(path).query), {
            "lat": ["55.76"], "lon": ["37.61"], "retailer_id": ["test"],
            "include": ["retailer"], "shipping_method": ["delivery"],
        })
        self.assertEqual(conn.request.call_args.kwargs["headers"], {"Api-Version": "3.0", "Client-Token": "partner"})
        for rows in ([], [shop_id], [{**match, "shipping_methods": []}],
                     [{**match, "shipping_methods": [{"type": "pickup", "title": "Самовывоз"}]}],
                     [match, match], [{**match, "id": OTHER}], [{"id": STORE}], {},
                     [{**match, "retailer": {"slug": "other"}}]):
            conn.getresponse.return_value = response(rows)
            result = shop.search_store("Купер", needs, address="Москва, Арбат, 1")
            self.assertNotIn("kuper", shop.resolved_stores)
            self.assertEqual(result.selected, [])
            self.assertIn(0, result.errors)
        geocode.assert_called_with("Москва, Арбат, 1")
        geocode.side_effect = IncompleteRead(b"private")
        result = shop.search_store("kuper", needs, address=ADDRESS)
        self.assertEqual(result.errors, {0: "не удалось определить координаты адреса"})

    @patch("agregatorik.kuper.HTTPSConnection")
    @patch("agregatorik.kuper.geocode_moscow", return_value=(55.76, 37.61, ADDRESS))
    def test_address_failure_never_falls_back_to_snapshot(self, geocode, connect):
        shop = market(client_token="partner")
        conn = connect.return_value
        for status in (302, 401, 403, 429, 503):
            conn.getresponse.return_value = response("private", status)
            basket = shop.search_store("kuper", parse("молоко; яйца"), address=ADDRESS)
            self.assertEqual(basket.errors, {0: f"HTTP {status}", 1: f"HTTP {status}"})
        invalid_json = response("")
        invalid_json.truncate(1)
        for bad in (invalid_json, response("x" * 2_000_000)):
            conn.getresponse.return_value = bad
            basket = shop.search_store("kuper", parse("молоко"), address=ADDRESS)
            self.assertIn("Некорректный", basket.errors[0])
        conn.getresponse.side_effect = TimeoutError("private")
        basket = shop.search_store("kuper", parse("молоко"), address=ADDRESS)
        self.assertEqual(basket.errors, {0: "сбой соединения с Купером"})
        self.assertEqual(conn.close.call_count, 8)
