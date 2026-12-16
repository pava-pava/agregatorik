from unittest.mock import patch

from django.test import Client, TestCase

from agregatorik.stores import StoreError, VV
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
        source.search.assert_called_once_with("молоко")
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
