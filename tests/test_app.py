import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from agregatorik.__main__ import Telegram, TelegramError, keyboard
from agregatorik.chat import DEMO, Chat, Lists
from agregatorik.model import (
    Basket,
    Need,
    kopecks,
    offer,
    options,
    parse,
    relevant,
)
from agregatorik.service import Market
from agregatorik.storage import DraftChanged
from agregatorik.stores import AddressError, LENTA, VV, Client, StoreError, geocode_moscow, search_moscow_addresses, search_moscow_houses, search_moscow_streets
from agregatorik.widget import STALE, template, widget_data
from research.tasks import BASKETS, QUERIES

MILK = Need("молоко 3,2%", 2000, "мл")
LROW = {"id": 1, "name": "Молоко 3,2% 1л", "package": "1л", "price": 99.99, "stock": 5}
VROW = {
    "id": 2,
    "name": "Молоко 3,2%, 1&nbsp;л",
    "price": {"current": 105},
    "unit": "шт",
    "weight": {"value": 1, "unit": "кг"},
}
E = "4606779771224"


class ModelTests(unittest.TestCase):
    def test_inflected(self):
        self.assertEqual(
            parse("Купи два литра молока 3,2%, полкило бананов, и 2 пачки творога"),
            [MILK, Need("бананы", 500, "г"), Need("творог", 2, "уп")],
        )

    def test_example(self):
        needs = parse(
            "Молоко 3,2% два литра, десяток яиц С1, куриное филе 1 кг, бананы, творог 5% две пачки, хлеб."
        )
        self.assertEqual(
            needs,
            [
                MILK,
                Need("яйца с1", 10, "шт"),
                Need("куриное филе", 1000, "г"),
                Need("бананы", 1000, "г"),
                Need("творог 5%", 2, "уп"),
                Need("хлеб", 1, "уп"),
            ],
        )

    def test_weight_and_units(self):
        self.assertEqual(
            [n.amount for n in parse("1,5кг яблоки; 2 шт хлеб\nсыр 200гр; вода 1.25 л")],
            [1500, 2, 200, 1250],
        )

    def test_invalid_inputs(self):
        for body in [
            "",
            "молоко 0л",
            "молоко -2л",
            "молоко 1л хлеб 3 шт",
            "2 шт",
            "хлеб;" * 16,
            "сыр 0,1г",
            "молоко 9999 л",
        ]:
            with self.subTest(body=body), self.assertRaises(ValueError):
                parse(body)

    def test_filter(self):
        self.assertTrue(relevant("яйца С1", "Яйцо куриное C1 10шт"))
        self.assertTrue(relevant("куриное филе", "Филе грудки цыпленка-бройлера"))
        for query, name in [
            ("молоко 3,2%", "Молоко 2,5%"),
            ("творог 5%", "Творог 15%"),
            ("бананы", "Творог с бананом"),
            ("молоко домик в деревне", "молоко Простоквашино"),
            ("йогурт натуральный", "Йогурт натуральный Манго"),
        ]:
            self.assertFalse(relevant(query, name))

    def test_rounding(self):
        self.assertEqual(kopecks("1.005"), 101)
        p = offer(LENTA, MILK, dict(LROW, package="900мл"))
        self.assertEqual((p.amount, p.count, p.cost), (2700, 3, 29997))
        self.assertEqual(offer(VV, MILK, VROW).amount, 2000)

    def test_split_list_handles_unicode_line_separator(self):
        self.assertEqual(parse("Молоко 1 л\u2028Сок 500 мл"), [
            Need("молоко", 1000, "мл"), Need("сок", 500, "мл"),
        ])

    def test_mismatch_and_stock(self):
        self.assertIsNone(offer(LENTA, MILK, dict(LROW, package="900г")))
        self.assertIsNone(offer(LENTA, MILK, dict(LROW, stock=1)))
        self.assertIsNone(offer(VV, Need("яйца", 10, "шт"), dict(VROW, name="Яйцо куриное С1")))

    def test_card_vs_promo(self):
        card = dict(LROW, priceRegular=125, priceType="card")
        self.assertEqual(offer(LENTA, MILK, card).cost, 25000)
        self.assertEqual(offer(LENTA, MILK, dict(card, priceType="promo")).cost, 19998)

    def test_quantity_promotion_at_weight_threshold(self):
        row = dict(
            VROW, id=70502, name="Мандарины мини", unit="кг",
            price={"current": 317, "old": 345, "discount_info": "При покупке от 0.6 кг"},
        )
        below = offer(VV, Need("мандарины мини", 500, "г"), row)
        exact = offer(VV, Need("мандарины мини", 600, "г"), row)
        self.assertIsNone(below.cost)
        self.assertIn("При покупке от 0.6 кг", below.describe())
        self.assertEqual(exact.cost, 19020)
        basket = Basket(VV, [Need("мандарины мини", 500, "г")], [[below]], fees=(0, 0, 0))
        self.assertIsNone(basket.total)
        self.assertIn("цен не подтверждена", basket.summary())

    def test_quantity_promotion_aggregates_same_article_across_lines(self):
        row = dict(
            VROW, id=70502, name="Творог 5%", unit="кг",
            price={"current": 280, "old": 320, "discount_info": "При покупке от 600 г"},
        )
        first = offer(VV, Need("творог", 300, "г"), row)
        second = offer(VV, Need("творог", 300, "г"), row)
        basket = Basket(VV, [Need("творог", 300, "г"), Need("творог", 300, "г")],
                        [[first], [second]], fees=(0, 0, 0))

        self.assertEqual(basket.subtotal, 16800)
        self.assertEqual([item.cost for item in basket.selected], [8400, 8400])
        self.assertFalse(basket.issue)

    def test_vv_alias_reprices_promotion_and_at_never_returns_extra(self):
        row = dict(
            VROW, id=70502, name="Творог 5%", unit="кг",
            price={"current": 280, "old": 320, "discount_info": "При покупке от 600 г"},
        )
        first = offer(VV, Need("творог", 300, "г"), row)
        second = offer(VV, Need("творог", 300, "г"), row)
        basket = Basket("vv", [Need("молоко", 1, "уп")], [[]], extras={0: [second]})
        self.assertIsNone(basket.at(0))
        basket = Basket("vv", [Need("творог", 300, "г"), Need("творог", 300, "г")],
                        [[first], [first]], fees=(10000, 1000, 0))
        self.assertEqual((basket.subtotal, basket.total), (16800, 27800))
        milk = offer(VV, Need("молоко", 1, "уп"), dict(VROW, id=900, name="Молоко 1 л", price={"current": 50}))
        extras = Basket("vv", [Need("молоко", 1, "уп"), Need("молоко", 1, "уп")],
                        [[milk], [milk]], extras={0: [first], 1: [second]})
        self.assertEqual([item.cost for i in range(2) for item in extras.extras_at(i)], [8400, 8400])

    def test_package_promotion_and_unknown_requirements(self):
        row = dict(VROW, price={"current": 65, "old": 77, "discount_info": "При покупке от 2 шт только онлайн"})
        self.assertIsNone(offer(VV, Need("молоко", 1, "уп"), row).cost)
        self.assertEqual(offer(VV, Need("молоко", 2, "уп"), row).cost, 13000)
        row["price"]["discount_info"] = "По карте лояльности"
        self.assertIsNone(offer(VV, Need("молоко", 2, "уп"), row).cost)

    def test_expired_promotion_does_not_apply(self):
        row = dict(VROW, price={"current": 65, "old": 77, "discount_info": "При покупке от 2 шт по 16.12"})
        with patch("agregatorik.model.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 16)
            self.assertEqual(offer(VV, Need("молоко", 2, "уп"), row).cost, 13000)
            clock.now.return_value = datetime(2026, 12, 17)
            self.assertIsNone(offer(VV, Need("молоко", 2, "уп"), row).cost)

    def test_special_product_types_require_explicit_request(self):
        sugar = dict(VROW, id=50, name="Сахар Dr. Bakers ванильный, 15 г", price={"current": 65})
        plain = dict(VROW, id=51, name="Сахар-песок, 1 кг", price={"current": 93})
        self.assertEqual([p.pid for p in options(VV, Need("сахар", 1, "уп"), [sugar, plain], None)], [51])
        self.assertTrue(relevant("ванильный сахар", sugar["name"]))
        self.assertFalse(relevant("чеснок", "Чеснок сушёный молотый"))
        self.assertTrue(relevant("чеснок сушёный", "Чеснок сушёный молотый"))
        self.assertEqual(parse("чеснок"), [Need("чеснок", 100, "г")])

    def test_milk_alternatives_respect_fat_content_and_volume(self):
        rows = [
            dict(VROW, id=50, name="Молоко 2,5%, 1 л", price={"current": 55}),
            dict(VROW, id=51, name="Молоко 3,2%, 450 мл", price={"current": 55}),
            dict(VROW, id=52, name="Молоко 3,2%, 1400 г", price={"current": 100}),
            VROW,
        ]
        candidates = options(VV, Need("молоко 3,2%", 1000, "мл"), rows, None)
        self.assertEqual([(p.pid, p.count, p.amount, p.cost) for p in candidates], [
            (VROW["id"], 1, 1000, 10500), (51, 3, 1350, 16500),
        ])

    def test_weight_quanta_and_limits(self):
        n = Need("огурцы", 550, "г")
        row = dict(
            LROW,
            name="Огурцы весовые",
            package="",
            isWeight=True,
            weightGrams=500,
            saleLimit={"step": 1, "min": 1, "max": 3},
            price=130,
        )
        p = options(LENTA, n, [row], lambda pid: row)[0]
        self.assertEqual((p.count, p.amount, p.cost), (2, 1000, 26000))
        self.assertIsNone(offer(LENTA, n, dict(row, saleLimit={"step": 1, "max": 1})))
        v = offer(VV, n, dict(VROW, name="Огурцы", unit="кг"))
        self.assertEqual((v.count, v.cost), (0.55, 5775))

    def test_multipack(self):
        n = Need("яйца с1", 10, "шт")
        self.assertEqual(offer(LENTA, n, dict(LROW, name="Яйцо С1", package="1*10шт")).count, 1)

    def test_duplicate_stock(self):
        p = offer(LENTA, MILK, dict(LROW, stock=3))
        b = Basket(LENTA, [MILK, MILK], [[p], [p]])
        self.assertEqual(b.quantities, {1: 4})
        self.assertTrue(b.issue)
        with self.assertRaises(StoreError):
            Market().share(b)

    def test_unknowns_and_minimum(self):
        p = offer(LENTA, MILK, LROW)
        b = Basket(LENTA, [MILK], [[p]])
        self.assertIsNone(b.total)
        b.fees = (0, 0, 20000)
        self.assertTrue(b.issue)
        self.assertIsNone(b.total)
        b.fees = (100, 150, 0)
        self.assertEqual(b.total, 20248)
        b.choices = [[]]
        self.assertIsNone(b.total)

    def test_research_inputs(self):
        self.assertEqual(len(set(QUERIES)), 100)
        self.assertEqual(
            [n.query for b in BASKETS.values() for n in parse(b)], [q.lower() for q in QUERIES[:25]]
        )


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("agregatorik.stores._street_cache_path", return_value=None))

    @patch("agregatorik.stores.request.urlopen")
    def test_geocoder_never_receives_apartment_or_access_details(self, urlopen):
        for value in ("Москва, Тверская 13, кв. 8", "Тверская 13 55", "Тверская 13 код 1234", "Тверская 13, домофон 1234", "Тверская, 13, 55", "Тверская 13, телефон 1234567890", "Тверская 13; комментарий"):
            with self.subTest(value=value):
                with self.assertRaises(AddressError):
                    geocode_moscow(value)
                with self.assertRaises(AddressError):
                    search_moscow_addresses(value)
                with self.assertRaises(AddressError):
                    search_moscow_streets(value)
                with self.assertRaises(AddressError):
                    search_moscow_houses(value)
        urlopen.assert_not_called()

    @patch("agregatorik.stores.request.urlopen")
    def test_address_names_with_numbers_and_final_d_are_sent_intact(self, urlopen):
        from urllib.parse import parse_qs, urlsplit
        response = urlopen.return_value.__enter__.return_value
        response.read.return_value = b'{"features": []}'
        for street, house in (("Охотный Ряд", "2"), ("Театральный проезд", "5"),
                              ("улица 8 Марта", "1"), ("проспект 60-летия Октября", "9"),
                              ("улица 26 Бакинских Комиссаров", "5"), ("улица 800-летия Москвы", "4"),
                              ("улица 1905 года", "7"), ("улица 1812 года", "2")):
            with self.subTest(street=street):
                self.assertEqual(search_moscow_addresses(f"{street} {house}"), [])
                query = parse_qs(urlsplit(urlopen.call_args.args[0].full_url).query)["q"]
                self.assertEqual(query, [f"Москва, {street}, {house}"])

    @patch("agregatorik.stores.request.urlopen")
    def test_compact_address_keeps_street_and_corpus(self, urlopen):
        from urllib.parse import parse_qs, urlsplit
        urlopen.return_value.__enter__.return_value.read.return_value = b'{"features": []}'
        for value, expected in (("Тверская13", "Москва, Тверская, 13"),
                                ("Покрышкина4", "Москва, Покрышкина, 4"),
                                ("Байкальская41к2", "Москва, Байкальская, 41, корпус 2"),
                                ("Охотный Ряд2", "Москва, Охотный Ряд, 2")):
            self.assertEqual(search_moscow_addresses(value), [])
            self.assertEqual(parse_qs(urlsplit(urlopen.call_args.args[0].full_url).query)["q"], [expected])

    @patch("agregatorik.stores._street_bounds", return_value=(55.80, 37.77, 55.84, 37.85))
    @patch("agregatorik.stores.request.urlopen")
    def test_house_list_contains_corpuses_and_reuses_confirmed_coordinates(self, urlopen, bounds):
        from collections import OrderedDict
        from urllib.parse import parse_qs
        street = "Байкальская улица"
        def element(number, lat=55.818, lon=37.817):
            return {"tags": {"addr:street": street, "addr:housenumber": number}, "center": {"lat": lat, "lon": lon}}
        elements = [element("41 к2"), element("4"), element("41 к1"), element("41 к2", 55.8181),
                    element("42", 55.818), element("42", 55.834)]
        urlopen.return_value.__enter__.return_value.read.return_value = json.dumps({"elements": elements}).encode()
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "street-houses.sqlite"
        with patch("agregatorik.stores._street_cache", OrderedDict()), patch("agregatorik.stores._street_cache_path", return_value=path):
            result = search_moscow_houses("Москва, Байкальская улица")
            self.assertEqual(result, ["Москва, Байкальская улица, 4", "Москва, Байкальская улица, 41, корпус 1", "Москва, Байкальская улица, 41, корпус 2"])
            query = parse_qs(urlopen.call_args.args[0].data.decode())["data"][0]
            self.assertIn('["addr:street"="Байкальская улица"]', query)
            lat, lon, label = geocode_moscow(result[2])
            self.assertAlmostEqual(lat, 55.81805)
            self.assertAlmostEqual(lon, 37.817)
            self.assertEqual(label, result[2])
            with patch("agregatorik.stores._street_cache", OrderedDict()):
                self.assertEqual(search_moscow_houses("Москва, Байкальская улица"), result)
            urlopen.assert_called_once()

    @patch("agregatorik.stores.request.urlopen")
    def test_street_suggestions_are_moscow_street_names_without_house_numbers(self, urlopen):
        def feature(name, city="Москва"):
            return {"properties": {"city": city, "name": name}}
        response = urlopen.return_value.__enter__.return_value
        response.read.return_value = json.dumps({"features": [feature("Байкальская улица"), feature("Байкальская улица"), feature("Байкальский переулок"), feature("Тверская улица"), feature("Байкальская улица", "Иркутск")]}).encode()
        self.assertEqual(set(search_moscow_streets("Байкал")), {"Москва, Байкальская улица", "Москва, Байкальский переулок"})
        self.assertIn("layer=street", urlopen.call_args.args[0].full_url)

    @patch("agregatorik.stores.request.urlopen")
    def test_same_house_poi_cluster_resolves_but_distant_house_is_not_suggested(self, urlopen):
        def feature(lon, lat):
            return {"properties": {"city": "Москва", "street": "улица Покрышкина", "housenumber": "4"}, "geometry": {"coordinates": [lon, lat]}}
        response = urlopen.return_value.__enter__.return_value
        close = [feature(37.4812, 55.6651), feature(37.4819, 55.6650)]
        response.read.return_value = json.dumps({"features": close}).encode()
        self.assertEqual(search_moscow_addresses("Покрышкина 4"), ["Москва, улица Покрышкина, 4"])
        lat, lon, _ = geocode_moscow("Москва, улица Покрышкина, 4")
        self.assertAlmostEqual(lat, 55.66505)
        self.assertAlmostEqual(lon, 37.48155)
        response.read.return_value = json.dumps({"features": close + [feature(37.495, 55.665)]}).encode()
        self.assertEqual(search_moscow_addresses("Покрышкина 4"), [])
        with self.assertRaises(StoreError):
            geocode_moscow("Москва, улица Покрышкина, 4")

    @patch("agregatorik.stores.request.urlopen")
    def test_address_search_returns_corpuses_and_selected_address_resolves(self, urlopen):
        features = [{"properties": {"city": "Москва", "street": "Байкальская улица", "housenumber": f"41 к{n}"},
                     "geometry": {"coordinates": [round(37.81 + n / 1000, 3), 55.81]}} for n in (1, 2)]
        urlopen.return_value.__enter__.return_value.read.return_value = json.dumps({"features": features}).encode()
        addresses = search_moscow_addresses("Байкальская 41")
        self.assertEqual(addresses, ["Москва, Байкальская улица, 41, корпус 1", "Москва, Байкальская улица, 41, корпус 2"])
        with self.assertRaises(StoreError):
            geocode_moscow("Байкальская 41")
        self.assertEqual(geocode_moscow(addresses[1]), (55.81, 37.812, addresses[1]))

    @patch("agregatorik.stores.request.urlopen")
    def test_geocode_requires_exact_moscow_house(self, urlopen):
        def feature(street, number, coordinates):
            return {"properties": {"city": "Москва", "street": street, "housenumber": number},
                    "geometry": {"coordinates": coordinates}}

        response = urlopen.return_value.__enter__.return_value
        exact = feature("Тверская улица", "13", [37.61, 55.76])
        other = feature("3-я Тверская-Ямская улица", "13", [37.59, 55.77])
        response.read.return_value = json.dumps({"features": [other, exact, exact]}).encode()
        self.assertEqual(geocode_moscow("Тверская, 13"), (55.76, 37.61, "Москва, Тверская, 13"))
        response.read.return_value = json.dumps({"features": [other]}).encode()
        with self.assertRaises(StoreError):
            geocode_moscow("Тверская, 13")
        response.read.return_value = json.dumps({"features": [exact, feature("Тверская улица", "13", [37.62, 55.76])]}).encode()
        with self.assertRaises(StoreError):
            geocode_moscow("Тверская, 13")

    @patch("agregatorik.stores.geocode_moscow", return_value=(55.76, 37.61, "Москва, Тверская"))
    def test_resolve_accepts_existing_integer_ids_and_rejects_invalid_alias_ids(self, geocode):
        client = Client(LENTA)
        for alias_id in (1453, 7, "opaque-test-alias"):
            data = {"hubs": [{"format": "super", "aliasId": alias_id}]}
            with self.subTest(alias_id=alias_id), patch.object(client, "call", return_value=data) as call:
                self.assertEqual(client.resolve("Тверская"), (alias_id, "Москва, Тверская"))
                call.assert_called_once_with("storefront_resolve_store", latitude=55.76, longitude=37.61)

        missing = object()
        for alias_id in (missing, None, "", "  ", True, 7.0, {}, [], object()):
            hub = {"format": "super"}
            if alias_id is not missing:
                hub["aliasId"] = alias_id
            data = {"hubs": [hub]}
            with self.subTest(alias_id=alias_id), patch.object(client, "call", return_value=data):
                with self.assertRaisesRegex(StoreError, "не удалось подтвердить точку"):
                    client.resolve("Тверская")

    def test_search_rejects_response_for_a_different_resolved_store_id(self):
        client = Client(LENTA)
        for returned_id, requested_id in ((7, 9), ("9", 9), (7, "7"), (True, 1), (7.0, 7)):
            client.call = Mock(return_value={"storeId": returned_id, "items": [LROW]})
            with self.subTest(returned_id=returned_id, requested_id=requested_id):
                with self.assertRaisesRegex(StoreError, "сменился магазин"):
                    client.search("молоко", requested_id)
                client.call.assert_called_once_with(
                    "storefront_products_search", query="молоко", storeId=requested_id, channel="lo"
                )

        for store_id in (1453, 7, "opaque-test-alias"):
            client.call = Mock(return_value={"storeId": store_id, "items": [LROW]})
            with self.subTest(valid_store_id=store_id):
                self.assertEqual(client.search("молоко", store_id), [LROW])
                client.call.assert_called_once_with(
                    "storefront_products_search", query="молоко", storeId=store_id, channel="lo"
                )

        for invalid_store_id in (None, "", "  ", True, 7.0, {}, []):
            client.call = Mock()
            with self.subTest(invalid_store_id=invalid_store_id):
                with self.assertRaisesRegex(StoreError, "не удалось подтвердить точку"):
                    client.search("молоко", invalid_store_id)
                client.call.assert_not_called()

    def test_share_hosts_and_shapes(self):
        for name, host, arg in [
            (LENTA, "lenta.com", {"items": [{"id": 7, "quantity": 2}]}),
            (VV, "vkusvill.ru", {"products": [{"id": 7, "q": 2}]}),
        ]:
            c = Client(name)
            c.call = Mock(return_value={"link": "https://" + host + "/basket"})
            c.share({7: 2})
            self.assertEqual(c.call.call_args.kwargs, arg)
            c.call.return_value = {"link": "https://" + host + ".example.org"}
            with self.assertRaises(StoreError):
                c.share({7: 2})

    def test_transport(self):
        client = Client(LENTA)

        def fake(req, timeout):
            data = json.loads(req.data)
            res = Mock()
            res.getheader.return_value = None
            res.headers.get.return_value = None
            res.headers.get_content_type.return_value = "application/json"
            res.__enter__ = Mock(return_value=res)
            res.__exit__ = Mock(return_value=False)
            result = (
                {"protocolVersion": "2025-03-26"}
                if data["method"] == "initialize"
                else {
                    "content": [
                        {"text": json.dumps({"ok": True, "data": {"storeId": 7, "items": [LROW]}})}
                    ]
                }
            )
            res.read.return_value = json.dumps({"id": data.get("id"), "result": result}).encode()
            return res

        with patch("agregatorik.stores.request.urlopen", side_effect=fake) as api:
            self.assertEqual(client.search("молоко", 7), [LROW])
            self.assertEqual(api.call_count, 3)
            with self.assertRaises(StoreError):
                client.search("молоко", 9)


class BotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Lists(Path(self.temp.name) / "test.sqlite")
        self.c = Chat(123, self.db)
        self.c.address = DEMO
        self.l, self.v = Mock(), Mock()
        self.l.resolve.return_value = (1453, DEMO)
        self.l.search.return_value = [LROW, dict(LROW, id=3, price=102)]
        self.l.details.return_value = dict(LROW, ean=E)
        self.v.search.return_value = [VROW]
        self.v.call.return_value = VROW
        self.c.market.clients = {LENTA: self.l, VV: self.v}
        self.c.message("молоко 3,2% 2 л")

    def click(self, cmd):
        return self.c.click(self.c.version + ":" + cmd)

    def test_review_and_share(self):
        self.assertIn("199,98", self.click("view:0").text)
        self.l.share.assert_not_called()
        self.l.share.return_value = "https://lenta.com/basket/"
        self.assertIn("url", keyboard(self.click("share:0"))["inline_keyboard"][0][0])
        self.l.share.assert_called_once_with({1: 2})

    def test_failed_store(self):
        self.l.resolve.side_effect = StoreError("нет магазина")
        summary = self.c.message("молоко 3,2% 2 л").text
        self.assertIn("нет магазина", summary)
        self.assertNotIn("дешевле", summary)
        self.assertFalse(self.c.baskets[1].issue)

    def test_generic_query_shows_choices_before_comparison(self):
        self.l.search.return_value = [LROW, dict(LROW, id=3, name="Молоко 2,5% 1л", price=102)]
        previous = self.c.version
        preview = self.c.message("два литра молока")
        self.assertIn("молоко · 2 л", preview.text)
        self.assertIn("Молоко 2,5%", preview.text)
        self.assertNotIn("дешевле", preview.text)
        with self.assertRaises(ValueError):
            self.c.click(previous + ":share:0")
        with self.assertRaises(ValueError):
            self.click("share:0")
        self.assertIn("✓Л2", self.click("pick:0:0:1").text)
        self.assertIn("Сборы, доставка и минимум", self.click("accept").text)
        self.assertEqual(self.c.baskets[0].quantities, {3: 2})

    def test_generic_queries_offer_next_line_and_show_unavailable_store(self):
        bread = dict(LROW, id=4, name="Хлеб ржаной 400 г", package="400 г")
        self.l.search.side_effect = lambda query, _: [LROW] if query == "молоко" else [bread]
        self.v.search.side_effect = StoreError("HTTP 429")
        self.assertIn("HTTP 429", self.c.message("молоко; хлеб").text)
        self.assertIn("Хлеб ржаной", self.click("accept").text)
        result = self.click("accept").text
        self.assertIn("неполная корзина", result)
        self.assertIn("HTTP 429", result)

    def test_rate_limit_stops_store(self):
        self.v.search.reset_mock()
        self.v.search.side_effect = StoreError("HTTP 429")
        self.c.message("молоко,хлеб,сыр")
        self.v.search.assert_called_once()
        self.assertEqual(len(self.c.baskets[1].choices), 3)
        self.assertEqual(self.c.baskets[1].errors, dict.fromkeys(range(3), "HTTP 429"))
        summary = self.click("accept").text
        self.assertIn("ВкусВилл · не удалось проверить 3 поз. (HTTP 429)", summary)
        self.assertIn("Лента · не найдены подходящие товары", summary)

    def test_approved_change_invalidates_old_keyboard(self):
        old = self.c.version
        self.click("pick:0:0:1")
        self.assertEqual(self.c.baskets[0].subtotal, 20400)
        with self.assertRaises(ValueError):
            self.c.click(old + ":share:0")
        self.l.share.assert_not_called()

    def test_ean(self):
        self.assertIn(E, self.click("ean:0").text)
        self.assertIn("один штрихкод", self.click("lines").text)
        self.v.call.assert_called_once_with("vkusvill_product_barcode", barcode=E)

    def test_fees_change_result(self):
        self.assertIn("Лента дешевле", self.c.summary().text)
        self.c.message("/fees 1 99 49 0")
        self.assertIn("ВкусВилл дешевле", self.c.message("/fees 2 0 0 0").text)
        self.assertNotIn("дешевле", self.c.message("/fees 1 99 49 500").text)

    def test_edit_line(self):
        self.c.message("молоко 3,2% 2 л, кефир 500 г")
        self.c.message("/edit 2 молоко 3,2% 1 л")
        self.assertEqual(self.c.baskets[0].quantities, {1: 3})

    def test_expiry(self):
        self.c.expires = 0
        self.assertIn("Обновите", self.click("share:0").text)
        self.l.share.assert_not_called()

    def test_saved_list_isolation(self):
        self.click("save")
        saved = self.db.saved(123)
        self.assertEqual(len(saved), 1)
        self.assertFalse(self.db.saved(124))
        with self.assertRaises(ValueError):
            self.db.load(124, saved[0][0], True)
        self.c.click("load:" + str(saved[0][0]))
        self.assertEqual(self.l.search.call_count, 2)
        self.c.click("delete:" + str(saved[0][0]))
        self.assertEqual(self.db.saved(123), [])

    def test_guest_draft_restores_the_selected_item_after_restart(self):
        self.click("pick:0:0:1")
        self.c.message("/fees 1 99 49 1500")
        old_share = self.click("view:0").keys[0][0][1]
        restarted = Chat(123, Lists(self.db.path))
        restarted.market.clients = {LENTA: self.l, VV: self.v}
        start = restarted.message("/start")
        self.assertIn("Продолжить · Лента · 1 поз.", start.keys[0][0][0])
        self.l.search.reset_mock()
        preview = restarted.click(start.keys[0][0][1])
        self.assertIn(DEMO, preview.text)
        self.assertIn("доставка 99 ₽", preview.text)
        self.l.search.assert_not_called()
        with self.assertRaises(ValueError):
            restarted.click(old_share)
        self.l.search.return_value = [dict(LROW, id=3, price=95), LROW]
        refreshed = restarted.click(preview.keys[0][0][1])
        self.assertEqual(restarted.baskets[0].quantities, {3: 2})
        self.assertIn("Цены изменились", refreshed.text)
        self.assertIsNone(restarted.baskets[0].fees)
        self.assertEqual(len(self.db.drafts(123)), 1)

    def test_disappearing_selection_requires_confirmation_of_substitute(self):
        self.click("pick:0:0:1")
        draft = self.db.drafts(123)[0]
        restarted = Chat(123, self.db)
        restarted.market.clients = {LENTA: self.l, VV: self.v}
        self.l.search.side_effect = StoreError("HTTP 429")
        preview = restarted.open_draft(draft.id)
        refreshed = restarted.click(preview.keys[0][0][1])
        self.assertIn("HTTP 429", refreshed.text)
        self.assertIn("Сохранённый товар", restarted.view(0).text)
        self.assertEqual(self.db.draft(123, draft.id).state["selected"][LENTA]["0"]["pid"], 3)
        self.l.search.side_effect = None
        self.l.search.return_value = [LROW]
        restarted.click(restarted.version + ":refresh")
        self.assertIsNone(restarted.baskets[0].at(0))
        restarted.click(restarted.version + ":pick:0:0:0")
        self.assertEqual(restarted.baskets[0].at(0).pid, 1)
        self.assertFalse(restarted.stale)

    def test_new_purchase_keeps_old_draft_and_deletion_is_owner_scoped(self):
        first = self.db.drafts(123)[0]
        self.c.message("молоко 3,2% 1 л")
        second, _ = self.db.drafts(123)
        other = Chat(124, self.db)
        self.assertFalse(self.db.drafts(124))
        with self.assertRaises(ValueError):
            other.click(f"draft:{first.id}")
        with self.assertRaises(DraftChanged):
            self.db.delete_draft(124, first.id, first.revision)
        confirmation = self.c.message("/clear")
        self.assertEqual(len(self.db.drafts(123)), 2)
        self.c.click(confirmation.keys[0][0][1])
        self.assertEqual([draft.id for draft in self.db.drafts(123)], [first.id])
        self.assertNotEqual(first.id, second.id)

    def test_draft_write_failure_can_be_retried_and_conflicts_do_not_overwrite(self):
        first = self.db.drafts(123)[0]
        with patch.object(self.db, "save_draft", side_effect=sqlite3.OperationalError):
            reply = self.click("pick:0:0:1")
        self.assertIn("Не сохранено", reply.text)
        self.assertEqual(self.db.draft(123, first.id).revision, first.revision)
        self.assertIn("Черновик сохранён", self.c.click("draft_retry").text)
        newest = self.db.draft(123, first.id)
        with self.assertRaises(DraftChanged):
            self.db.save_draft(123, first.body, first.address, first.state, first)
        self.assertEqual(self.db.draft(123, first.id), newest)

    def test_existing_database_keeps_saved_lists(self):
        path = Path(self.temp.name) / "old.sqlite"
        with sqlite3.connect(path) as old:
            old.execute(
                "CREATE TABLE lists (id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, body TEXT, UNIQUE(owner, body))"
            )
            old.execute("INSERT INTO lists(owner,body) VALUES (123,'молоко')")
        old.close()
        migrated = Lists(path)
        self.assertEqual(migrated.saved(123), [(1, "молоко")])
        self.assertEqual(migrated.drafts(123), [])

    def test_telegram_callbacks(self):
        bot = Telegram("fake", self.db)
        bot.api = Mock()
        msg = {"chat": {"type": "private", "id": 123}, "text": "/start"}
        bot.handle({"message": msg})
        self.assertIn("Agregatorik", bot.api.call_args.kwargs["text"])
        bot.handle(
            {"callback_query": {"id": "a", "from": {"id": 123}, "message": msg, "data": "sample"}}
        )
        self.assertIn("/address", bot.api.call_args.kwargs["text"])
        bot.api.reset_mock()
        bot.handle({"message": {"chat": {"type": "group", "id": 123}, "text": "сыр"}})
        bot.api.assert_not_called()

    def test_private_pilot(self):
        bot = Telegram("fake", self.db, {123})
        bot.api = Mock()
        msg = {"chat": {"type": "private", "id": 124}, "text": "сыр"}
        bot.handle({"message": msg})
        bot.api.assert_not_called()
        self.assertFalse(bot.chats)
        bot.handle({"message": dict(msg, text="/id")})
        self.assertIn("124", bot.api.call_args.kwargs["text"])
        msg["chat"]["id"] = 123
        bot.handle({"message": dict(msg, text="/start")})
        self.assertIn("Agregatorik", bot.api.call_args.kwargs["text"])

    def test_widget_flow_from_saved_purchase_and_old_refresh_is_rejected(self):
        bot = Telegram("fake", self.db, {123})
        bot.api = Mock(return_value={"message_id": 41})
        resumed = Chat(123, self.db)
        resumed.market.clients = {LENTA: self.l, VV: self.v}
        bot.chats[123] = (float("inf"), resumed)
        msg = {"chat": {"type": "private", "id": 123}, "text": "/widget"}
        bot.handle({"message": msg})
        self.assertIn("Сохранённая покупка", bot.api.call_args.kwargs["text"])
        key = bot.api.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        bot.handle({"callback_query": {"id": "resume", "from": {"id": 123}, "message": msg, "data": key}})
        self.assertEqual(bot.api.call_args.args, ("sendWidget",))
        data = bot.api.call_args.kwargs
        self.assertTrue(data["allow_queries"])
        self.assertNotIn("public_data", data)
        self.assertEqual(json.loads(data["chat_data"])["title"], "Сравнение корзин")
        selected = self.c.baskets[0].quantities

        def tap(action, version=None):
            query = {
                "id": "tap", "type": {"type": "data"}, "chat": msg["chat"], "from": {"id": 123},
                "message_id": 41, "data": f"{version or bot.widgets[123].version}:{action}",
            }
            bot.handle({"widget_query": query})

        bot.api.reset_mock()
        tap("view:0")
        self.assertEqual([call.args[0] for call in bot.api.call_args_list], [
            "answerWidgetQuery", "editMessageWidgetData",
        ])
        self.assertEqual(json.loads(bot.api.call_args.kwargs["chat_data"])["title"], LENTA)
        tap("back")
        self.assertEqual(json.loads(bot.api.call_args.kwargs["chat_data"])["title"], "Сравнение корзин")
        previous = bot.widgets[123].version
        self.l.search.reset_mock()
        tap("refresh")
        tap("refresh", previous)
        self.l.search.assert_called_once()
        self.assertEqual(bot.api.call_args.kwargs.get("data"), STALE)
        tap("buttons")
        self.assertNotIn(123, bot.widgets)
        self.assertNotIn(123, bot.widget_mode)
        self.assertEqual(resumed.baskets[0].quantities, selected)
        self.assertIn("sendMessage", [call.args[0] for call in bot.api.call_args_list])

    def test_widget_send_failure_uses_plain_buttons(self):
        bot = Telegram("fake", self.db)
        bot.chats[123] = (float("inf"), self.c)

        def api(method, **kwargs):
            if method == "sendWidget":
                raise TelegramError(400)
            return {}

        bot.api = Mock(side_effect=api)
        bot.handle({"message": {"chat": {"type": "private", "id": 123}, "text": "/widget"}})
        self.assertEqual(bot.api.call_args.args, ("sendMessage",))
        self.assertIn("Сравнить по позициям", str(bot.api.call_args.kwargs["reply_markup"]))
        self.assertNotIn(123, bot.widget_mode)

    def test_widget_rejects_another_sender_or_message(self):
        bot = Telegram("fake", self.db)
        bot.chats[123] = (float("inf"), self.c)
        bot.api = Mock(return_value={"message_id": 41})
        bot.publish_widget(123, self.c, self.c.summary())
        query = {
            "id": "tap", "type": {"type": "data"}, "chat": {"type": "private", "id": 123},
            "message_id": 41, "data": bot.widgets[123].version + ":refresh",
        }
        bot.api.reset_mock()
        self.l.search.reset_mock()
        bot.handle({"widget_query": dict(query, **{"from": {"id": 124}})})
        bot.api.assert_not_called()
        bot.handle({"widget_query": dict(query, message_id=42, **{"from": {"id": 123}})})
        bot.api.assert_called_once_with("answerWidgetQuery", widget_query_id="tap", data=STALE)
        self.l.search.assert_not_called()

    def test_widget_only_sends_visible_page_and_fits_telegram_limits(self):
        self.c.message(";".join(["молоко 3,2% 2 л"] * 15))
        self.assertIn("TelegramWidget", template())
        reply = self.c.view(0)
        state = json.loads(widget_data(self.c, reply, "00112233", 7))
        self.assertEqual(len(state["rows"]), 1)
        self.assertTrue(state["rows"][0].startswith("15."))
        self.assertNotIn(DEMO, str(state))
        self.assertIn(["Предыдущие товары", "page:6"], state["actions"])

    def test_address_book_keeps_user_defaults_and_unlinks_removed_address(self):
        home = self.db.add_address(123, "Дом", "Москва, Тверская 13")
        work = self.db.add_address(123, "Работа", "Москва, Арбат 10")
        self.db.add_address(124, "Дом", home.value)
        self.db.rename_address(123, work.id, "Офис")
        self.db.set_primary_address(123, work.id)
        with self.assertRaises(ValueError):
            self.db.set_primary_address(124, work.id)
        self.assertTrue(self.db.addresses(124)[0].primary)
        resumed = Chat(123, Lists(self.db.path))
        resumed.market.clients = {LENTA: self.l, VV: self.v}
        resumed.message("молоко 3,2% 2 л")
        self.assertEqual(resumed.address, work.value)
        self.assertEqual(resumed.draft.state["address_id"], work.id)
        resumed.message("/fees 1 11 22 0")
        other = self.db.save_draft(124, "молоко", work.value, {"selected": {}, "store": ""})
        stale = resumed.click(f"address:confirm:{work.id}").keys[0][0][1]
        resumed.click(f"address:show:{work.id}")
        self.assertIn("устарело", resumed.click(stale).text)
        key = resumed.click(f"address:confirm:{work.id}").keys[0][0][1]
        self.assertEqual(self.db.address(123, work.id).label, "Офис")
        resumed.click(key)
        updated = self.db.draft(123, resumed.draft.id)
        self.assertEqual((updated.address, updated.body), ("", "молоко 3,2% 2 л"))
        self.assertEqual(updated.state["selected"][LENTA]["0"]["pid"], LROW["id"])
        self.assertNotIn("fees", updated.state)
        self.assertEqual(self.db.draft(124, other.id).address, work.value)
        self.assertIn("Адрес ещё не выбран", Chat(123, self.db).open_draft(updated.id).text)

    def test_guided_fee_input_distinguishes_zero_and_unknown(self):
        self.assertIn("Для какой сети", self.c.click("fees").text)
        flow = self.click("fee:0")
        self.assertIn("доставка", flow.prompt)
        self.c.input.message_id = 50
        outcome = self.c.message("0", prompt_id=50)
        self.assertIn("остальных сборов", outcome.prompt)
        self.assertIn("вопрос уже закрыт", self.c.message("240", prompt_id=50).text)
        self.c.click(outcome.keys[0][0][1])
        self.c.input.message_id = 52
        summary = self.c.message("100", prompt_id=52)
        self.assertEqual(self.c.baskets[0].fees, (0, None, 10000))
        self.assertIsNone(self.c.baskets[0].total)
        self.assertIn("доставка 0 ₽, сборы — неизвестно", summary.text)
        stored = self.db.draft(123, self.c.draft.id)
        self.assertEqual(stored.state["fees"][LENTA]["amounts"], [0, None, 10000])

    def test_telegram_guided_address_binds_replies_and_cancellation(self):
        bot = Telegram("fake", self.db)
        bot.chats[123] = (float("inf"), self.c)
        bot.api = Mock(return_value={"message_id": 60})
        chat = {"type": "private", "id": 123}
        bot.handle({"callback_query": {"id": "add", "from": {"id": 123}, "message": {"chat": chat}, "data": "address_add"}})
        first = bot.api.call_args.kwargs
        self.assertEqual(first["reply_markup"], {"force_reply": True})

        def typed(text, prompt, key):
            bot.handle({"message": {
                "chat": chat, "text": text,
                "reply_to_message": {"message_id": key, "text": prompt, "from": {"is_bot": True}},
            }})

        bot.api.return_value = {"message_id": 61}
        typed("Дом", first["text"], 60)
        next_question = bot.api.call_args.kwargs["text"]
        self.assertIn("улицу", next_question)
        typed("Тверская 13, кв. 8", next_question, 61)
        self.assertFalse(self.db.addresses(123))
        typed("Тверская 13", next_question, 61)
        self.assertEqual(self.db.addresses(123)[0].value, "Москва, Тверская 13")
        self.c.click("address_add")
        self.c.input.message_id = 62
        self.c.message("/cancel")
        self.l.search.reset_mock()
        typed("Работа", first["text"], 62)
        self.l.search.assert_not_called()
        self.assertIn("вопрос уже закрыт", bot.api.call_args.kwargs["text"])

    def test_limit(self):
        self.c.message(";".join(["молоко 3,2% 2 л"] * 15))
        self.assertLess(len(self.c.view(0).text), 4096)
        for row in self.c.by_line().keys:
            for _, data in row:
                self.assertLessEqual(len(data.encode()), 64)
