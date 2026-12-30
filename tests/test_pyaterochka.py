"""Reconstructed fixtures from research/x5-live-api-2026-12-22.md.

Numeric values and PLUs are from the observed delivery catalog. The minimal
JSON envelopes and synthetic photo URL are reconstructed, not raw captures.
"""

import io
import json
from dataclasses import replace
from email.message import Message
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError
from urllib.request import Request
from urllib.parse import parse_qs, urlsplit

from agregatorik.model import Basket, parse
from agregatorik.pyaterochka import PyaterochkaCatalogAdapter, PyaterochkaClient, normalize_offer
from agregatorik.service import Market
from agregatorik.stores import STORES, StoreError
from agregatorik.x5_pilot import CamoufoxCatalogOpener, CamoufoxGuestClient, CamoufoxPilotClient


ADDRESS = "Москва, Тверская улица, 13"
PHOTO = "https://cdn.5ka.ru/catalog/809.jpg"


def geocode(address=ADDRESS, precision="exact", pos="37.609056 55.76135"):
    return {"response": {"GeoObjectCollection": {"featureMember": [{"GeoObject": {
        "Point": {"pos": pos}, "metaDataProperty": {"GeocoderMetaData": {
            "precision": precision, "Address": {"formatted": "Россия, " + address},
        }},
    }}]}}}


def product(plu, name, regular, limit, *, maximum=None, step="1", weighted=False, discount=None, threshold=None):
    data = {"plu": plu, "name": name, "uom": "KGM" if weighted else "PCE", "step": step,
            "prices": {"regular": regular}, "is_available": True, "stock_limit": limit,
            "max_qty_per_order": maximum}
    if weighted:
        data.update(min_weight=step, initial_weight_step=step)
    if discount is not None:
        data["prices"]["cpd_promo_price"] = discount
        data["promo"] = {"rebate": {"units_to_activate": threshold}}
    return data


MILK = product(2111189, "Молоко Красная Цена 1,5%, 970 мл", "66.99", "51", maximum=10)
PROMO = product(4412934, "Молоко Лебедяньмолоко 2,5%, 975 мл", "99.99", "29", discount="79.99", threshold=3)
SUGAR = product(3230933, "Сахар белый песок, 1 кг", "84.99", "170", maximum=5)
BANANA = product(809, "Бананы Global Village", "174.99", "81.72", step="0.7", weighted=True)
BANANA["image_links"] = {"normal": [PHOTO]}
BANANA_DETAIL = {**BANANA, "prices": [{"placement_type": "regular_primary", "value": "174.99"}], "ingredients": "бананы"}
PROMO_DETAIL = {**PROMO, "prices": [{"placement_type": "promotional_primary", "value": "79.99"},
                                   {"placement_type": "price_signature", "value": "от 3 шт"},
                                   {"placement_type": "regular_secondary", "value": "99.99"}]}


class JsonResponse(io.BytesIO):
    def __init__(self, value, content_type="application/json"):
        super().__init__(json.dumps(value).encode())
        self.headers = Message()
        self.headers["Content-Type"] = content_type


class FixtureOpener:
    def __init__(self, *, code="34JW", geocoded=None, error_code=None, search_error=None):
        self.code = code
        self.geocoded = geocoded or geocode()
        self.error_code = error_code
        self.search_error = search_error
        self.calls = []

    def open(self, req, timeout):
        url = urlsplit(req.full_url)
        params = parse_qs(url.query)
        self.calls.append((url.path, params))
        if self.error_code:
            raise HTTPError(req.full_url, self.error_code, "blocked", None, None)
        if url.path.endswith("/geocode/"):
            return JsonResponse(self.geocoded)
        if url.path.endswith("/stores/"):
            return JsonResponse({"sap_code": self.code, "has_delivery": True})
        if url.path.endswith("/search"):
            if self.search_error:
                raise HTTPError(req.full_url, self.search_error, "blocked", None, None)
            rows = {"молоко": [MILK, PROMO], "сахар": [SUGAR], "бананы": [BANANA]}.get(params["q"][0], [])
            offset = int(params["offset"][0])
            limit = int(params["limit"][0])
            return JsonResponse({"products": rows[offset:offset + limit], "categories": []})
        if url.path.endswith("/809"):
            return JsonResponse(BANANA_DETAIL)
        if url.path.endswith("/4412934"):
            return JsonResponse(PROMO_DETAIL)
        raise AssertionError(url.path)


def adapter(opener=None):
    return PyaterochkaCatalogAdapter(STORES["5ka"], PyaterochkaClient(opener or FixtureOpener()))


