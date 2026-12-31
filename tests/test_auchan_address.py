"""Small public store-directory projections and synthetic delivery responses."""

from unittest import TestCase
from unittest.mock import patch

from agregatorik.auchan import AuchanClient
from agregatorik.auchan_address import AuchanDelivery, _address_pattern, nearest_catalog
from agregatorik.model import parse
from agregatorik.service import Market
from agregatorik.stores import StoreError
from tests.test_auchan import MILK, page


ADDRESS = "Москва, Тверская улица, 13"
OTHER = "Москва, проспект Вернадского, 86"
NEAR = {"id": 82, "external_id": "703", "name": "АШАН Сити Марьина Роща",
        "region": {"id": 3}, "services": [{"name": "Доставка товара"}],
        "latitude": "55.803664", "longitude": "37.619309"}
FAR = {**NEAR, "name": "АШАН Гагаринский", "external_id": "032",
       "latitude": "55.707181", "longitude": "37.590899"}
CARD = {"code": "banany_ves", "stock": {"storeId": 703, "qty": 10, "shops": [
    {"name": "Беляево", "id": 60, "applied": False},
    {"name": "Марьина Роща", "id": 30, "applied": True, "qty": 10},
]}}


class AddressTests(TestCase):
    def test_exact_house_and_private_data(self):
        for place in ("Тверская 13", "ул. Тверская, д. 13", ADDRESS):
            self.assertRegex(ADDRESS, _address_pattern(place))
            label = _address_pattern(place, header=True)
            self.assertRegex(f"Доставка: {ADDRESS}", label)
            for mode in ("Доставка недоступна", "Доставка и оплата", "Самовывоз", ""):
                self.assertNotRegex(f"{mode} {ADDRESS}", label)
        pattern = _address_pattern("Москва, Тверская улица, 13, корпус 2, строение 1")
        self.assertRegex("Москва, ул. Тверская, д. 13к2с1", pattern)
        for label in ("Москва, Тверская, 13", "Москва, Тверская, 13к2с10", "Тула, Тверская, 13к2с1"):
            self.assertNotRegex(label, pattern)
        with patch("agregatorik.auchan_address._read_json") as read:
            with self.assertRaises(StoreError):
                nearest_catalog(ADDRESS + ", кв. 6")
            with self.assertRaises(StoreError):
                AuchanDelivery(None).resolve(ADDRESS + ", домофон 65")
            read.assert_not_called()

    @patch("agregatorik.auchan_address.geocode_moscow", return_value=(55.7612482, 37.6080742, ADDRESS))
    @patch("agregatorik.auchan_address._read_json")
    def test_nearest_is_separate_and_not_shareable(self, read, geocode):
        close = {**NEAR, "latitude": 55.761, "longitude": 37.608}
        read.side_effect = [[FAR, {**close, "services": []}, {**close, "region": {"id": 5}},
                             {**close, "name": "АТАК"}, {**close, "latitude": "NaN"}, NEAR], CARD]
        client, note = nearest_catalog(ADDRESS)
        self.assertIn("4,77 км", note)
        self.assertIn("доставка по адресу не подтверждена", note)
        self.assertEqual((client.merchant_id, client.store_id), (703, 30))
        self.assertEqual(read.call_args_list[0].args, ("https://mobile.auchan.ru/api/stores",))
        self.assertEqual(read.call_args_list[1].args,
                         ("https://www.auchan.ru/v1/catalog/product-detail?code=banany_ves&merchantId=703",))
        geocode.assert_called_once_with(ADDRESS)
        market = Market(auchan_pilot_client=client)
        with patch.object(client, "_read", return_value=page({**MILK, "stock": {**MILK["stock"], "storeId": 30}})):
            basket = market.search_store("auchan", parse("молоко"))
        self.assertEqual(basket.subtotal, 9999)
        self.assertNotIn("auchan", market.resolved_stores)
        with self.assertRaisesRegex(StoreError, "не подтверждена"):
            market.share(basket, auchan_browser=object())

    @patch("agregatorik.auchan_address.geocode_moscow", return_value=(55.76, 37.61, ADDRESS))
    def test_verified_directory_aliases_require_the_same_ids(self, _):
        for name, merchant, shop, label in (("Мой Ашан", 350, 112, "Супермаркет Московский"),
                                           ("Пушкино Акварель АШАН", 75, 59, "Пушкино")):
            row = {**NEAR, "name": name, "external_id": str(merchant)}
            selected = {"id": shop, "name": label, "applied": True}
            card = {"code": "banany_ves", "stock": {"storeId": merchant, "shops": [selected]}}
            with patch("agregatorik.auchan_address._read_json", side_effect=[[FAR, row], card]):
                client, _note = nearest_catalog(ADDRESS)
                self.assertEqual((client.merchant_id, client.store_id), (merchant, shop))
            selected["id"] = 18
            with patch("agregatorik.auchan_address._read_json", side_effect=[[row], card]), self.assertRaises(StoreError):
                nearest_catalog(ADDRESS)

    @patch("agregatorik.auchan_address.geocode_moscow", return_value=(55.76, 37.61, ADDRESS))
    def test_nearest_requires_a_confirmed_pair(self, _):
        for bad in ([], {}, [{**NEAR, "external_id": "0"}]):
            with patch("agregatorik.auchan_address._read_json", return_value=bad), self.assertRaises(StoreError):
                nearest_catalog(ADDRESS)
        for bad in ({"code": "wrong"}, {"stock": {**CARD["stock"], "storeId": 30}},
                    {"stock": {**CARD["stock"], "shops": []}},
                    {"stock": {**CARD["stock"], "shops": CARD["stock"]["shops"] * 2}}):
            with patch("agregatorik.auchan_address._read_json", side_effect=[[NEAR], {**CARD, **bad}]):
                with self.assertRaises(StoreError):
                    nearest_catalog(ADDRESS)

    def test_delivery_resolves_before_each_search_and_clears_failed_store(self):
        source = AuchanDelivery(None)
        market = Market(auchan_pilot_client=source)
        first = AuchanClient(merchant_id=703, store_id=30)
        second = AuchanClient(merchant_id=711, store_id=60)
        needs = parse("молоко; яйца")
        with patch.object(source, "resolve", side_effect=[(first, ADDRESS), (second, OTHER), StoreError("HTTP 403")]), \
                patch.object(first, "search", return_value=[]) as a, patch.object(second, "search", return_value=[]) as b:
            for address, sid in ((ADDRESS, 30), (OTHER, 60)):
                self.assertFalse(market.search_store("auchan", needs, address=address).errors)
                self.assertEqual(market.resolved_stores["auchan"], (sid, address))
            failed = market.search_store("Ашан", needs, address=ADDRESS)
            self.assertEqual(failed.errors, {0: "HTTP 403", 1: "HTTP 403"})
            self.assertEqual(failed.selected, [])
            self.assertNotIn("auchan", market.resolved_stores)
            self.assertEqual((a.call_count, b.call_count), (2, 2))
            with self.assertRaises(ValueError):
                market.search_store("auchan", needs)
            self.assertNotIn("auchan", market.adapters)
