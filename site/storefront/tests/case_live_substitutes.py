from unittest.mock import patch
from types import SimpleNamespace

from django.test import Client, TestCase

from agregatorik.model import Basket, Offer, parse
from agregatorik.stores import StoreError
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

    @patch("storefront.views.search_store")
    @patch("storefront.views.search_live_comparison")
    def test_search_replacement_outside_suggestions_preserves_quantity(self, compare, search):
        needs = parse(self.purchase.text)
        first = Offer(1, "Молоко 1 л", 1, 11500, 1000, "мл", None)
        compare.return_value = Basket("vv", needs, [[first]])
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        self.assertContains(page, 'data-analog-search')
        ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
        kefir = Offer(900, "Кефир 1 л", 1, 13000, 1000, "мл", None)
        search.return_value = SimpleNamespace(basket=Basket("vv", needs, [[kefir]]))
        data = {"store": "vv", "revision": self.revision, "request_id": ticket.request_id, "line_id": self.line.pk}
        result = self.client.post(self.base + "live/analogs/", {**data, "q": "Кефир"})
        self.assertContains(result, "Кефир 1 л")
        self.assertEqual(search.call_args.kwargs["needs"][0].amount, 1000)
        self.assertEqual(search.call_args.kwargs["needs"][0].query, "кефир")
        token = result.context["substitute_options"][0]["token"]
        response = self.client.post(self.base + "live/choose/", {**data, "searched_offer": token}, follow=True)
        self.assertContains(response, "Кефир 1 л")
        self.assertEqual(response.context["live_stores"]["vv"]["snapshot"].basket.quantities, {900: 1})

    @patch("storefront.views.search_store")
    @patch("storefront.views.search_live_comparison")
    def test_missing_offer_can_be_found_in_either_store(self, compare, search):
        needs = parse(self.purchase.text)
        original = Offer(1, "Молоко 1 л", 1, 11500, 1000, "мл", 5)
        found = Offer(900, "Кефир 1 л", 1, 13000, 1000, "мл", 5)
        for store, other in (("lenta", "vv"), ("vv", "lenta")):
            with self.subTest(store=store):
                compare.side_effect = lambda text, key, address, **kwargs: Basket(
                    key, needs, [[]] if key == store else [[original]]
                )
                self.refresh(store)
                self.refresh(other)
                page = self.client.get(self.base + "?live=1")
                self.assertContains(page, "Найти товар")
                ticket = page.context["live_stores"][store]["snapshot"].ticket
                data = {"store": store, "revision": self.revision,
                        "request_id": ticket.request_id, "line_id": self.line.pk}
                search.return_value = SimpleNamespace(basket=Basket(store, needs, [[found]]))
                result = self.client.post(self.base + "live/analogs/", {**data, "q": "Кефир"})
                self.assertContains(result, "Кефир 1 л")
                self.assertEqual(search.call_args.kwargs["needs"][0].amount, 1000)
                token = result.context["substitute_options"][0]["token"]
                response = self.client.post(self.base + "live/choose/", {**data, "searched_offer": token}, follow=True)
                self.assertContains(response, "Кефир 1 л")
                self.assertNotContains(response, "Найти товар")
                snapshots = response.context["live_stores"]
                self.assertEqual(snapshots[store]["snapshot"].basket.quantities, {900: 1})
                self.assertEqual(snapshots[other]["snapshot"].basket.quantities, {1: 1})
                page = self.client.get(self.base + "?live=1")
                self.assertEqual(page.context["live_stores"][store]["snapshot"].basket.quantities, {900: 1})
                remove = f"/purchases/{self.purchase.pk}/lines/{self.line.pk}/quantity/"
                response = self.client.post(remove, {**data, "request_id": snapshots[store]["snapshot"].ticket.request_id, "live": "1", "step": "remove"}, follow=True)
                self.assertContains(response, "Убрано из этой корзины")
                self.assertNotContains(response, "Найти товар")
                self.assertEqual(self.client.post(self.base + "live/analogs/", {**data, "q": "Кефир"}).status_code, 409)
                self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "searched_offer": token}).status_code, 409)
                self.line.refresh_from_db()
                self.line.quantities = {}
                self.line.save(update_fields=["quantities"])
                self.refresh(store)
                self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "searched_offer": token}).status_code, 409)

    @patch("storefront.views.search_store")
    @patch("storefront.views.search_live_comparison")
    def test_add_from_search_accepts_a_product_with_different_pack_unit(self, compare, search):
        needs = parse(self.purchase.text)
        milk = Offer(1, "Молоко 1 л", 1, 11500, 1000, "мл", 5)
        compare.return_value = Basket("vv", needs, [[milk]])
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
        data = {"store": "vv", "revision": self.revision, "request_id": ticket.request_id, "line_id": self.line.pk}
        cookie = Offer(900, "Печенье 200 г", 1, 13000, 200, "г", 5)
        search.side_effect = [SimpleNamespace(basket=Basket("vv", needs, [[]])),
                              SimpleNamespace(basket=Basket("vv", needs, [[cookie]]))]
        result = self.client.post(self.base + "live/analogs/", {**data, "q": "Печенье"})
        self.assertContains(result, "Добавить")
        token = result.context["substitute_options"][0]["token"]
        response = self.client.post(self.base + "live/choose/", {
            **data, "action": "add", "searched_offer": token,
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        basket = response.context["live_stores"]["vv"]["snapshot"].basket
        self.assertEqual(basket.quantities, {1: 1, 900: 1})
        self.assertEqual(basket.subtotal, 24500)
        self.assertEqual(response.context["vv"]["selected"], 1)
        self.assertEqual(response.context["vv"]["sum"], "245 ₽")

    def test_demo_comparison_uses_catalogue_illustrations(self):
        self.assertContains(self.client.get("/demo/"), "catalog-product-image--milk-liter")
        self.assertContains(self.client.get(self.base), "catalog-product-image--milk-liter")

    @patch("storefront.services.live_search.Client")
    @patch("storefront.views.search_live_comparison")
    def test_photo_fallback_looks_up_the_exact_selected_article(self, search, retailer):
        needs = parse(self.purchase.text)
        item = Offer(4275, "Молоко 3,2%, 1 л", 1, 11500, 1000, "мл", None)
        search.return_value = Basket("vv", needs, [[item]])
        self.refresh("vv")
        path = self.base + "live/vv/photo/4275/"
        self.assertContains(self.client.get(self.base + "?live=1"), f'src="{path}"')
        self.assertEqual(Client().get(path).status_code, 404)
        self.assertEqual(self.client.get(self.base + "live/vv/photo/4276/").status_code, 404)
        retailer.assert_not_called()
        url = "https://img.vkusvill.ru/pim/milk.webp"
        retailer.return_value.call.return_value = {"id": 4275, "images": [{"medium": url}]}
        self.assertRedirects(self.client.get(path), url, fetch_redirect_response=False)
        retailer.return_value.call.assert_called_once_with("vkusvill_product_details", id=4275)

    @patch("storefront.views.search_live_comparison")
    def test_initial_state_then_independent_check_failure_and_retry(self, search):
        page = self.client.get(self.base + "?live=1")
        self.assertContains(page, 'data-live-state="idle"', count=2)
        self.assertNotContains(page, "Не удалось проверить предложение")
        search.assert_not_called()
        needs = parse(self.purchase.text)
        image = "https://cdn.api.lenta.com/milk.webp"
        selected = Offer(1, "Молоко 3,2%, 1 л", 1, 11500, 1000, "мл", 5, image=image)
        search.side_effect = [Basket("lenta", needs, [[selected]]), StoreError("HTTP 503"),
                              Basket("vv", needs, [[selected]])]
        initial = {"store": "lenta", "revision": self.revision, "first": "1"}
        self.client.post(self.base + "live/refresh/", initial)
        self.client.post(self.base + "live/refresh/", initial)
        self.assertEqual(search.call_count, 1)
        page = self.client.get(self.base + "?live=1")
        self.assertContains(page, 'data-live-state="ready"')
        self.assertContains(page, 'data-live-state="idle"')
        self.assertContains(page, f'src="{image}"')
        self.client.post(self.base + "live/refresh/", {**initial, "store": "vv"})
        page = self.client.get(self.base + "?live=1")
        self.assertContains(page, 'data-live-state="failed"')
        self.assertContains(page, 'data-live-state="ready"')
        self.client.post(self.base + "live/refresh/", {**initial, "store": "vv"})
        self.assertEqual(search.call_count, 2)
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        self.assertContains(page, 'data-live-state="ready"', count=2)

    @patch("storefront.views.search_live_comparison")
    def test_choice_and_undo_stay_in_one_store_and_invalidate_its_fees(self, search):
        needs = parse(self.purchase.text)
        first = Offer(1, "Молоко 3,2%, 1 л", 1, 11500, 1000, "мл", None)
        second = Offer(2, "Молоко 3,2%, 450 мл", 3, 27300, 1350, "мл", None)
        search.side_effect = lambda text, store, address, **kwargs: Basket(store, kwargs.get("needs", needs), [[first, second]])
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
        self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "request_id": page.context["live_stores"]["vv"]["snapshot"].ticket.request_id, "action": "undo"}).status_code, 302)
        self.assertEqual(self.client.get(self.base + "?live=1").context["vv"]["sum"], "115 ₽")
        self.assertContains(self.client.get(self.base), "Товары и цены вымышлены")
        self.refresh("vv")
        self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "offer_key": "2"}).status_code, 409)