class PyaterochkaTests(TestCase):
    def test_paginated_search_keeps_later_products_and_category_ids(self):
        shop = adapter()
        store_id, _ = shop.resolve(ADDRESS)
        first = {"products": [PROMO], "categories": [{"id": "251C51947", "name": "Молоко"}]}
        second = {"products": [PROMO, MILK], "categories": [{"id": "251C56130", "name": "Молоко"}]}
        pages = [first, second, {"products": []}]
        with patch.object(shop.client, "_get", side_effect=pages) as get:
            result = shop.client.search("молоко", store_id)
        self.assertEqual([call.kwargs["offset"] for call in get.call_args_list], [0, 1, 3])
        self.assertEqual(result["products"], [PROMO, MILK])
        self.assertEqual([row["id"] for row in result["categories"]], ["251C51947", "251C56130"])
        with patch.object(shop.client, "_get", side_effect=pages):
            offers = shop.offers(parse("молоко 1 уп")[0], store_id)
        self.assertEqual([offer.pid for offer in offers], [2111189, 4412934])
        with patch.object(shop.client, "_get", return_value=first):
            with self.assertRaisesRegex(StoreError, "повторила товары"):
                shop.client.search("молоко", store_id)

    def test_category_routes_use_resolved_store(self):
        shop = adapter()
        store_id, _ = shop.resolve(ADDRESS)
        tree = [{"id": "251C51940", "categories": [{"id": "251C51941"}]}]
        page = {"parent_id": "251C51941", "products": [MILK]}
        with patch.object(shop.client, "_get", side_effect=[tree, page]) as get:
            self.assertEqual(shop.categories(store_id), tree)
            self.assertEqual(shop.category_products("251C51947", store_id), page)
            with self.assertRaises(StoreError):
                shop.category_products("../search", store_id)
            with self.assertRaises(StoreError):
                shop.categories("38HR")
        categories, products = get.call_args_list
        self.assertTrue(categories.args[0].endswith("/stores/34JW/categories"))
        self.assertEqual(categories.kwargs["include_subcategories"], 1)
        self.assertTrue(products.args[0].endswith("/stores/34JW/categories/251C51947/products"))
        self.assertTrue(all(call.kwargs["mode"] == "delivery" for call in get.call_args_list))

    def test_address_search_detail_photo_and_absent_product(self):
        opener = FixtureOpener()
        shop = adapter(opener)
        store_id, _ = shop.resolve(ADDRESS)
        self.assertEqual(store_id, "34JW")
        self.assertEqual(opener.calls[1][1], {"lat": ["55.76135"], "lon": ["37.609056"]})
        need = parse("бананы 1 кг")[0]
        offer = shop.offers(need, store_id)[0]
        self.assertEqual((offer.pid, offer.count, offer.amount, offer.cost), (809, 1.4, 1400, 24499))
        self.assertEqual(shop.detail_offer(need, 809, store_id), offer)
        self.assertEqual(shop.photo(809, store_id), PHOTO)
        self.assertEqual(shop.offers(parse("абракадабраqxz719 1 уп")[0], store_id), [])
        with self.assertRaises(StoreError):
            shop.offers(need, "35JV")
        self.assertTrue(all("34JW" in path for path, _ in opener.calls[2:]))
        self.assertEqual(opener.calls[2][1]["mode"], ["delivery"])

    def test_exact_address_required_and_sessions_are_isolated(self):
        first = adapter()
        second_address = "Москва, улица Покрышкина, 4"
        second = adapter(FixtureOpener(code="35JV", geocoded=geocode(second_address, pos="37.49 55.66")))
        self.assertEqual(first.resolve(ADDRESS)[0], "34JW")
        self.assertEqual(second.resolve(second_address)[0], "35JV")
        self.assertEqual(first.store_id, "34JW")
        with self.assertRaises(StoreError):
            first.resolve(second_address)
        self.assertIsNone(first.store_id)
        with self.assertRaises(StoreError):
            adapter(FixtureOpener(geocoded=geocode(precision="near"))).resolve(ADDRESS)

    def test_piece_limits_and_aggregate_limits(self):
        milk = normalize_offer(parse("молоко 1 уп")[0], MILK)
        self.assertEqual((milk.cost, milk.amount, milk.stock, milk.stock_limit, milk.max_qty_per_order), (6699, 970, None, 51, 10))
        self.assertIsNone(normalize_offer(parse("молоко 11 уп")[0], MILK))
        self.assertIsNone(normalize_offer(parse("сахар 6 уп")[0], SUGAR))
        needs = parse("сахар 3 уп; сахар 3 уп")
        offer = normalize_offer(needs[0], SUGAR)
        self.assertEqual(Basket("5ka", needs, [[offer], [offer]]).issue, "превышено доступное количество")
        self.assertIsNone(normalize_offer(parse("молоко 1 уп")[0], {**MILK, "stock_limit": "0"}))
        self.assertIsNone(normalize_offer(parse("молоко 1 уп")[0], {**MILK, "is_available": False}))

    def test_promotion_search_and_detail_and_shared_quantity(self):
        for count, expected in ((1, 9999), (2, 19998), (3, 23997)):
            need = parse(f"молоко {count} уп")[0]
            search = normalize_offer(need, PROMO)
            self.assertEqual(search, normalize_offer(need, PROMO_DETAIL))
            self.assertEqual(search.cost, expected)
            self.assertEqual((search.regular_unit_cost, search.promo_unit_cost, search.promo_min_qty), (9999, 7999, 3))
        needs = parse("молоко 1 уп; молоко 2 уп")
        offers = [normalize_offer(need, PROMO) for need in needs]
        basket = Basket("5ka", needs, [[item] for item in offers])
        self.assertEqual(basket.subtotal, 23997)
        basket.picks[1] = None
        self.assertEqual(basket.subtotal, 9999)
        unknown = normalize_offer(needs[0], {**PROMO, "promo": None})
        self.assertEqual(unknown.cost, 9999)
        self.assertIsNone(unknown.promo_min_qty)
        loyalty = {**PROMO_DETAIL, "prices": [{"placement_type": "loyalty", "value": 50},
                                              {"placement_type": "regular_primary", "value": 100}]}
        self.assertEqual(normalize_offer(needs[1], loyalty).cost, 20000)
        two = product(4285376, "Молоко Из Молока Нашей Дойки, 430 мл", "59.99", "10", discount="53.99", threshold=2)
        self.assertEqual(normalize_offer(parse("молоко 1 уп")[0], two).cost, 5999)
        self.assertEqual(normalize_offer(parse("молоко 2 уп")[0], two).cost, 10798)
        ambiguous = {**PROMO, "prices": {**PROMO["prices"], "discount": "85.99"}}
        self.assertEqual(normalize_offer(parse("молоко 3 уп")[0], ambiguous).cost, 29997)

    def test_detail_updates_price_and_rejects_mismatched_article(self):
        class ChangedDetail(FixtureOpener):
            def open(self, req, timeout):
                if req.full_url.split("?")[0].endswith("/809"):
                    return JsonResponse({**BANANA_DETAIL, "prices": [{"placement_type": "regular_primary", "value": "180.00"}]})
                return super().open(req, timeout)
        shop = adapter(ChangedDetail())
        store_id, _ = shop.resolve(ADDRESS)
        need = parse("бананы 1 кг")[0]
        self.assertEqual(shop.offers(need, store_id)[0].cost, 24499)
        self.assertEqual(shop.detail_offer(need, 809, store_id).cost, 25200)
        with patch.object(shop.client, "details", return_value={**BANANA_DETAIL, "plu": 123}):
            with self.assertRaises(StoreError):
                shop.detail_offer(need, 809, store_id)
        with patch.object(shop.client, "details", return_value={**BANANA_DETAIL, "image_links": {"normal": ["https://example.com/image.jpg"]}}):
            self.assertEqual(shop.photo(809, store_id), "")

    def test_photo_accepts_only_the_exact_x5static_cdn_over_https(self):
        shop = adapter(FixtureOpener())
        store_id, _ = shop.resolve(ADDRESS)
        path = "/product/1157089-main/320x320.jpeg"
        for origin, allowed in (
            ("https://catalog-images.x5static.net", True),
            ("http://catalog-images.x5static.net", False),
            ("https://other.x5static.net", False),
            ("https://catalog-images.x5static.net.example.com", False),
        ):
            with self.subTest(origin=origin):
                photo = origin + path
                row = {**BANANA_DETAIL, "image_links": {"small": [photo]}}
                with patch.object(shop.client, "details", return_value=row):
                    self.assertEqual(shop.photo(809, store_id), photo if allowed else "")

    def test_weight_step_minimum_and_unknown_availability(self):
        for step, expected in (("0.6", 1200), ("0.7", 1400), ("1.2", 1200), ("3", 3000)):
            row = {**BANANA, "step": step, "min_weight": step, "initial_weight_step": step}
            offer = normalize_offer(parse("бананы 1 кг")[0], row)
            self.assertEqual(offer.amount, expected)
            self.assertEqual(offer.sale_step, float(step))
        row = {**BANANA, "step": "0.6", "min_weight": "1.1", "initial_weight_step": "0.5"}
        self.assertEqual(normalize_offer(parse("бананы 100 г")[0], row).amount, 1100)
        need = parse("бананы 1 кг")[0]
        unknown = normalize_offer(need, {**BANANA, "is_available": None, "stock_limit": "bad"})
        self.assertIsNone(unknown.available)
        self.assertIsNone(unknown.stock_limit)
        self.assertEqual(Basket("5ka", [need], [[unknown]]).issue, "наличие не подтверждено")
        self.assertIsNone(normalize_offer(need, {**BANANA, "stock_limit": "1.3"}))
        sugar = product(4432530, "Сахар свекловичный весовой", "57.99", "66", maximum=12, step="3", weighted=True)
        self.assertEqual(normalize_offer(parse("сахар 10 кг")[0], sugar).count, 12)
        self.assertIsNone(normalize_offer(parse("сахар 13 кг")[0], sugar))

    def test_invalid_json_and_html_are_failures_not_empty_catalogs(self):
        opener = FixtureOpener()
        client = PyaterochkaClient(opener)
        with patch.object(opener, "open", return_value=JsonResponse({}, "text/html")):
            with self.assertRaisesRegex(StoreError, "не в формате JSON"):
                client.search("молоко", "34JW")
        invalid = JsonResponse({})
        invalid.seek(0)
        invalid.write(b"{")
        invalid.truncate()
        invalid.seek(0)
        with patch.object(opener, "open", return_value=invalid):
            with self.assertRaisesRegex(StoreError, "Некорректный JSON"):
                client.search("молоко", "34JW")
        with self.assertRaisesRegex(StoreError, "HTTP 429"):
            PyaterochkaClient(FixtureOpener(error_code=429)).search("молоко", "34JW")
        shop = adapter(opener)
        store_id, _ = shop.resolve(ADDRESS)
        with patch.object(shop.client, "search", return_value={"categories": []}):
            with self.assertRaises(StoreError):
                shop.offers(parse("молоко 1 уп")[0], store_id)

    def test_market_refusal_and_fixture_only_activation(self):
        needs = parse("молоко 1 уп; сахар 1 уп")
        with self.assertRaises(StoreError):
            Market().search_store("5ka", needs, address=ADDRESS)
        pilot = Market(pyaterochka_pilot_client=PyaterochkaClient(FixtureOpener()))
        basket = pilot.search_store("5ka", needs, address=ADDRESS)
        self.assertEqual(basket.errors, {})
        self.assertEqual(basket.at(0).pid, 2111189)
        with self.assertRaises(StoreError):
            Market().search_store("5ka", needs, address=ADDRESS)
        # Enable only within this fixture test; the real registry stays disabled.
        with patch.dict(STORES, {"5ka": replace(STORES["5ka"], live_search=True)}):
            market = Market()
            market.clients[STORES["5ka"].label] = PyaterochkaClient(FixtureOpener())
            basket = market.search_store("5ka", needs, address=ADDRESS)
            self.assertEqual(basket.errors, {})
            self.assertEqual(basket.at(0).pid, 2111189)
            self.assertEqual(basket.at(1).pid, 3230933)
            market.clients[STORES["5ka"].label] = PyaterochkaClient(FixtureOpener(error_code=403))
            blocked = market.search_store("5ka", needs, address=ADDRESS)
            self.assertEqual(blocked.errors, {0: "HTTP 403", 1: "HTTP 403"})
            self.assertEqual(blocked.choices, [[], []])
            opener = FixtureOpener(search_error=403)
            market.clients[STORES["5ka"].label] = PyaterochkaClient(opener)
            failed = market.search_store("5ka", needs, address=ADDRESS)
            self.assertEqual(failed.errors, {0: "HTTP 403", 1: "HTTP 403"})
            self.assertEqual(sum(path.endswith("/search") for path, _ in opener.calls), 1)
        self.assertFalse(STORES["5ka"].live_search)

    def test_browser_opener_enforces_catalog_scope_and_final_url(self):
        page = Mock()
        opener = CamoufoxCatalogOpener(page, RuntimeError)
        cart = Request("https://5d.5ka.ru/api/orders/v3/orders/")
        catalog = Request("https://5d.5ka.ru/api/catalog/v3/stores/34JW/search?q=milk")
        for req in (cart, Request(catalog.full_url, method="POST")):
            with self.assertRaises(StoreError):
                opener.open(req, timeout=1)
        page.goto.assert_not_called()
        response = page.goto.return_value
        response.url = catalog.full_url.replace("q=milk", "q=bread")
        with self.assertRaises(StoreError):
            opener.open(catalog, timeout=1)
        response.body.assert_not_called()
        response.url = catalog.full_url
        response.header_value.side_effect = {"content-type": "application/json",
                                             "content-length": None}.get
        response.body.return_value = b'{"products":[]}'
        with opener.open(catalog, timeout=1) as body:
            self.assertEqual(json.load(body), {"products": []})

    def test_browser_store_resolution_requires_account_and_selected_address(self):
        page = MagicMock()
        response = page.expect_response.return_value.__enter__.return_value.value
        response.header_value.return_value = "application/json"
        response.json.return_value = {"sap_code": "34JW", "has_delivery": True}
        page.locator.return_value.count.return_value = 1
        client = CamoufoxPilotClient(page, RuntimeError)
        self.assertEqual(client.resolve_delivery(ADDRESS), ("34JW", ADDRESS))
        page.get_by_role.return_value.first.wait_for.side_effect = RuntimeError
        with self.assertRaises(StoreError):
            client.resolve_delivery(ADDRESS)
        page.get_by_role.return_value.first.wait_for.side_effect = None
        page.locator.return_value.count.return_value = 0
        with self.assertRaisesRegex(StoreError, "не подтвердила вход"):
            client.resolve_delivery(ADDRESS)

    def test_guest_client_resolves_only_in_guest_context(self):
        page = MagicMock()
        response = page.expect_response.return_value.__enter__.return_value.value
        response.header_value.return_value = "application/json"
        response.json.return_value = {"sap_code": "34JW", "has_delivery": True}
        page.locator.return_value.count.return_value = 0
        page.get_by_text.return_value.first.is_visible.return_value = False
        client = CamoufoxGuestClient(page, RuntimeError)
        with patch.object(client, "_choose_address") as choose:
            page.get_by_role.return_value.first.is_visible.return_value = False
            self.assertEqual(client.resolve_delivery(ADDRESS), ("34JW", ADDRESS))
            choose.assert_called_once_with(ADDRESS)
            self.assertEqual(page.get_by_role.return_value.first.wait_for.call_count, 2)
            page.locator.return_value.count.return_value = 1
            with self.assertRaisesRegex(StoreError, "обнаружен вход X5"):
                client.resolve_delivery(ADDRESS)
            choose.assert_called_once_with(ADDRESS)
        address_label = page.get_by_role.call_args.kwargs["name"]
        self.assertIsNotNone(address_label.fullmatch("Тверская улица, 13"))
        self.assertIsNone(address_label.fullmatch("Тверская улица, 130"))
        self.assertIsNone(address_label.fullmatch("Тверская улица, 13, корпус 2"))

    def test_guest_client_reports_verification_instead_of_address_error(self):
        for prompt_visibility in ([True], [False, True]):
            with self.subTest(prompt_visibility=prompt_visibility):
                page = MagicMock()
                page.goto.return_value.status = 200
                page.locator.return_value.count.return_value = 0
                page.get_by_role.return_value.first.is_visible.return_value = False
                verification = Mock()
                verification.first.is_visible.side_effect = prompt_visibility
                block = Mock()
                block.first.is_visible.return_value = False
                page.get_by_text.side_effect = lambda text, *, exact=False: verification if exact else block
                client = CamoufoxGuestClient(page, RuntimeError)
                with patch.object(client, "_choose_address", side_effect=RuntimeError) as choose:
                    with self.assertRaisesRegex(StoreError, "Пятёрочка запросила проверку браузера"):
                        client.resolve_delivery(ADDRESS)
                    self.assertEqual(choose.call_count, len(prompt_visibility) - 1)
                page.expect_response.assert_not_called()

    def test_guest_client_reports_access_block_after_successful_navigation(self):
        page = MagicMock()
        page.goto.return_value.status = 200
        page.locator.return_value.count.return_value = 0
        page.get_by_role.return_value.first.is_visible.return_value = False
        verification = Mock()
        verification.first.is_visible.return_value = False
        block = Mock()
        block.first.is_visible.side_effect = [False, True]
        page.get_by_text.side_effect = lambda text, *, exact=False: verification if exact else block
        client = CamoufoxGuestClient(page, RuntimeError)
        with patch.object(client, "_choose_address", side_effect=RuntimeError):
            with self.assertRaisesRegex(StoreError, "Пятёрочка ограничила доступ к гостевой странице"):
                client.resolve_delivery(ADDRESS)
        page.expect_response.assert_not_called()
