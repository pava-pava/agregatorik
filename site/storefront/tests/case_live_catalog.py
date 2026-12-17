from unittest.mock import patch

from django.test import Client, TestCase

from agregatorik.stores import LENTA, StoreError, VV
from storefront.models import Purchase


class PublicCatalogTests(TestCase):
    endpoint = "/catalog/vkusvill/"

    @patch("storefront.services.live_search.Client")
    def test_public_cards_use_store_fields_and_send_only_the_query(self, make_client):
        source = make_client.return_value
        source.search.return_value = [{
            "id": 36296, "name": "Молоко 2,5%, 900&nbsp;мл",
            "price": {"current": 100, "currency": "RUB", "discount_info": "По карте"},
            "weight": {"value": 0.9, "unit": "кг"}, "available_quantity": 5,
        }, {
            "id": 2, "name": "Развесной товар", "unit": "кг",
            "price": {"current": 160.5, "currency": "RUB"},
        }]
        response = self.client.post(self.endpoint, {"q": "  молоко  ", "address": "Москва"})
        self.assertEqual(response.status_code, 200)
        make_client.assert_called_once_with(VV)
        source.search.assert_called_once_with("молоко", include_images=True)
        self.assertEqual(response.json(), {"items": [{
            "id": 36296, "name": "Молоко 2,5%, 900 мл", "price": "100 ₽",
            "pack": "", "condition": "По карте",
        }, {
            "id": 2, "name": "Развесной товар", "price": "160,5 ₽/кг",
            "pack": "", "condition": "",
        }]})

    @patch("storefront.views.search_public_vkusvill")
    def test_network_failure_can_be_retried_and_empty_is_success(self, search):
        search.side_effect = [StoreError("HTTP 429"), []]
        self.assertEqual(self.client.post(self.endpoint, {"q": "сахар"}).status_code, 502)
        retry = self.client.post(self.endpoint, {"q": "сахар"})
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json(), {"items": []})

    @patch("storefront.views.search_public_vkusvill")
    def test_scope_and_revision_are_checked_before_and_after_the_query(self, search):
        self.client.post("/", {"text": "Яйца 10 шт", "address": "Тверская, 13"})
        purchase = Purchase.objects.get()
        data = {"q": "молоко", "purchase_id": purchase.pk, "revision": purchase.revision}
        self.assertEqual(Client().post(self.endpoint, data).status_code, 409)
        search.assert_not_called()

        def change_list(_query):
            Purchase.objects.filter(pk=purchase.pk).update(revision=purchase.revision + 1)
            return []

        search.side_effect = change_list
        self.assertEqual(self.client.post(self.endpoint, data).status_code, 409)
        search.assert_called_once_with("молоко")

    @patch("storefront.services.live_search.Client")
    def test_lenta_uses_the_resolved_moscow_store_and_returns_address_stock(self, make_client):
        source = make_client.return_value
        source.resolve.return_value = (1453, "Россия, Москва, Тверская улица, 13")
        source.search.return_value = [{
            "id": 891993, "name": "Молоко NEO 950г", "package": "950г", "price": 179.99,
            "priceRegular": 244.99, "priceType": "promo", "stock": 15,
        }, {"id": 2, "name": "Сахар", "stock": 0}, {"id": 3, "name": "Яйца"}]
        response = self.client.post("/catalog/lenta/", {"q": "молоко", "address": "Тверская, 13"})
        self.assertEqual(response.status_code, 200)
        make_client.assert_called_once_with(LENTA)
        source.resolve.assert_called_once_with("Москва, Тверская, 13")
        source.search.assert_called_once_with("молоко", 1453)
        result = response.json()
        self.assertEqual(result["store_id"], 1453)
        self.assertEqual(result["address"], "Россия, Москва, Тверская улица, 13")
        self.assertEqual(result["items"][0], {
            "id": 891993, "name": "Молоко NEO 950г", "pack": "950г", "price": "179,99 ₽",
            "condition": "Акция. Обычная цена 244,99 ₽", "stock": 15,
        })
        self.assertEqual([item["stock"] for item in result["items"]], [15, 0, None])

    @patch("storefront.services.live_search.Client")
    def test_lenta_rejects_missing_or_unconfirmed_moscow_address(self, make_client):
        self.assertEqual(self.client.post("/catalog/lenta/", {"q": "молоко"}).status_code, 422)
        make_client.assert_not_called()
        source = make_client.return_value
        source.resolve.return_value = (1, "Россия, Казань, Кремлёвская улица, 1")
        response = self.client.post("/catalog/lenta/", {"q": "молоко", "address": "Кремлёвская, 1"})
        self.assertEqual(response.status_code, 422)
        source.search.assert_not_called()
