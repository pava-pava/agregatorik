from unittest.mock import patch

from django.test import Client, TestCase

from agregatorik.stores import LENTA, StoreError, VV
from storefront.models import Purchase, PurchaseOfferChoice
from storefront.services.store_searches import read_store_search


class PublicCatalogTests(TestCase):
    endpoint = "/catalog/vkusvill/"

    @patch("agregatorik.stores.request.urlopen")
    def test_address_search_rejects_private_details_before_network(self, urlopen):
        response = self.client.post("/addresses/search/", {"address": "Тверская 13, домофон 1234"})
        self.assertEqual(response.status_code, 422)
        urlopen.assert_not_called()

    @patch("storefront.search_views.search_moscow_addresses", return_value=["Москва, Байкальская улица, 41, корпус 2"])
    def test_address_search_returns_choices_without_saving_purchase(self, search):
        response = self.client.post("/addresses/search/", {"address": "Байкальская 41"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"addresses": ["Москва, Байкальская улица, 41, корпус 2"]})
        search.assert_called_once_with("Байкальская 41")
        self.assertFalse(Purchase.objects.exists())

    @patch("storefront.search_views.search_moscow_streets", return_value=["Москва, Байкальская улица"])
    def test_address_search_returns_streets_before_house_number(self, search):
        response = self.client.post("/addresses/search/", {"address": "Байкал"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"addresses": [], "streets": ["Москва, Байкальская улица"]})
        search.assert_called_once_with("Байкал")

    @patch("storefront.search_views.search_moscow_houses", return_value=["Москва, Байкальская улица, 41, корпус 2"])
    def test_address_search_returns_houses_on_selected_street(self, search):
        response = self.client.post("/addresses/search/", {"street": "Москва, Байкальская улица", "address": "Москва, Байкальская улица,"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"addresses": ["Москва, Байкальская улица, 41, корпус 2"]})
        search.assert_called_once_with("Москва, Байкальская улица")

    def test_incomplete_address_does_not_replace_saved_purchase_or_revision(self):
        self.client.post("/", {"text": "Молоко 1 л", "address": "Тверская, 13"})
        purchase = Purchase.objects.get()
        revision = purchase.revision
        response = self.client.post("/", {"purchase_id": purchase.pk, "revision": revision, "intent": "compare", "text": "Молоко 2 л", "address": "Москва, Байкальская улица,"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Укажите улицу и номер дома в Москве.")
        self.assertEqual(response.context["form_text"], "Молоко 2 л")
        self.assertEqual(response.context["form_address"], "Москва, Байкальская улица,")
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text, purchase.revision), ("Тверская, 13", "Молоко 1 л", revision))

    def test_check_list_does_not_overwrite_saved_address_with_whitespace(self):
        self.client.post("/", {"text": "Молоко 1 л", "address": "Тверская, 13"})
        purchase = Purchase.objects.get()
        revision = purchase.revision
        response = self.client.post("/", {"purchase_id": purchase.pk, "revision": revision, "text": "Молоко 2 л", "address": "   "})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Укажите адрес доставки.")
        self.assertEqual(response.context["form_text"], "Молоко 2 л")
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text, purchase.revision), ("Тверская, 13", "Молоко 1 л", revision))

    @patch("agregatorik.stores.request.urlopen")
    def test_partial_street_cannot_be_saved_as_complete_address(self, urlopen):
        response = self.client.post("/", {"intent": "save_address", "new_address": "Москва, Байкальская улица,", "text": "молоко 1 л", "label": "Дом"}, follow=True)
        self.assertContains(response, "Укажите улицу и номер дома в Москве.")
        self.assertFalse(self.client.session.get("site_addresses"))
        response = self.client.post("/", {"intent": "compare", "address": "Москва, Байкальская улица,", "text": "молоко 1 л"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Укажите улицу и номер дома в Москве.")
        urlopen.assert_not_called()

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
            "pack": "", "condition": "По карте", "line": "Молоко 2,5% 900 мл",
        }, {
            "id": 2, "name": "Развесной товар", "price": "160,5 ₽/кг",
            "pack": "", "condition": "", "line": "Развесной товар 1000 г",
        }]})

    @patch("storefront.search_views.search_public_vkusvill")
    def test_network_failure_can_be_retried_and_empty_is_success(self, search):
        search.side_effect = [StoreError("HTTP 429"), []]
        self.assertEqual(self.client.post(self.endpoint, {"q": "сахар"}).status_code, 502)
        retry = self.client.post(self.endpoint, {"q": "сахар"})
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json(), {"items": []})

    @patch("storefront.search_views.search_public_vkusvill")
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
        }, {
            "id": 891994, "name": "Молоко обычная цена", "package": "1л", "price": 150,
            "priceRegular": 250, "priceType": "card", "stock": 4,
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
            "condition": "Акция. Обычная цена 244,99 ₽", "stock": 15, "line": "Молоко NEO 950г",
        })
        self.assertEqual(result["items"][1]["price"], "250 ₽")
        self.assertEqual(result["items"][1]["condition"], "Цена без карты")
        self.assertEqual([item["stock"] for item in result["items"]], [15, 4, 0, None])

    @patch("agregatorik.service.Client")
    def test_selected_live_offer_persists_and_does_not_fall_back_to_another_article(self, market_client):
        response = self.client.post("/", {
            "text": "Молоко NEO 950г", "address": "Тверская, 13",
            "catalog_choice": ["0:vv:live-20"], "intent": "compare",
        })
        self.assertEqual(response.status_code, 302)
        purchase = Purchase.objects.get()
        self.assertEqual(PurchaseOfferChoice.objects.get(store="lv-vv").offer_key, "live-20")
        route = f"/purchases/{purchase.pk}/comparison/"
        self.assertRedirects(response, route + "?live=1")
        self.assertContains(self.client.get(route), "Товары и цены вымышлены")

        def row(pid, price):
            return {"id": pid, "name": "Молоко NEO 950г", "unit": "шт",
                    "price": {"current": price, "currency": "RUB"}}

        market_client.return_value.search.return_value = [row(10, 100)]
        market_client.return_value.call.side_effect = lambda method, **kwargs: (
            {"products": []} if method == "vkusvill_product_analogs" else row(20, 130)
        )
        data = {"store": "vv", "revision": purchase.revision}
        self.assertEqual(self.client.post(route + "live/refresh/", data).status_code, 302)
        snapshot = read_store_search(owner_id=purchase.owner, purchase_id=purchase.pk, store="vv")
        self.assertEqual(snapshot.basket.at(0).pid, 20)
        self.assertEqual(snapshot.basket.at(0).cost, 13000)
        market_client.return_value.call.assert_any_call("vkusvill_product_details", id=20)

        market_client.return_value.call.side_effect = lambda method, **kwargs: (
            {"products": []} if method == "vkusvill_product_analogs" else row(10, 100)
        )
        self.assertEqual(self.client.post(route + "live/refresh/", data).status_code, 302)
        snapshot = read_store_search(owner_id=purchase.owner, purchase_id=purchase.pk, store="vv")
        self.assertIsNone(snapshot.basket.at(0))
        self.assertContains(self.client.get(route + "?live=1"), "Не удалось подтвердить выбранный товар")

    @patch("storefront.services.live_search.Client")
    def test_lenta_rejects_missing_or_unconfirmed_moscow_address(self, make_client):
        self.assertEqual(self.client.post("/catalog/lenta/", {"q": "молоко"}).status_code, 422)
        make_client.assert_not_called()
        source = make_client.return_value
        source.resolve.return_value = (1, "Россия, Казань, Кремлёвская улица, 1")
        response = self.client.post("/catalog/lenta/", {"q": "молоко", "address": "Кремлёвская, 1"})
        self.assertEqual(response.status_code, 422)
        source.search.assert_not_called()
