from unittest.mock import patch

from django.test import Client, TestCase

from agregatorik.model import Basket, Offer, parse
from agregatorik.stores import StoreError
from storefront.models import Purchase


class SellerHandoffTests(TestCase):
    def setUp(self):
        self.client.post("/", {"text": "молоко 3,2% 1 л", "address": "Тверская, 13"})
        self.purchase = Purchase.objects.get()
        self.base = f"/purchases/{self.purchase.pk}/comparison/"
        self.url = self.base + "live/vv/handoff/"
        self.revision = str(self.purchase.revision)
        offers = [
            Offer(1, "Молоко 3,2% 1 л", 1, 11500, 1000, "мл", None),
            Offer(2, "Молоко 3,2% 500 мл", 2, 13000, 1000, "мл", None),
        ]
        with patch("storefront.services.live_purchase_search.search_live_comparison", return_value=Basket(
            "vv", parse(self.purchase.text), [offers],
        )):
            self.client.post(self.base + "live/refresh/", {"store": "vv", "revision": self.revision})
        self.details = self.enterContext(patch("storefront.services.handoff.Client")).return_value.call
        self.details.return_value = {
            "id": 2, "name": offers[1].name, "price": {"current": 70, "currency": "RUB"}, "unit": "шт",
        }
        self.share = self.enterContext(patch("storefront.services.handoff.Market")).return_value.share
        self.share.return_value = "https://vkusvill.ru/shared-preview/"
        self.choose(2)

    def choose(self, product_id):
        slot = self.purchase.store_searches.get()
        return self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.revision, "request_id": slot.request_id,
            "line_id": self.purchase.lines.get().pk, "offer_key": product_id,
        })

    def review(self):
        response = self.client.post(self.url, {"action": "review", "revision": self.revision}, follow=True)
        self.assertEqual(response.status_code, 200)
        return response

    def confirm(self, token):
        return self.client.post(self.url, {
            "action": "confirm", "revision": self.revision, "review_id": token,
        }, follow=True)

    def test_exact_choice_repriced_and_share_claimed_before_call(self):
        self.assertNotContains(self.client.get(self.base), "/handoff/")
        review = self.review()
        self.assertContains(review, "Было: 130 ₽. Стало: 140 ₽.")
        self.assertContains(review, "Упаковок: 2")
        self.details.assert_called_once_with("vkusvill_product_details", id=2)
        self.share.assert_not_called()
        token = review.context["review"]["id"]

        def finish(basket):
            self.assertEqual(basket.quantities, {2: 2})
            retry = self.confirm(token)
            self.assertContains(retry, "Запрос выполняется")
            return self.share.return_value

        self.share.side_effect = finish
        self.assertContains(self.confirm(token), self.share.return_value)
        self.assertContains(self.confirm(token), self.share.return_value)
        self.share.assert_called_once()

    def test_unchanged_combined_discount_keeps_delivery_fees(self):
        self.client.post("/", {
            "purchase_id": self.purchase.pk, "revision": self.revision,
            "text": "Творог 300 г\nТворог 300 г", "address": self.purchase.address,
        })
        self.purchase.refresh_from_db()
        self.revision = str(self.purchase.revision)
        article = {
            "id": 70502, "name": "Творог", "unit": "кг",
            "price": {"current": 280, "currency": "RUB", "discount_info": "При покупке от 600 г"},
        }
        self.details.return_value = article
        with patch("agregatorik.stores.Client.call", return_value={"items": [article], "products": []}):
            self.client.post(self.base + "live/refresh/", {"store": "vv", "revision": self.revision})
        page = self.client.get(self.base + "?live=1")
        self.assertEqual(page.context["vv"]["sum"], "168 ₽")
        self.client.post(self.base + "fees/", {
            "store": "vv", "revision": self.revision, "live": "1", "fee": ["100", "10", "0"],
            "signature": page.context["basket_reviews"][1]["fees"]["signature"],
        })
        review = self.review()
        self.assertContains(review, "278 ₽")
        self.assertNotContains(review, "Было:")

    def test_foreign_and_stale_review_do_not_share(self):
        token = self.review().context["review"]["id"]
        other = Client()
        self.assertEqual(other.get(self.url).status_code, 404)
        self.assertEqual(other.post(self.url, {"action": "confirm", "review_id": token}).status_code, 404)
        self.assertEqual(self.confirm("bad-token").status_code, 409)
        self.choose(1)
        self.choose(2)
        self.assertEqual(self.confirm(token).status_code, 409)
        self.share.assert_not_called()

    def test_ambiguous_failure_requires_explicit_recheck(self):
        token = self.review().context["review"]["id"]
        self.share.side_effect = StoreError("сбой соединения")
        self.assertContains(self.confirm(token), "Магазин не подтвердил создание ссылки")
        self.confirm(token)
        self.share.assert_called_once()
        token = self.review().context["review"]["id"]
        self.share.side_effect = None
        self.assertContains(self.confirm(token), self.share.return_value)
        self.assertEqual(self.share.call_count, 2)

    def test_wrong_article_cannot_be_substituted_at_handoff(self):
        self.details.return_value["id"] = 1
        review = self.review()
        self.assertContains(review, "Передача недоступна")
        self.assertNotContains(review, "Подтвердить состав")
        self.assertEqual(self.confirm(review.context["review"]["id"]).status_code, 409)
        self.share.assert_not_called()

    def test_known_minimum_blocks_and_fee_changes_invalidate_confirmation(self):
        def set_minimum(value):
            page = self.client.get(self.base + "?live=1")
            signature = page.context["basket_reviews"][1]["fees"]["signature"]
            return self.client.post(self.base + "fees/", {
                "store": "vv", "revision": self.revision, "live": "1", "signature": signature,
                "fee": ["", "", value],
            })

        token = self.review().context["review"]["id"]
        self.assertEqual(set_minimum("200").status_code, 302)
        self.assertEqual(self.confirm(token).status_code, 409)
        review = self.review()
        self.assertContains(review, "до минимума ещё 60 ₽")
        self.assertNotContains(review, "Подтвердить состав")
        set_minimum("")
        self.assertEqual(self.confirm(token).status_code, 409)
        self.share.assert_not_called()
