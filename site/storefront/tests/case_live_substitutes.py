from unittest.mock import patch

from django.test import TestCase

from agregatorik.model import Basket, Offer, parse
from storefront.models import Purchase


class LiveSubstituteTests(TestCase):
    def setUp(self):
        self.client.post("/", {"text": "молоко 3,2% 1 л", "address": "Тверская, 13"})
        self.purchase = Purchase.objects.get()
        self.base = f"/purchases/{self.purchase.pk}/comparison/"
        self.revision = str(self.purchase.revision)
        self.line = self.purchase.lines.get()

    def refresh(self, store):
        return self.client.post(self.base + "live/refresh/", {"store": store, "revision": self.revision})

    @patch("storefront.views.search_live_comparison")
    def test_choice_and_undo_stay_in_one_store_and_invalidate_its_fees(self, search):
        needs = parse(self.purchase.text)
        first = Offer(1, "Молоко 3,2%, 1 л", 1, 11500, 1000, "мл", None)
        second = Offer(2, "Молоко 3,2%, 450 мл", 3, 27300, 1350, "мл", None)
        search.side_effect = lambda text, store, address: Basket(store, needs, [[first, second]])
        for store in ("lenta", "vv"):
            self.assertEqual(self.refresh(store).status_code, 302)
        page = self.client.get(self.base + "?live=1")
        self.assertContains(page, "1,35 л")
        for side, store in enumerate(("lenta", "vv")):
            sig = page.context["basket_reviews"][side]["fees"]["signature"]
            response = self.client.post(self.base + "fees/", {
                "store": store, "revision": self.revision, "live": "1", "signature": sig,
                "fee": ["149", "0", "0"],
            })
            self.assertEqual(response.status_code, 302)
        page = self.client.get(self.base + "?live=1")
        self.assertEqual(page.context["basket_reviews"][1]["fees"]["total"], "264 ₽")
        ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
        data = {"store": "vv", "revision": self.revision, "request_id": ticket.request_id, "line_id": self.line.pk}
        self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "offer_key": "999"}).status_code, 409)
        self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "offer_key": "2"}).status_code, 302)
        page = self.client.get(self.base + "?live=1")
        self.assertEqual(page.context["vv"]["sum"], "273 ₽")
        self.assertTrue(page.context["basket_reviews"][1]["fees"]["stale"])
        self.assertEqual(page.context["basket_reviews"][0]["fees"]["total"], "264 ₽")
        self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "action": "undo"}).status_code, 302)
        self.assertEqual(self.client.get(self.base + "?live=1").context["vv"]["sum"], "115 ₽")
        self.assertContains(self.client.get(self.base), "Товары и цены вымышлены")
        self.refresh("vv")
        self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "offer_key": "2"}).status_code, 409)
