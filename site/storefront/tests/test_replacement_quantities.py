from unittest.mock import patch

from django.test import TestCase

from agregatorik.stores import StoreError
from storefront.models import Purchase


class ReplacementQuantityTests(TestCase):
    """Keep the original request and the selected article's sale units separate."""

    def setUp(self):
        self.client.post("/", {"text": "Молоко 1 л", "address": "Тверская, 13"})
        self.purchase = Purchase.objects.get()
        self.line = self.purchase.lines.get()
        self.base = f"/purchases/{self.purchase.pk}/comparison/"
        self.articles = {
            11: dict(id=11, name="Молоко 500 мл", package="500 мл", price=100, stock=40),
            22: dict(id=22, name="Молоко 450 мл", package="450 мл", price=105, stock=40),
            33: dict(id=33, name="Кефир 900 г", package="900 г", price=100, stock=40),
        }
        self.milk = []
        self.enterContext(patch("agregatorik.stores.geocode_moscow", return_value=(55.76, 37.61, "Москва, Тверская, 13")))
        self.retailer = self.enterContext(patch("agregatorik.stores.Client.call", side_effect=self.catalog))

    def catalog(self, method, **params):
        if method == "storefront_resolve_store":
            return {"hubs": [{"format": "super", "aliasId": 1}], "addressUsed": "Москва, Тверская, 13"}
        if method == "storefront_products_search":
            ids = [33] if "кефир" in params["query"] else self.milk
            return {"storeId": 1, "items": [self.articles[pid] for pid in ids]}
        if method == "storefront_product_details":
            return {"item": self.articles[params["id"]]}
        self.fail(method)

    def refresh(self):
        return self.client.post(self.base + "live/refresh/", {
            "store": "lenta", "revision": self.purchase.revision,
        }, follow=True)

    def selection(self, page):
        snapshot = page.context["live_stores"]["lenta"]["snapshot"]
        return {"store": "lenta", "revision": self.purchase.revision,
                "line_id": self.line.pk, "request_id": snapshot.ticket.request_id}

    def choose_kefir(self):
        data = self.selection(self.refresh())
        results = self.client.post(self.base + "live/analogs/", {**data, "q": "кефир 900 г"})
        token = results.context["substitute_options"][0]["token"]
        response = self.client.post(self.base + "live/choose/", {**data, "searched_offer": token})
        self.assertEqual(response.status_code, 302)

    def change_count(self, count, *, live=True):
        response = self.client.post(f"/purchases/{self.purchase.pk}/lines/{self.line.pk}/quantity/", {
            "store": "all", "quantity": count, "revision": self.purchase.revision, "live": "1" if live else "",
        })
        self.assertEqual(response.status_code, 302)
        self.purchase.refresh_from_db()

    def test_first_manual_choice_keeps_count_after_failure_and_can_return_to_missing(self):
        self.choose_kefir()
        self.change_count(2)
        self.retailer.side_effect = StoreError("temporary failure")
        self.assertEqual(self.refresh().context["live_stores"]["lenta"]["status"], "failed")
        self.change_count(3)
        self.retailer.side_effect = self.catalog
        page = self.refresh()
        basket = page.context["live_stores"]["lenta"]["snapshot"].basket
        self.assertEqual(basket.quantities, {33: 3})
        self.assertEqual(basket.subtotal, 30000)
        undone = self.client.post(self.base + "live/choose/", {
            **self.selection(page), "action": "undo",
        }, follow=True)
        self.assertIsNone(undone.context["live_stores"]["lenta"]["snapshot"].basket.at(0))

    def test_first_manual_choice_keeps_count_changed_in_demo(self):
        self.choose_kefir()
        self.change_count(2)
        self.change_count(3, live=False)
        basket = self.refresh().context["live_stores"]["lenta"]["snapshot"].basket
        self.assertEqual(basket.quantities, {33: 3})

    def test_suggested_milk_covers_original_litre_after_refreshing_kefir(self):
        self.milk = [11, 22]
        self.choose_kefir()
        page = self.refresh()
        self.assertEqual(page.context["live_stores"]["lenta"]["snapshot"].basket.quantities, {33: 1})
        options = page.context["rows"][0]["left_substitute_options"]
        milk = next(item for item in options if item["key"] == 22)
        self.assertEqual(milk["packaging"], "3 шт. · всего 1,35 л")
        self.assertEqual(milk["price"], "315 ₽")
        self.assertEqual(milk["price_difference"], "215 ₽")

        chosen = self.client.post(self.base + "live/choose/", {
            **self.selection(page), "offer_key": "22",
        }, follow=True)
        for result in (chosen, self.refresh()):
            basket = result.context["live_stores"]["lenta"]["snapshot"].basket
            self.assertEqual(basket.quantities, {22: 3})
            self.assertEqual(basket.subtotal, 31500)
            self.assertFalse(result.context["rows"][0]["left"]["quantity_issue"])

    def test_suggestions_use_the_new_volume_and_respect_stock(self):
        self.milk = [11, 22]
        self.choose_kefir()
        self.change_count(2)
        page = self.client.get(self.base + "?live=1")
        options = page.context["rows"][0]["left_substitute_options"]
        self.assertEqual({item["key"]: item["price"] for item in options}, {11: "400 ₽", 22: "525 ₽"})
        self.articles[22]["stock"] = 4  # Four 450 ml bottles cannot cover two litres.
        refreshed = self.refresh()
        self.assertEqual(refreshed.context["live_stores"]["lenta"]["snapshot"].basket.quantities, {33: 2})
        options = refreshed.context["rows"][0]["left_substitute_options"]
        self.assertEqual([item["key"] for item in options], [11])
