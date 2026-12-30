from unittest.mock import patch
from types import SimpleNamespace

from django.test import Client, TestCase

from agregatorik.model import Basket, Offer, parse
from agregatorik.stores import StoreError
from storefront.models import Purchase, PurchaseOfferChoice
from storefront.services.live_search import PIN_UNVERIFIED


class LiveSubstituteTests(TestCase):
    def setUp(self):
        self.client.post("/", {"text": "молоко 3,2% 1 л", "address": "Тверская, 13"})
        self.purchase = Purchase.objects.get()
        self.base = f"/purchases/{self.purchase.pk}/comparison/"
        self.revision = str(self.purchase.revision)
        self.line = self.purchase.lines.get()

    def refresh(self, store):
        return self.client.post(self.base + "live/refresh/", {"store": store, "revision": self.revision})

    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_saving_an_old_home_tab_does_not_restore_the_previous_article(self, compare):
        choice = PurchaseOfferChoice.objects.create(
            line=self.line, store="lv-vv", offer_key="live-102", revision=self.purchase.revision,
        )
        old_page = self.client.get("/")
        self.assertContains(old_page, 'data-saved-catalog-choice="0:vv:live-102"')
        self.assertContains(old_page, 'data-catalog-saved-live="true"')
        compare.return_value = Basket("vv", parse(self.purchase.text), [[
            Offer(102, "Молоко 1 л", 1, 11500, 1000, "мл", None),
            Offer(103, "Молоко 1 л", 1, 13000, 1000, "мл", None),
        ]])
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
        response = self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "offer_key": 103,
        })
        self.assertEqual(response.status_code, 302)
        choice.refresh_from_db()
        self.assertEqual(choice.offer_key, "live-103")

        data = {"purchase_id": self.purchase.pk, "revision": self.revision,
                "text": self.purchase.text, "address": self.purchase.address}
        self.client.post("/", {**data, "catalog_choice": "0:vv:live-102"})
        choice.refresh_from_db()
        self.assertEqual(choice.offer_key, "live-103")

        self.purchase.refresh_from_db()
        data.update(revision=self.purchase.revision, text="молоко 3,2% 2 л")
        self.client.post("/", {**data, "catalog_choice": "0:vv:live-102@live-102"})
        choice.refresh_from_db()
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, "молоко 3,2% 2 л")
        self.assertEqual((choice.offer_key, choice.revision), ("live-103", self.purchase.revision))

        self.client.post("/", {**data, "revision": self.purchase.revision,
                               "catalog_choice": "0:vv:live-102@live-103"})
        choice.refresh_from_db()
        self.assertEqual(choice.offer_key, "live-102")

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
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

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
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
                response = self.client.post(remove, {**data, "request_id": snapshots[store]["snapshot"].ticket.request_id, "live": "1", "step": "remove", "expected_product_id": "900"}, follow=True)
                self.assertContains(response, "Убрано из этой корзины")
                self.assertNotContains(response, "Найти товар")
                self.assertEqual(self.client.post(self.base + "live/analogs/", {**data, "q": "Кефир"}).status_code, 409)
                self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "searched_offer": token}).status_code, 409)
                self.line.refresh_from_db()
                self.line.quantities = {}
                self.line.save(update_fields=["quantities"])
                self.refresh(store)
                self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "searched_offer": token}).status_code, 409)

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_undo_first_manual_selection_returns_missing(self, compare, search):
        needs = parse(self.purchase.text)
        compare.return_value = Basket("vv", needs, [[]])
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        data = {"store": "vv", "revision": self.revision, "line_id": self.line.pk,
                "request_id": page.context["live_stores"]["vv"]["snapshot"].ticket.request_id}
        found = Offer(900, "Milk", 1, 10000, 1000, needs[0].unit, 5)
        search.return_value = SimpleNamespace(basket=Basket("vv", needs, [[found]]))
        result = self.client.post(self.base + "live/analogs/", {**data, "q": "milk"})
        token = result.context["substitute_options"][0]["token"]
        page = self.client.post(self.base + "live/choose/", {**data, "searched_offer": token}, follow=True)
        data["request_id"] = page.context["live_stores"]["vv"]["snapshot"].ticket.request_id
        page = self.client.post(self.base + "live/choose/", {**data, "action": "undo"}, follow=True)
        self.assertEqual(page.status_code, 200)
        self.assertIsNone(page.context["live_stores"]["vv"]["snapshot"].basket.at(0))
        from storefront.models import PurchaseOfferChoice
        self.assertFalse(PurchaseOfferChoice.objects.filter(line=self.line).exists())

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_undo_manual_selection_promotes_extra(self, compare, search):
        needs = parse(self.purchase.text)
        primary = Offer(900, "Milk 1 L", 1, 10000, 1000, needs[0].unit, 5)
        extra = Offer(901, "Milk 500 ml", 2, 20000, 1000, needs[0].unit, 5)
        compare.return_value = Basket("vv", needs, [[]])
        self.refresh("vv")

        def data():
            page = self.client.get(self.base + "?live=1")
            return {"store": "vv", "revision": self.revision, "line_id": self.line.pk,
                    "request_id": page.context["live_stores"]["vv"]["snapshot"].ticket.request_id}

        def choose(item, action):
            search.return_value = SimpleNamespace(basket=Basket("vv", needs, [[item]]))
            fields = data()
            result = self.client.post(self.base + "live/analogs/", {**fields, "q": "milk"})
            token = result.context["substitute_options"][0]["token"]
            return self.client.post(self.base + "live/choose/", {**fields, "action": action, "searched_offer": token})

        self.assertEqual(choose(primary, "replace").status_code, 302)
        self.assertEqual(choose(extra, "add").status_code, 302)
        self.assertEqual(self.client.post(self.base + "live/choose/", {**data(), "action": "undo"}).status_code, 302)
        page = self.client.get(self.base + "?live=1")
        basket = page.context["live_stores"]["vv"]["snapshot"].basket
        self.assertEqual(basket.quantities, {901: 2})
        self.assertEqual(basket.at(0).pid, extra.pid)
        self.assertEqual(basket.subtotal, 20000)
        self.assertFalse(basket.extras)
        self.line.refresh_from_db()
        self.assertEqual(self.line.quantities["lv-vv"], [2, "\u0443\u043f"])
        self.assertNotIn("extra:vv", self.line.quantities)
        compare.return_value = Basket("vv", basket.needs, [[extra]])
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        self.assertEqual(page.context["live_stores"]["vv"]["snapshot"].basket.quantities, {901: 2})
        with patch("storefront.services.handoff.Client") as retailer:
            retailer.return_value.call.return_value = {
                "id": 901, "name": "\u041c\u043e\u043b\u043e\u043a\u043e 500 \u043c\u043b", "price": {"current": 100, "currency": "RUB"}, "unit": "\u0448\u0442",
            }
            review = self.client.post(self.base + "live/vv/handoff/", {
                "action": "review", "revision": self.revision,
            }, follow=True)
        self.assertEqual(review.status_code, 200)
        self.assertFalse(review.context["review"]["issue"])
        self.assertEqual(review.context["review"]["offers"][0]["count"], 2)

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_removed_manual_selection_has_no_composition_actions(self, compare, search):
        needs = parse(self.purchase.text)
        compare.return_value = Basket("vv", needs, [[]])
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        fields = {"store": "vv", "revision": self.revision, "line_id": self.line.pk,
                  "request_id": page.context["live_stores"]["vv"]["snapshot"].ticket.request_id}
        item = Offer(900, "Milk", 1, 10000, 1000, needs[0].unit, 5)
        search.return_value = SimpleNamespace(basket=Basket("vv", needs, [[item]]))
        result = self.client.post(self.base + "live/analogs/", {**fields, "q": "milk"})
        token = result.context["substitute_options"][0]["token"]
        page = self.client.post(self.base + "live/choose/", {**fields, "searched_offer": token}, follow=True)
        fields["request_id"] = page.context["live_stores"]["vv"]["snapshot"].ticket.request_id
        url = f"/purchases/{self.purchase.pk}/lines/{self.line.pk}/quantity/"
        page = self.client.post(url, {**fields, "live": "1", "step": "remove", "expected_product_id": "900"}, follow=True)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'class="undo-substitution-form"')
        self.assertNotContains(page, 'data-substitute-open')

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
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

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_replacement_and_undo_preserve_volume_need(self, compare, search):
        from math import ceil
        def offers(text, store, address, *, needs=None, pinned=None):
            needs = parse(text) if needs is None else needs
            need = needs[0]
            self.assertEqual((need.amount, need.unit), (1000, "мл"))
            ids = [12, 11] if (pinned or {}).get(0) == 12 else [11, 12]
            items = []
            for article in ids:
                pack = 450 if article == 12 else 1000
                count = ceil(need.amount / pack)
                items.append(Offer(article, f"Молоко {pack} мл", count, count * 10000, count * pack, "мл", 5))
            return Basket(store, needs, [items])
        compare.side_effect = offers
        self.refresh("vv")
        def select(**fields):
            page = self.client.get(self.base + "?live=1")
            ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
            return self.client.post(self.base + "live/choose/", {
                "store": "vv", "revision": self.revision, "request_id": ticket.request_id,
                "line_id": self.line.pk, **fields,
            }, follow=True)
        replaced = select(offer_key="12")
        self.assertEqual(replaced.context["live_stores"]["vv"]["snapshot"].basket.quantities, {12: 3})
        self.assertEqual(self.refresh("vv").status_code, 302)
        restored = select(offer_key="11")
        self.assertEqual(restored.context["live_stores"]["vv"]["snapshot"].basket.quantities, {11: 1})
        select(action="undo")
        page = self.client.get(self.base + "?live=1")
        ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
        target = Offer(13, "Молоко 500 мл", 2, 20000, 1000, "мл", 5)
        search.return_value = SimpleNamespace(basket=Basket("vv", parse(self.purchase.text), [[target]]))
        result = self.client.post(self.base + "live/analogs/", {
            "store": "vv", "revision": self.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "q": "молоко 500 мл",
        })
        self.assertEqual(result.status_code, 200)
        searched_need = search.call_args.kwargs["needs"][0]
        self.assertEqual((searched_need.amount, searched_need.unit), (1000, "мл"))
        self.line.refresh_from_db()
        self.assertEqual(self.line.quantities["lv-vv"], [1000, "мл"])

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_manual_return_to_original_keeps_canonical_volume_after_refresh(self, compare, search):
        needs = parse(self.purchase.text)
        milk = Offer(11, "Молоко 500 мл", 2, 20000, 1000, "мл", 5)
        kefir = Offer(42, "Кефир 900 г", 1, 9000, 900, "г", 40)

        def results(text, store, address, *, needs=None, pinned=None):
            needs = parse(text) if needs is None else needs
            return Basket(store, needs, [[kefir, milk] if (pinned or {}).get(0) == 42 else [milk, kefir]])

        compare.side_effect = results
        self.refresh("vv")

        def choose(**fields):
            page = self.client.get(self.base + "?live=1")
            ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
            return self.client.post(self.base + "live/choose/", {
                "store": "vv", "revision": self.revision, "request_id": ticket.request_id,
                "line_id": self.line.pk, **fields,
            }, follow=True)

        self.assertEqual(choose(offer_key="42").status_code, 200)
        manually_restored = choose(offer_key="11")
        self.assertEqual(manually_restored.status_code, 200)
        self.line.refresh_from_db()
        self.assertEqual(self.line.quantities.get("lv-vv"), [1000, "мл"])
        self.assertNotIn("undo-target:vv", self.line.quantities)
        compare.side_effect = lambda text, store, address, *, needs, pinned: Basket(
            store, needs, [[milk]],
        )
        self.assertEqual(self.refresh("vv").status_code, 302)
        basket = manually_restored.context["live_stores"]["vv"]["snapshot"].basket
        self.assertEqual((basket.at(0).count, basket.at(0).amount), (2, 1000))
        refreshed = self.client.get(self.base + "?live=1")
        self.assertEqual(refreshed.context["live_stores"]["vv"]["snapshot"].basket.quantities, {11: 2})
        self.assertFalse(refreshed.context["rows"][0]["right"]["quantity_issue"])

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_incompatible_pack_replacement_has_same_status_before_and_after_refresh(self, compare, search):
        needs = parse(self.purchase.text)
        milk = Offer(11, "Молоко 1 л", 1, 10000, 1000, "мл", 5)
        kefir = Offer(42, "Кефир 900 г", 1, 9000, 900, "г", 40)

        def results(text, store, address, *, needs=None, pinned=None, alternative_needs=None):
            needs = parse(text) if needs is None else needs
            return Basket(store, needs, [[kefir, milk] if (pinned or {}).get(0) == 42 else [milk, kefir]])

        compare.side_effect = results
        self.refresh("vv")
        ticket = self.client.get(self.base + "?live=1").context["live_stores"]["vv"]["snapshot"].ticket
        response = self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "offer_key": "42",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        before = response.context["rows"][0]["right"]

        self.assertEqual(self.refresh("vv").status_code, 302)
        after = self.client.get(self.base + "?live=1").context["rows"][0]["right"]
        self.assertEqual(after["quantity_issue"], before["quantity_issue"])
        self.assertEqual(after["unresolved"], before["unresolved"])

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_second_replacement_keeps_quantity_after_refresh(self, compare, search):
        needs = parse(self.purchase.text)
        milk = Offer(11, "Молоко 1 л", 1, 10000, 1000, "мл", 5)
        kefir = Offer(42, "Кефир 900 г", 1, 9000, 900, "г", 40)
        small_milk = Offer(12, "Молоко 450 мл", 3, 31500, 1350, "мл", 40)

        def results(text, store, address, *, needs=None, pinned=None):
            needs = parse(text) if needs is None else needs
            pid = (pinned or {}).get(0)
            selected = {11: milk, 12: small_milk, 42: kefir}.get(pid)
            if selected:
                count = needs[0].amount if needs[0].unit == "уп" else selected.count
                selected = Offer(selected.pid, selected.name, count,
                                 selected.cost // selected.count * count,
                                 selected.amount // selected.count * count,
                                 selected.unit, selected.stock)
                return Basket(store, needs, [[selected]])
            return Basket(store, needs, [[milk, kefir, small_milk]])

        compare.side_effect = results
        self.refresh("vv")
        def form_data():
            page = self.client.get(self.base + "?live=1")
            ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
            return {"store": "vv", "revision": self.revision, "request_id": ticket.request_id,
                    "line_id": self.line.pk}

        data = form_data()
        self.client.post(self.base + "live/choose/", {**data, "offer_key": "42"})
        data = form_data()
        search.return_value = SimpleNamespace(basket=Basket("vv", needs, [[small_milk]]))
        alternatives = self.client.post(self.base + "live/analogs/", {**data, "q": "молоко 450 мл"})
        self.assertEqual((search.call_args.kwargs["needs"][0].amount, search.call_args.kwargs["needs"][0].unit), (1000, "мл"))
        token = alternatives.context["substitute_options"][0]["token"]
        selected = self.client.post(self.base + "live/choose/", {**data, "searched_offer": token}, follow=True)
        self.assertEqual(selected.context["live_stores"]["vv"]["snapshot"].basket.quantities, {12: 3})
        self.assertEqual(self.refresh("vv").status_code, 302)
        refreshed = self.client.get(self.base + "?live=1")
        basket = refreshed.context["live_stores"]["vv"]["snapshot"].basket
        self.assertEqual((basket.at(0).count, basket.at(0).cost), (3, 31500))
        self.assertEqual((basket.needs[0].amount, basket.needs[0].unit), (1000, "мл"))
        from storefront.services.quantities import included_basket
        self.assertFalse(included_basket(basket, check_quantity=True).issue)

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    @patch("storefront.services.purchase_quantities.search_live_comparison")
    def test_undo_unavailable_same_unit_alternative_keeps_store_quantity(self, quantity_search, compare, search):
        needs = parse(self.purchase.text)
        milk = Offer(11, "Молоко 1 л", 1, 10000, 1000, "мл", 5)
        alternative = Offer(12, "Молоко другая марка 1 л", 1, 11000, 1000, "мл", 5)
        compare.return_value = Basket("vv", needs, [[milk, alternative]])
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
        data = {"store": "vv", "revision": self.revision, "request_id": ticket.request_id,
                "line_id": self.line.pk}
        self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "offer_key": "12"}).status_code, 302)
        changed_need = Offer(12, "Молоко другая марка 1 л", 2, 22000, 2000, "мл", 5)
        quantity_search.return_value = Basket("vv", needs, [[changed_need, milk]])
        page = self.client.get(self.base + "?live=1")
        data["request_id"] = page.context["live_stores"]["vv"]["snapshot"].ticket.request_id
        changed = self.client.post(f"/purchases/{self.purchase.pk}/lines/{self.line.pk}/quantity/", {
            **data, "expected_product_id": "12", "live": "1", "step": "1", "quantity": "1",
        }, follow=True)
        self.assertEqual(changed.status_code, 200)
        self.line.refresh_from_db()
        self.assertEqual(self.line.quantities.get("undo-target:vv"), [2000, "мл"])

        from storefront.services.live_search import PIN_UNVERIFIED
        compare.return_value = Basket("vv", needs, [[milk]], errors={0: PIN_UNVERIFIED})
        self.assertEqual(self.refresh("vv").status_code, 302)
        page = self.client.get(self.base + "?live=1")
        data["request_id"] = page.context["live_stores"]["vv"]["snapshot"].ticket.request_id

        def restore(text, store, address, *, needs, pinned):
            self.assertEqual((needs[0].amount, needs[0].unit), (2000, "мл"))
            self.assertEqual(pinned[0], 11)
            return Basket(store, needs, [[Offer(11, "Молоко 1 л", 2, 20000, 2000, "мл", 5)]])

        with patch("storefront.services.store_offer_choices.search_live_comparison", side_effect=restore):
            undone = self.client.post(self.base + "live/choose/", {**data, "action": "undo"}, follow=True)
        self.assertEqual(undone.status_code, 200)
        basket = undone.context["live_stores"]["vv"]["snapshot"].basket
        self.assertEqual((basket.at(0).count, basket.at(0).amount), (2, 2000))
        self.assertFalse(undone.context["rows"][0]["right"]["quantity_issue"])

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_undo_weighted_substitute_uses_original_request_unit(self, compare, search):
        needs = parse(self.purchase.text)
        milk = Offer(11, "Молоко 1 л", 1, 10000, 1000, "мл", 5)
        cottage = Offer(42, "Творог развесной", 1, 6000, 500, "г", 5, weighted=True)
        compare.return_value = Basket("vv", needs, [[milk, cottage]])
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
        data = {"store": "vv", "revision": self.revision, "request_id": ticket.request_id,
                "line_id": self.line.pk}
        self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "offer_key": "42"}).status_code, 302)
        self.line.refresh_from_db()
        self.assertEqual(self.line.quantities.get("undo-target:vv"), [1000, "мл"])
        page = self.client.get(self.base + "?live=1")
        data["request_id"] = page.context["live_stores"]["vv"]["snapshot"].ticket.request_id

        def restore(text, store, address, *, needs, pinned):
            self.assertEqual((needs[0].amount, needs[0].unit), (1000, "мл"))
            self.assertEqual(pinned[0], 11)
            return Basket(store, needs, [[milk]])

        with patch("storefront.services.store_offer_choices.search_live_comparison", side_effect=restore):
            undone = self.client.post(self.base + "live/choose/", {**data, "action": "undo"}, follow=True)
        self.assertEqual(undone.status_code, 200)
        self.assertEqual(undone.context["live_stores"]["vv"]["snapshot"].basket.quantities, {11: 1})

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_new_replacement_undoes_to_manually_restored_article(self, compare, search):
        needs = parse(self.purchase.text)
        article_a = Offer(11, "Молоко A 1 л", 1, 10000, 1000, "мл", 5)
        article_b = Offer(12, "Молоко B 1 л", 1, 11000, 1000, "мл", 5)
        article_c = Offer(13, "Молоко C 1 л", 1, 12000, 1000, "мл", 5)

        def results(text, store, address, *, needs=None, pinned=None):
            needs = parse(text) if needs is None else needs
            if (pinned or {}).get(0) == 12:
                return Basket(store, needs, [[article_b, article_a, article_c]])
            if (pinned or {}).get(0) == 11:
                return Basket(store, needs, [[article_b, article_a, article_c]], picks={0: 1})
            return Basket(store, needs, [[article_a, article_b, article_c]])

        compare.side_effect = results
        self.refresh("vv")

        def choose(**fields):
            page = self.client.get(self.base + "?live=1")
            ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
            return self.client.post(self.base + "live/choose/", {
                "store": "vv", "revision": self.revision, "request_id": ticket.request_id,
                "line_id": self.line.pk, **fields,
            }, follow=True)

        self.assertEqual(choose(offer_key="12").status_code, 200)
        self.assertEqual(self.refresh("vv").status_code, 302)
        manually_restored = choose(offer_key="11")
        self.assertEqual(manually_restored.status_code, 200)
        self.assertNotContains(manually_restored, 'class="undo-substitution-form"')
        self.assertEqual(manually_restored.context["live_stores"]["vv"]["snapshot"].basket.at(0).pid, 11)

        self.assertEqual(self.refresh("vv").status_code, 302)
        page = self.client.get(self.base + "?live=1")
        self.assertEqual(page.context["live_stores"]["vv"]["snapshot"].basket.at(0).pid, 11)
        self.assertNotContains(page, 'class="undo-substitution-form"')
        replaced_again = choose(offer_key="13")
        self.assertEqual(replaced_again.status_code, 200)
        self.line.refresh_from_db()
        self.assertEqual(self.line.quantities.get("original:vv"), 11)

        cancelled = choose(action="undo")
        self.assertEqual(cancelled.status_code, 200)
        basket = cancelled.context["live_stores"]["vv"]["snapshot"].basket
        self.assertEqual(basket.at(0).pid, 11)
        self.assertEqual(basket.quantities, {11: 1})

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_unavailable_pinned_article_can_be_replaced_or_undone(self, compare, search):
        needs = parse(self.purchase.text)
        original = Offer(11, "Молоко 1 л", 1, 10000, 1000, "мл", 5)
        alternative = Offer(12, "Молоко 2,5%, 1 л", 1, 12000, 1000, "мл", 5)
        compare.return_value = Basket("vv", needs, [[original, alternative]])
        self.refresh("vv")
        for action in ("undo", "search"):
            with self.subTest(action=action):
                page = self.client.get(self.base + "?live=1")
                ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
                data = {"store": "vv", "revision": self.revision, "request_id": ticket.request_id,
                        "line_id": self.line.pk}
                if action == "search":
                    compare.return_value = Basket("vv", needs, [[original, alternative]])
                    self.refresh("vv")
                    page = self.client.get(self.base + "?live=1")
                    data["request_id"] = page.context["live_stores"]["vv"]["snapshot"].ticket.request_id
                self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "offer_key": "12"}).status_code, 302)
                different = Offer(13, "Milk 500 ml", 2, 20000, 1000, original.unit, 5)
                compare.return_value = Basket("vv", needs, [[different, original]], errors={0: PIN_UNVERIFIED})
                self.refresh("vv")
                page = self.client.get(self.base + "?live=1")
                snapshot = page.context["live_stores"]["vv"]["snapshot"]
                self.assertIsNone(snapshot.basket.at(0))
                self.assertContains(page, "Найти товар")
                self.assertContains(page, "Отменить замену")
                data["request_id"] = snapshot.ticket.request_id
                if action == "undo":
                    response = self.client.post(self.base + "live/choose/", {**data, "action": "undo"}, follow=True)
                else:
                    search.return_value = SimpleNamespace(basket=Basket("vv", needs, [[original]]))
                    result = self.client.post(self.base + "live/analogs/", {**data, "q": "молоко"})
                    self.assertEqual(result.status_code, 200)
                    token = result.context["substitute_options"][0]["token"]
                    response = self.client.post(self.base + "live/choose/", {**data, "searched_offer": token}, follow=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["live_stores"]["vv"]["snapshot"].basket.quantities, {11: 1})

    @patch("storefront.services.live_purchase_search.search_live_comparison")
    def test_undo_hidden_when_original_unavailable_or_extra(self, compare):
        needs = parse(self.purchase.text)
        initial = Offer(11, "Milk 1 L", 1, 10000, 1000, needs[0].unit, 5)
        alternate = Offer(12, "Milk A", 1, 11000, 1000, needs[0].unit, 5)
        third = Offer(13, "Milk B", 1, 12000, 1000, needs[0].unit, 5)
        compare.return_value = Basket("vv", needs, [[initial, alternate, third]])
        self.refresh("vv")
        def choose(**fields):
            page = self.client.get(self.base + "?live=1")
            ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
            return self.client.post(self.base + "live/choose/", {
                "store": "vv", "revision": self.revision, "request_id": ticket.request_id,
                "line_id": self.line.pk, **fields,
            }, follow=True)
        self.assertEqual(choose(offer_key="12").status_code, 200)
        page = choose(offer_key="11")
        self.assertFalse(page.context["rows"][0]["right_demo_selected_key"])
        self.assertNotContains(page, 'class="undo-substitution-form"')
        page = choose(offer_key="12")
        page = choose(action="add", offer_key="11")
        self.assertFalse(page.context["rows"][0]["right_demo_selected_key"])
        compare.return_value = Basket("vv", needs, [[third]], errors={0: PIN_UNVERIFIED})
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        self.assertFalse(page.context["rows"][0]["right_demo_selected_key"])

    @patch("storefront.services.live_purchase_search.search_store")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
    @patch("storefront.services.purchase_quantities.search_live_comparison")
    def test_undo_remains_available_after_single_store_quantity_change(self, quantity_search, compare, search):
        needs = parse(self.purchase.text)
        milk = Offer(11, "Milk 1 L", 1, 10000, 1000, needs[0].unit, 5)
        alternative = Offer(12, "Kefir 900 g", 1, 9000, 900, "g", 5)
        compare.return_value = Basket("vv", needs, [[milk, alternative]])
        self.refresh("vv")
        ticket = self.client.get(self.base + "?live=1").context["live_stores"]["vv"]["snapshot"].ticket
        data = {"store": "vv", "revision": self.revision, "line_id": self.line.pk,
                "request_id": ticket.request_id}
        self.assertEqual(self.client.post(self.base + "live/choose/", {**data, "offer_key": "12"}).status_code, 302)
        page = self.client.get(self.base + "?live=1")
        ticket = page.context["live_stores"]["vv"]["snapshot"].ticket
        quantity_search.return_value = Basket("vv", needs, [[
            Offer(12, "Kefir 900 g", 2, 18000, 1800, "g", 5), milk,
        ]])
        quantity_url = f"/purchases/{self.purchase.pk}/lines/{self.line.pk}/quantity/"
        changed = self.client.post(quantity_url, {
            **data, "request_id": ticket.request_id, "expected_product_id": "12",
            "live": "1", "step": "1", "quantity": "1",
        }, follow=True)
        self.assertEqual(changed.status_code, 200)
        self.line.refresh_from_db()
        self.assertEqual(self.line.quantities.get("original:vv"), 11)
        self.assertContains(changed, 'class="undo-substitution-form"')

    def test_demo_comparison_uses_catalogue_illustrations(self):
        self.assertContains(self.client.get("/demo/"), "catalog-product-image--milk-liter")
        self.assertContains(self.client.get(self.base), "catalog-product-image--milk-liter")

    @patch("storefront.services.live_search.Client")
    @patch("storefront.services.live_purchase_search.search_live_comparison")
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

    @patch("storefront.services.live_purchase_search.search_live_comparison")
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

    @patch("storefront.services.live_purchase_search.search_live_comparison")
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
