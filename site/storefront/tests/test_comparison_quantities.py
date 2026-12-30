from unittest.mock import patch

from django.test import Client, TestCase

from agregatorik.model import Basket, Offer, parse
from agregatorik.stores import StoreError
from storefront.models import Purchase, PurchaseOfferChoice, PurchaseStoreSearch
from storefront.services.quantities import included_basket
from storefront.services.store_searches import read_store_search


class ComparisonQuantityTests(TestCase):
    def setUp(self):
        self.client.post("/", {"text": "Молоко 1 л", "address": "Тверская, 13"})
        self.purchase = Purchase.objects.get()
        self.line = self.purchase.lines.get()
        self.base = f"/purchases/{self.purchase.pk}/comparison/"
        self.endpoint = f"/purchases/{self.purchase.pk}/lines/{self.line.pk}/quantity/"
        self.search = self.enterContext(patch("storefront.services.live_purchase_search.search_live_comparison"))
        self.single = self.enterContext(patch("storefront.services.purchase_quantities.search_live_comparison"))
        self.search.side_effect = self.single.side_effect = self.result

    @staticmethod
    def result(text, store, address, *, needs=None, pinned=None, alternative_needs=None):
        needs = parse(text) if needs is None else needs
        rows = []
        for index, need in enumerate(needs):
            ids = [12, 11] if (pinned or {}).get(index) == 12 else [11, 12]
            row = []
            for article in ids:
                count = need.amount if need.unit == "уп" else (need.amount + 999) // 1000
                if count <= 5:
                    row.append(Offer(article, f"Молоко {article}", count, count * article * 1000,
                                     count * 1000, "мл", 5))
            rows.append(row)
        return Basket(store, needs, rows)

    def refresh(self, store):
        return self.client.post(self.base + "live/refresh/", {"store": store, "revision": self.purchase.revision})

    def snapshot(self, store):
        return read_store_search(owner_id=self.purchase.owner, purchase_id=self.purchase.pk, store=store)

    def edit(self, store, value, *, request_id="", live=True):
        selected = self.snapshot(store).basket.at(0) if live and store != "all" else None
        return self.client.post(self.endpoint, {
            "store": store, "quantity": value, "request_id": request_id,
            "expected_product_id": selected.pid if selected else "",
            "revision": self.purchase.revision, "live": "1" if live else "",
        }, follow=True)

    def test_standalone_demo_uses_normal_quantity_navigation_and_saved_pages_use_ajax(self):
        demo = self.client.get("/demo/")
        self.assertNotContains(demo, "live-comparison.js")
        self.assertContains(demo, "storefront/comparison.js")
        self.assertContains(demo, 'action="/demo/quantity/"')
        self.assertContains(self.client.get(self.base), "storefront/live-comparison.js")
        self.assertContains(self.client.get(self.base + "?live=1"), "storefront/live-comparison.js")
        self.search.assert_not_called()

    def test_isolated_quantity_survives_refresh_and_common_quantity_keeps_article(self):
        self.refresh("lenta")
        self.refresh("vv")
        ticket = self.snapshot("vv").ticket
        self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.purchase.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "offer_key": "12",
        })
        review = self.edit("vv", "3", request_id=self.snapshot("vv").ticket.request_id)
        self.assertRegex(review.content.decode(), r'data-quantity-scope="vv"[^>]*>(?:(?!</form>)[\s\S])*?<input name="quantity" value="3"')
        self.assertNotContains(review, "Упаковок:")
        self.assertEqual(self.snapshot("vv").basket.quantities, {12: 3})
        self.assertEqual(self.snapshot("lenta").basket.quantities, {11: 1})
        self.assertEqual(self.edit("vv", "4", request_id=ticket.request_id).status_code, 409)
        self.purchase.refresh_from_db()
        self.assertEqual(parse(self.purchase.text)[0].amount, 1000)
        self.refresh("vv")
        self.assertEqual(self.snapshot("vv").basket.quantities, {12: 3})
        response = self.edit("all", "2")
        self.assertEqual(response.context["rows"][0]["label"], "молоко · 2 л")
        self.purchase.refresh_from_db()
        self.line.refresh_from_db()
        self.assertNotIn("lv-vv", self.line.quantities)
        self.refresh("lenta")
        self.refresh("vv")
        self.assertEqual(self.snapshot("lenta").basket.quantities, {11: 2})
        self.assertEqual(self.snapshot("vv").basket.quantities, {12: 2})

    def test_undo_after_unavailable_pin_and_common_quantity_change(self):
        from storefront.services.live_search import PIN_UNVERIFIED
        self.refresh("lenta")
        self.refresh("vv")
        self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.purchase.revision, "request_id": self.snapshot("vv").ticket.request_id,
            "line_id": self.line.pk, "offer_key": "12",
        })
        fresh = self.result(self.purchase.text, "vv", self.purchase.address)
        fresh.choices[0] = fresh.choices[0][:1]
        fresh.errors[0] = PIN_UNVERIFIED
        self.search.side_effect = None
        self.search.return_value = fresh
        self.refresh("vv")
        self.assertIsNone(self.snapshot("vv").basket.at(0))
        self.assertEqual(self.edit("all", "2").status_code, 200)
        self.purchase.refresh_from_db()
        self.assertIsNone(self.snapshot("vv").basket.at(0))
        def recheck_milk(text, store, address, *, needs=None, pinned=None):
            need = needs[0]
            count = (need.amount + 499) // 500
            item = Offer(11, "Молоко 500 мл", count, count * 5000, count * 500, "мл", 5)
            return Basket(store, needs, [[item]])
        with patch("storefront.services.store_offer_choices.search_live_comparison", side_effect=recheck_milk) as recheck:
            response = self.client.post(self.base + "live/choose/", {
                "store": "vv", "revision": self.purchase.revision, "request_id": self.snapshot("vv").ticket.request_id,
                "line_id": self.line.pk, "action": "undo",
            }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.snapshot("vv").basket.at(0).count, 4)
        self.assertEqual(self.snapshot("vv").basket.quantities, {11: 4})
        self.assertEqual(recheck.call_args.kwargs["needs"][0].amount, 2000)

    def test_common_quantity_updates_undo_target_when_store_search_failed(self):
        from agregatorik.stores import StoreError

        self.refresh("lenta")
        self.refresh("vv")
        ticket = self.snapshot("lenta").ticket
        self.client.post(self.base + "live/choose/", {
            "store": "lenta", "revision": self.purchase.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "offer_key": "12",
        })
        self.search.side_effect = StoreError("temporary retailer failure")
        self.assertEqual(self.refresh("lenta").status_code, 302)
        self.assertTrue(self.snapshot("lenta").is_stale)

        def recalculate(text, store, address, *, needs, pinned):
            self.assertEqual(store, "vv")
            self.assertEqual((needs[0].amount, needs[0].unit), (2000, "мл"))
            return Basket(store, needs, [[Offer(11, "Молоко 1 л", 2, 20000, 2000, "мл", 5)]])

        self.single.side_effect = recalculate
        self.assertEqual(self.edit("all", "2").status_code, 200)
        self.purchase.refresh_from_db()
        self.line.refresh_from_db()
        self.assertEqual(self.line.quantities.get("undo-target:lenta"), [2000, "мл"])

        def recover(text, store, address, *, needs=None, pinned=None):
            needs = parse(text) if needs is None else needs
            self.assertEqual((needs[0].amount, needs[0].unit), (2000, "мл"))
            self.assertEqual(pinned[0], 12)
            return Basket(store, needs, [[
                Offer(12, "Молоко другая марка 1 л", 2, 22000, 2000, "мл", 5),
                Offer(11, "Молоко 1 л", 2, 20000, 2000, "мл", 5),
            ]])

        self.search.side_effect = recover
        self.assertEqual(self.refresh("lenta").status_code, 302)
        ticket = self.snapshot("lenta").ticket
        undone = self.client.post(self.base + "live/choose/", {
            "store": "lenta", "revision": self.purchase.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "action": "undo",
        })
        self.assertEqual(undone.status_code, 302)
        basket = self.snapshot("lenta").basket
        self.assertEqual((basket.at(0).pid, basket.at(0).count, basket.needs[0].amount), (11, 2, 2000))
        self.assertFalse(included_basket(basket, check_quantity=True).issue)

    def prepare_selected_alternative(self):
        from math import ceil

        milk = Offer(11, "Молоко 1 л", 1, 10000, 1000, "мл", 40)
        kefir = Offer(42, "Кефир 900 г", 1, 9000, 900, "г", 40)
        requested = []

        def market(text, store, address, *, needs=None, pinned=None, alternative_needs=None):
            needs = parse(text) if needs is None else needs
            requested.append((store, needs[0].amount, needs[0].unit, (pinned or {}).get(0)))
            selected = (pinned or {}).get(0)
            need = needs[0]
            if selected == 42:
                count = need.amount if need.unit == "уп" else ceil(need.amount / 900)
                item = Offer(42, kefir.name, count, count * 9000, count * 900, "г", 40)
                return Basket(store, needs, [[item]])
            if selected == 11:
                count = need.amount if need.unit == "уп" else ceil(need.amount / 1000)
                item = Offer(11, milk.name, count, count * 10000, count * 1000, "мл", 40)
                return Basket(store, needs, [[item]])
            return Basket(store, needs, [[milk, kefir]])

        self.search.side_effect = self.single.side_effect = market
        self.refresh("lenta")
        self.refresh("vv")
        ticket = self.snapshot("lenta").ticket
        self.client.post(self.base + "live/choose/", {
            "store": "lenta", "revision": self.purchase.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "offer_key": "42",
        })
        return market, requested

    def test_selected_alternative_quantity_survives_two_common_changes_around_store_failure(self):
        from agregatorik.stores import StoreError
        market, requested = self.prepare_selected_alternative()
        self.assertEqual(self.edit("all", "2").status_code, 200)
        self.purchase.refresh_from_db()

        self.search.side_effect = StoreError("temporary failure")
        self.assertEqual(self.refresh("lenta").status_code, 302)
        self.assertTrue(self.snapshot("lenta").is_stale)
        self.assertEqual(self.edit("all", "3").status_code, 200)
        self.purchase.refresh_from_db()

        self.search.side_effect = market
        self.assertEqual(self.refresh("lenta").status_code, 302)
        basket = self.snapshot("lenta").basket
        self.line.refresh_from_db()
        self.assertEqual((basket.at(0).pid, basket.at(0).count, basket.at(0).cost), (42, 3, 27000),
                         f"needs={requested}; quantities={self.line.quantities}")
        self.assertFalse(included_basket(basket, check_quantity=True).issue)

    def test_first_common_change_after_replacement_and_store_failure_uses_saved_basis(self):
        from agregatorik.stores import StoreError
        market, requested = self.prepare_selected_alternative()
        self.search.side_effect = StoreError("temporary failure")
        self.refresh("lenta")
        self.assertTrue(self.snapshot("lenta").is_stale)
        self.assertEqual(self.edit("all", "2").status_code, 200)
        self.purchase.refresh_from_db()
        self.search.side_effect = market
        self.assertEqual(self.refresh("lenta").status_code, 302)
        basket = self.snapshot("lenta").basket
        self.assertEqual((basket.at(0).pid, basket.at(0).count), (42, 2), f"needs={requested}")
        self.assertFalse(included_basket(basket, check_quantity=True).issue)

    def test_first_demo_common_change_after_replacement_uses_saved_basis(self):
        self.prepare_selected_alternative()
        self.assertEqual(self.edit("all", "2", live=False).status_code, 200)
        self.purchase.refresh_from_db()
        self.assertEqual(self.refresh("lenta").status_code, 302)
        basket = self.snapshot("lenta").basket
        self.assertEqual(basket.quantities, {42: 2})
        self.assertEqual(basket.at(0).cost, 18000)

    def test_test_comparison_quantity_updates_live_undo_target(self):
        self.refresh("lenta")
        self.refresh("vv")
        ticket = self.snapshot("lenta").ticket
        self.client.post(self.base + "live/choose/", {
            "store": "lenta", "revision": self.purchase.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "offer_key": "12",
        })
        changed = self.client.post(self.endpoint, {
            "store": "all", "quantity": "2", "revision": self.purchase.revision,
        }, follow=True)
        self.assertEqual(changed.status_code, 200)
        self.purchase.refresh_from_db()
        self.line.refresh_from_db()
        self.assertEqual(self.line.quantities.get("undo-target:lenta"), [2000, "мл"])

        self.search.side_effect = self.result
        self.assertEqual(self.refresh("lenta").status_code, 302)
        ticket = self.snapshot("lenta").ticket
        undone = self.client.post(self.base + "live/choose/", {
            "store": "lenta", "revision": self.purchase.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "action": "undo",
        })
        self.assertEqual(undone.status_code, 302)
        basket = self.snapshot("lenta").basket
        self.assertEqual((basket.at(0).pid, basket.at(0).count, basket.needs[0].amount), (11, 2, 2000))
        self.assertFalse(included_basket(basket, check_quantity=True).issue)

    def test_common_quantity_refreshes_only_the_changed_line_in_ready_stores(self):
        self.purchase.text += "\nМолоко 2 л"
        self.purchase.save(update_fields=["text"])
        self.purchase.lines.create(position=1, text="Молоко 2 л")
        for store in ("lenta", "vv"):
            self.refresh(store)
        previous = {store: self.snapshot(store).basket.at(1) for store in ("lenta", "vv")}
        self.search.reset_mock()
        self.single.reset_mock()
        response = self.edit("all", "3")
        self.assertEqual(response.context["rows"][0]["label"], "молоко · 3 л")
        self.search.assert_not_called()
        self.assertEqual(self.single.call_count, 2)
        for call in self.single.call_args_list:
            self.assertEqual(len(call.kwargs["needs"]), 1)
        for store in ("lenta", "vv"):
            basket = self.snapshot(store).basket
            self.assertEqual(basket.at(1), previous[store])
            self.assertEqual(basket.at(0).count, 3)

    def test_unavailable_quantity_keeps_previous_offer_and_foreign_session_cannot_write(self):
        self.refresh("lenta")
        ticket = self.snapshot("lenta").ticket
        self.assertContains(self.edit("lenta", "6", request_id=ticket.request_id), "Магазин не подтвердил это количество")
        self.assertEqual(self.snapshot("lenta").basket.quantities, {11: 1})
        self.assertEqual(Client().post(self.endpoint, {"store": "all", "quantity": "2"}).status_code, 404)

    def test_demo_saved_comparison_has_independent_quantities(self):
        response = self.edit("lenta", "3", live=False)
        self.assertRegex(response.content.decode(), r'data-quantity-scope="lenta"[^>]*>(?:(?!</form>)[\s\S])*?<input name="quantity" value="3"')
        self.assertNotContains(response, "Упаковок:")
        self.assertContains(response, "300 ₽")
        response = self.edit("all", "2", live=False)
        self.assertContains(response, "200 ₽")

    def test_demo_comparison_ignores_live_weighted_quantity_pin(self):
        self.line.quantities = {"pin-target:vv": [500, "г"]}
        self.line.save(update_fields=["quantities"])

        page = self.client.get(self.base)

        self.assertEqual(page.context["rows"][0]["left"]["quantity_control"]["value"], "1")
        self.assertEqual(page.context["rows"][0]["left"]["price"], "100 ₽")

    def test_demo_substitute_cost_scales_with_the_saved_common_quantity(self):
        PurchaseOfferChoice.objects.create(
            line=self.line, store="vv", revision=self.purchase.revision, offer_key="test-sub-0",
        )
        response = self.edit("all", "2", live=False)
        self.assertEqual(response.context["rows"][0]["left"]["price"], "200 ₽")
        self.assertEqual(response.context["rows"][0]["right"]["price"], "360 ₽")
        self.assertEqual(response.context["rows"][0]["right"]["quantity_control"]["value"], "2")
        alternative = response.context["rows"][0]["substitute_options"][0]
        self.assertEqual((alternative["price"], alternative["price_difference"]), ("360 ₽", "0 ₽"))

    def test_short_offer_is_incomplete_for_comparison_and_handoff(self):
        self.edit("all", "2", live=False)
        self.purchase.refresh_from_db()
        def short_offer(text, store, address, *, needs=None, pinned=None):
            needs = parse(text) if needs is None else needs
            return Basket(store, needs, [[Offer(11, "Молоко 1 л", 1, 10000, 1000, "мл", 4)]])
        self.search.side_effect = short_offer
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        review = page.context["basket_reviews"][1]
        self.assertEqual(review["selected"], 0)
        self.assertEqual(review["remaining"], 1)
        self.assertIn("неполная проверка", page.context["vv"]["coverage_label"])
        self.assertTrue(page.context["rows"][0]["right"]["unresolved"], page.context["rows"][0]["right"])
        self.assertEqual(len(review["missing"]), 1)
        self.assertIn("Недостаточное количество", review["missing"][0]["reason"])
        included = included_basket(self.snapshot("vv").basket, check_quantity=True)
        self.assertEqual(included.selected, [])
        self.assertTrue(included.issue)
        handoff = self.client.post(self.base + "live/vv/handoff/", {
            "action": "review", "revision": self.purchase.revision,
        }, follow=True)
        self.assertContains(handoff, "Передача недоступна")
        self.assertNotContains(handoff, "Подтвердить состав")

    def test_demo_common_and_store_steps_keep_unit_price_and_count_consistent(self):
        def step(store, revision, quantity="1"):
            response = self.client.post(self.endpoint, {
                "store": store, "step": "1", "quantity": quantity, "revision": revision,
            }, follow=True)
            self.assertEqual(response.status_code, 200)
            return response.context["rows"][0]["left"]

        initial = self.client.get(self.base).context["rows"][0]["left"]
        self.assertEqual((initial["quantity_control"]["value"], initial["unit_price"], initial["price"]),
                         ("1", "100 ₽", "100 ₽"))
        both = step("all", self.purchase.revision)
        self.assertEqual((both["quantity_control"]["value"], both["unit_price"], both["price"]),
                         ("2", "100 ₽", "200 ₽"))
        self.purchase.refresh_from_db()
        single = step("lenta", self.purchase.revision, both["quantity_control"]["value"])
        self.assertEqual((single["quantity_control"]["value"], single["unit_price"], single["price"]),
                         ("3", "100 ₽", "300 ₽"))

    def test_common_count_uses_original_portion_and_always_displays_pieces(self):
        for text, expected, updated in (("Хлеб 200 г", "1", 600), ("Яйца 4 шт", "4", 3)):
            with self.subTest(text=text):
                self.purchase.text = text
                self.purchase.save(update_fields=["text"])
                self.line.text = text
                self.line.quantities = {}
                self.line.save(update_fields=["text", "quantities"])
                self.client.get(self.base)
                first = self.client.get(self.base).context["rows"][0]["quantity_common"]
                self.assertEqual((first["value"], first["unit"]), (expected, "шт"))
                response = self.edit("all", "3", live=False)
                self.purchase.refresh_from_db()
                self.assertEqual(parse(self.purchase.text)[0].amount, updated)
                control = response.context["rows"][0]["quantity_common"]
                self.assertEqual((control["value"], control["unit"]), ("3", "шт"))

    def test_common_count_uses_selected_egg_pack_size_in_both_stores(self):
        self.purchase.text = self.line.text = "Яйцо куриное С1 10 шт"
        self.purchase.save(update_fields=["text"])
        self.line.save(update_fields=["text"])

        def eggs(text, store, address, *, needs=None, pinned=None):
            needs = parse(text) if needs is None else needs
            rows = []
            for need in needs:
                count = (need.amount + 9) // 10
                rows.append([Offer(42, "Яйца С1, 10 шт", count, count * 10000, count * 10, "шт", 5)])
            return Basket(store, needs, rows)

        self.search.side_effect = self.single.side_effect = eggs
        for store in ("lenta", "vv"):
            self.refresh(store)
        page = self.client.get(self.base + "?live=1")
        self.assertEqual(page.context["rows"][0]["quantity_common"]["value"], "1")
        response = self.client.post(self.endpoint, {
            "store": "all", "step": "1", "quantity": "1",
            "revision": self.purchase.revision, "live": "1",
        }, follow=True)
        self.purchase.refresh_from_db()
        self.assertEqual(parse(self.purchase.text)[0].amount, 20)
        self.assertEqual(response.context["rows"][0]["quantity_common"]["value"], "2")
        for store in ("lenta", "vv"):
            self.assertEqual(self.snapshot(store).basket.quantities, {42: 2})
        self.assertEqual(self.client.get(self.base + "?live=1").context["rows"][0]["quantity_common"]["value"], "2")

    def test_piece_request_matches_pack_count_without_false_quantity_warning(self):
        self.purchase.text = self.line.text = "Хлеб 1 шт"
        self.purchase.save(update_fields=["text"])
        self.line.save(update_fields=["text"])
        needs = parse(self.purchase.text)
        self.search.side_effect = lambda text, store, address: Basket(
            store, needs, [[Offer(42, "Хлеб 200 г", 1, 10000, 200, "г", 5)]]
        )
        for store in ("lenta", "vv"):
            self.refresh(store)
        page = self.client.get(self.base + "?live=1")
        self.assertNotContains(page, "Количество нельзя сопоставить с запросом")
        self.assertFalse(page.context["rows"][0]["unresolved"])

    def test_common_count_after_replacement_in_different_pack_unit(self):
        needs = parse(self.purchase.text)
        milk = Offer(11, "Молоко 1 л", 1, 10000, 1000, "мл", 5)
        kefir = Offer(42, "Кефир 290 г", 1, 5000, 290, "г", 5)
        for store, other in (("lenta", "vv"), ("vv", "lenta")):
            with self.subTest(store=store):
                self.search.side_effect = lambda text, key, address, **kwargs: Basket(
                    key, needs, [[kefir, milk]] if key == store else [[milk]]
                )
                for key in ("lenta", "vv"):
                    self.refresh(key)
                def recalculate(text, key, address, *, needs, pinned):
                    need = needs[0]
                    chosen = kefir if key == store else milk
                    self.assertEqual(pinned[0], chosen.pid)
                    self.assertEqual((need.amount, need.unit), (2, "уп") if key == store else (2000, "мл"))
                    return Basket(key, needs, [[Offer(chosen.pid, chosen.name, 2, chosen.cost * 2, chosen.amount * 2, chosen.unit, 5)]])
                self.single.side_effect = recalculate
                response = self.edit("all", "2")
                self.assertEqual(response.context["rows"][0]["label"], "молоко · 2 л")
                self.purchase.refresh_from_db()
                self.line.refresh_from_db()
                self.assertEqual(self.snapshot(store).basket.quantities, {42: 2})
                self.assertEqual(self.snapshot(other).basket.quantities, {11: 2})
                self.assertEqual(self.line.quantities.get("lv-"+store), [2, "уп"])
                self.assertNotContains(response, "Количество нельзя сопоставить с запросом")
                self.assertEqual(self.client.get(self.base + "?live=1").context["rows"][0]["quantity_common"]["value"], "2")
                self.purchase.text = self.line.text = "Молоко 1 л"
                self.purchase.save(update_fields=["text"])
                self.line.quantities = {}
                self.line.save(update_fields=["text", "quantities"])

    def test_common_plus_accepts_selected_product_with_different_unit(self):
        needs = parse(self.purchase.text)
        milk = Offer(11, "Молоко 500 мл", 2, 10000, 1000, "мл", 5)
        kefir = Offer(42, "Кефир 900 г", 1, 9000, 900, "г", 40)
        self.search.side_effect = lambda text, store, address, **kwargs: Basket(
            store, needs, [[milk, kefir]] if store == "vv" else [[milk]],
        )
        self.refresh("lenta")
        self.refresh("vv")
        ticket = self.snapshot("vv").ticket
        self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.purchase.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "offer_key": "42",
        })

        def recalculate(text, store, address, *, needs, pinned, alternative_needs=None):
            need = needs[0]
            if store == "vv":
                self.assertEqual((alternative_needs[0].amount, alternative_needs[0].unit), (2000, "мл"))
                self.assertEqual((need.amount, need.unit), (2, "уп"))
                offer = Offer(42, "Кефир 900 г", 2, 18000, 1800, "г", 40)
            else:
                self.assertEqual((need.amount, need.unit), (2000, "мл"))
                offer = Offer(11, "Молоко 500 мл", 4, 20000, 2000, "мл", 5)
            self.assertEqual(pinned[0], offer.pid)
            return Basket(store, needs, [[offer]])

        self.single.side_effect = recalculate
        response = self.client.post(self.endpoint, {
            "store": "all", "step": "1", "quantity": "1",
            "revision": self.purchase.revision, "live": "1",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["rows"][0]["right"]["quantity_issue"])
        self.assertEqual(self.snapshot("vv").basket.quantities, {42: 2})
        self.assertEqual(self.snapshot("lenta").basket.quantities, {11: 4})
        self.line.refresh_from_db()
        self.assertEqual(self.line.quantities.get("lv-vv"), [2, "уп"])

        self.purchase.refresh_from_db()
        scaled_kefir = Offer(42, "Кефир 900 г", 2, 18000, 1800, "г", 40)
        def refreshed(text, store, address, *, needs=None, pinned=None, alternative_needs=None):
            needs = parse(text) if needs is None else needs
            if store == "vv":
                self.assertEqual((alternative_needs[0].amount, alternative_needs[0].unit), (2000, "мл"))
                self.assertEqual((needs[0].amount, needs[0].unit), (2, "уп"))
                return Basket(store, needs, [[scaled_kefir, Offer(11, "Молоко 500 мл", 2, 10000, 1000, "мл", 5)]])
            return Basket(store, needs, [[milk]])

        self.search.side_effect = refreshed
        self.assertEqual(self.refresh("vv").status_code, 302)
        self.assertFalse(self.client.get(self.base + "?live=1").context["rows"][0]["right"]["quantity_issue"])

        ticket = self.snapshot("vv").ticket

        def recheck_original(text, store, address, *, needs, pinned):
            self.assertEqual((needs[0].amount, needs[0].unit), (2000, "мл"))
            self.assertEqual(pinned[0], milk.pid)
            return Basket(store, needs, [[Offer(11, "Молоко 500 мл", 4, 20000, 2000, "мл", 5)]])

        with patch("storefront.services.store_offer_choices.search_live_comparison", side_effect=recheck_original):
            undone = self.client.post(self.base + "live/choose/", {
                "store": "vv", "revision": self.purchase.revision, "request_id": ticket.request_id,
                "line_id": self.line.pk, "action": "undo",
            })
        self.assertEqual(undone.status_code, 302)
        ticket = self.snapshot("vv").ticket
        selected_again = self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.purchase.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "offer_key": "42",
        })
        self.assertEqual(selected_again.status_code, 302)

        def recheck_after_reselect(text, store, address, *, needs=None, pinned=None, alternative_needs=None):
            self.assertEqual((alternative_needs[0].amount, alternative_needs[0].unit), (2000, "мл"))
            self.assertEqual((needs[0].amount, needs[0].unit), (2, "уп"))
            self.assertEqual(pinned[0], 42)
            return Basket(store, needs, [[scaled_kefir]])

        self.search.side_effect = recheck_after_reselect
        self.assertEqual(self.refresh("vv").status_code, 302)
        after_reselect = self.snapshot("vv").basket
        self.assertEqual(after_reselect.quantities, {42: 2})
        self.assertFalse(included_basket(after_reselect, check_quantity=True).issue)
        self.assertFalse(self.client.get(self.base + "?live=1").context["rows"][0]["right"]["quantity_issue"])

    def test_undo_same_pack_alternative_keeps_store_package_count(self):
        needs = parse(self.purchase.text)
        original = Offer(11, "Молоко 500 мл", 2, 20000, 1000, "мл", 5)
        alternative = Offer(42, "Молоко другой марки 500 мл", 2, 22000, 1000, "мл", 5)
        self.search.side_effect = lambda text, store, address, **kwargs: Basket(
            store, needs, [[original, alternative]],
        )
        self.refresh("vv")
        ticket = self.snapshot("vv").ticket
        selected = self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.purchase.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "offer_key": "42",
        })
        self.assertEqual(selected.status_code, 302)

        self.single.side_effect = lambda text, store, address, *, needs, pinned, alternative_needs: Basket(
            store, needs, [[Offer(42, "Молоко другой марки 500 мл", 3, 33000, 1500, "мл", 5), original]],
        )
        changed = self.edit("vv", "3", request_id=self.snapshot("vv").ticket.request_id)
        self.assertEqual(changed.status_code, 200)
        self.line.refresh_from_db()
        self.assertEqual(self.line.quantities.get("original:vv"), original.pid)
        self.assertEqual(self.snapshot("vv").basket.at(0).pid, alternative.pid)
        ticket = self.snapshot("vv").ticket

        def restore(text, store, address, *, needs, pinned):
            self.assertEqual((needs[0].amount, needs[0].unit), (1500, "мл"))
            self.assertEqual(pinned[0], original.pid)
            return Basket(store, needs, [[Offer(11, "Молоко 500 мл", 3, 30000, 1500, "мл", 5)]])

        with patch("storefront.services.store_offer_choices.search_live_comparison", side_effect=restore):
            undone = self.client.post(self.base + "live/choose/", {
                "store": "vv", "revision": self.purchase.revision, "request_id": ticket.request_id,
                "line_id": self.line.pk, "action": "undo",
            })
        self.assertEqual(undone.status_code, 302)
        basket = self.snapshot("vv").basket
        self.assertEqual(basket.quantities, {11: 3})
        self.assertEqual(basket.at(0).amount, 1500)
        self.assertFalse(included_basket(basket, check_quantity=True).issue)

        self.search.side_effect = lambda text, store, address, *, needs, pinned: Basket(
            store, needs, [[Offer(11, "Молоко 500 мл", 3, 30000, 1500, "мл", 5)]],
        )
        self.assertEqual(self.refresh("vv").status_code, 302)
        refreshed = self.snapshot("vv").basket
        self.assertEqual(refreshed.quantities, {11: 3})
        self.assertFalse(included_basket(refreshed, check_quantity=True).issue)
        self.assertFalse(self.client.get(self.base + "?live=1").context["rows"][0]["right"]["quantity_issue"])

    def test_undo_after_shared_decrease_reprices_original_to_new_need(self):
        from storefront.services.quantities import COMMON_BASE

        self.purchase.text = self.line.text = "Молоко 2 л"
        self.purchase.save(update_fields=["text"])
        self.line.quantities = {COMMON_BASE: [1000, "мл"]}
        self.line.save(update_fields=["text", "quantities"])
        needs = parse(self.purchase.text)
        milk = Offer(11, "Молоко 500 мл", 4, 20000, 2000, "мл", 5)
        kefir = Offer(42, "Кефир 900 г", 2, 18000, 1800, "г", 40)
        self.search.side_effect = lambda text, store, address, **kwargs: Basket(store, needs, [[milk, kefir]])
        self.refresh("vv")
        ticket = self.snapshot("vv").ticket
        self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.purchase.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "offer_key": "42",
        })

        self.single.side_effect = lambda text, store, address, *, needs, pinned, alternative_needs: Basket(
            store, needs, [[Offer(42, "Кефир 900 г", 1, 9000, 900, "г", 40)]],
        )
        lowered = self.client.post(self.endpoint, {
            "store": "all", "step": "-1", "quantity": "2",
            "revision": self.purchase.revision, "live": "1",
        }, follow=True)
        self.assertEqual(lowered.status_code, 200)
        self.purchase.refresh_from_db()
        self.assertEqual(parse(self.purchase.text)[0].amount, 1000)

        milk_after_decrease = Offer(11, "Молоко 500 мл", 4, 20000, 2000, "мл", 5)
        kefir_after_decrease = Offer(42, "Кефир 900 г", 1, 9000, 900, "г", 40)
        self.search.side_effect = lambda text, store, address, *, needs, pinned, alternative_needs: Basket(
            store, needs, [[kefir_after_decrease, milk_after_decrease]],
        )
        self.refresh("vv")
        ticket = self.snapshot("vv").ticket

        def recheck(text, store, address, *, needs, pinned):
            self.assertEqual((needs[0].amount, needs[0].unit), (1000, "мл"))
            self.assertEqual(pinned[0], 11)
            return Basket(store, needs, [[Offer(11, "Молоко 500 мл", 2, 10000, 1000, "мл", 5)]])

        with patch("storefront.services.store_offer_choices.search_live_comparison", side_effect=recheck):
            undone = self.client.post(self.base + "live/choose/", {
                "store": "vv", "revision": self.purchase.revision, "request_id": ticket.request_id,
                "line_id": self.line.pk, "action": "undo",
            })
        self.assertEqual(undone.status_code, 302)
        self.assertEqual(self.snapshot("vv").basket.quantities, {11: 2})

    def test_multi_line_refresh_uses_each_lines_saved_quantity(self):
        self.purchase.text = "Яйца 10 шт\nМолоко 1 л"
        self.purchase.save(update_fields=["text"])
        self.line.position = 0
        self.line.text = "Яйца 10 шт"
        self.line.save(update_fields=["position", "text"])
        milk_line = self.purchase.lines.create(position=1, text="Молоко 1 л")
        needs = parse(self.purchase.text)

        def result(text, store, address, *, needs=None, pinned=None):
            needs = parse(text) if needs is None else needs
            offers = []
            for index, need in enumerate(needs):
                if need.unit == "шт":
                    offers.append([Offer(21, "Яйца 10 шт", 1, 18000, 10, "шт", 5)])
                else:
                    count = need.amount if need.unit == "уп" else 2 if need.amount == 2000 else 1
                    offers.append([Offer(11, "Молоко 1 л", count, 10000 * count, 1000 * count, "мл", 5)])
            return Basket(store, needs, offers)

        self.search.side_effect = result
        for store in ("lenta", "vv"):
            self.refresh(store)
        ticket = self.snapshot("vv").ticket
        changed = self.client.post(f"/purchases/{self.purchase.pk}/lines/{milk_line.pk}/quantity/", {
            "store": "vv", "quantity": "2", "revision": self.purchase.revision,
            "request_id": ticket.request_id, "expected_product_id": "11", "live": "1",
        }, follow=True)
        self.assertEqual(changed.status_code, 200)
        self.purchase.refresh_from_db()
        refreshed = self.refresh("vv")
        self.assertEqual(refreshed.status_code, 302)
        basket = self.snapshot("vv").basket
        self.assertEqual((basket.needs[0].amount, basket.needs[1].amount), (10, 2))
        self.assertEqual(basket.needs[1].unit, "уп")
        self.assertEqual(basket.at(1).count, 2)

    def test_comparison_heading_shows_product_name_without_requested_quantity(self):
        for suffix in ("", "?live=1"):
            with self.subTest(suffix=suffix):
                page = self.client.get(self.base + suffix)
                self.assertEqual(page.context["rows"][0]["label"], "молоко · 1 л")
                self.assertRegex(page.content.decode(), r'scope="rowgroup">молоко\s*<div class="quantity-editor">')

    def test_add_product_to_position_and_change_remove_without_affecting_other_store(self):
        for store, other in (("lenta", "vv"), ("vv", "lenta")):
            with self.subTest(store=store):
                for key in ("lenta", "vv"):
                    self.refresh(key)
                ticket = self.snapshot(store).ticket
                data = {"store": store, "revision": self.purchase.revision,
                        "request_id": ticket.request_id, "line_id": self.line.pk}
                response = self.client.post(self.base + "live/choose/", {
                    **data, "action": "add", "offer_key": "12",
                }, follow=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.snapshot(store).basket.quantities, {11: 1, 12: 1})
                self.assertEqual(self.snapshot(other).basket.quantities, {11: 1})
                self.assertEqual(self.snapshot(store).basket.subtotal, 23000)
                self.assertContains(response, 'name="product_id" value="12"')
                self.assertEqual(Client().post(self.base + "live/choose/", {
                    **data, "action": "add", "offer_key": "12",
                }).status_code, 404)
                self.refresh(store)
                self.assertEqual(self.snapshot(store).basket.quantities, {11: 1, 12: 1})
                ticket = self.snapshot(store).ticket
                updated = self.client.post(self.endpoint, {
                    **data, "request_id": ticket.request_id, "product_id": "12",
                    "quantity": "1", "step": "1", "live": "1",
                }, follow=True)
                self.assertEqual(updated.status_code, 200)
                self.assertEqual(self.snapshot(store).basket.quantities, {11: 1, 12: 2})
                self.assertEqual(self.snapshot(other).basket.quantities, {11: 1})
                ticket = self.snapshot(store).ticket
                response = self.client.post(self.endpoint, {
                    **data, "request_id": ticket.request_id, "product_id": "12",
                    "step": "remove", "live": "1",
                }, follow=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.snapshot(store).basket.quantities, {11: 1})
                self.refresh(store)
                self.assertEqual(self.snapshot(store).basket.quantities, {11: 1})

    def test_removing_primary_product_promotes_remaining_product_and_preserves_it(self):
        self.refresh("vv")
        ticket = self.snapshot("vv").ticket
        data = {"store": "vv", "revision": self.purchase.revision, "request_id": ticket.request_id,
                "line_id": self.line.pk, "live": "1"}
        self.assertEqual(self.client.post(self.base + "live/choose/", {
            **data, "action": "add", "offer_key": "12",
        }).status_code, 302)
        response = self.client.post(self.endpoint, {**data, "request_id": self.snapshot("vv").ticket.request_id, "step": "remove", "expected_product_id": "11"}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.snapshot("vv").basket.quantities, {12: 1})
        self.assertNotContains(response, "Убрано из этой корзины")
        self.refresh("vv")
        self.assertEqual(self.snapshot("vv").basket.quantities, {12: 1})

    def test_stale_primary_removal_after_replacement_is_rejected(self):
        for store in ("lenta", "vv"):
            with self.subTest(store=store):
                self.refresh(store)
                ticket = self.snapshot(store).ticket
                data = {"store": store, "revision": self.purchase.revision,
                        "request_id": ticket.request_id, "line_id": self.line.pk}
                self.assertEqual(self.client.post(self.base + "live/choose/", {
                    **data, "offer_key": "12",
                }).status_code, 302)
                self.assertNotEqual(self.snapshot(store).ticket.request_id, ticket.request_id)
                stale = self.client.post(self.endpoint, {**data, "live": "1", "step": "remove", "expected_product_id": "11"})
                self.assertEqual(stale.status_code, 409)
                self.assertEqual(self.snapshot(store).basket.quantities, {12: 1})

    def test_restore_reprices_removed_offer_at_new_common_quantity(self):
        for store in ("lenta", "vv"):
            self.refresh(store)
        self.client.post(self.endpoint, {
            "store": "lenta", "request_id": self.snapshot("lenta").ticket.request_id,
            "revision": self.purchase.revision, "step": "remove", "live": "1", "expected_product_id": "11",
        })
        self.assertEqual(self.snapshot("lenta").basket.quantities, {})
        self.assertEqual(self.edit("all", "2").status_code, 200)
        self.purchase.refresh_from_db()
        ticket = self.snapshot("lenta").ticket
        response = self.client.post(self.endpoint, {
            "store": "lenta", "request_id": ticket.request_id,
            "revision": self.purchase.revision, "step": "restore", "live": "1",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.snapshot("lenta").basket.quantities, {11: 2})
        self.assertEqual(self.snapshot("lenta").basket.subtotal, 22000)
        self.assertEqual(self.snapshot("vv").basket.subtotal, 22000)

    def test_restore_failure_leaves_product_removed(self):
        self.refresh("vv")
        data = {"store": "vv", "revision": self.purchase.revision, "live": "1"}
        self.client.post(self.endpoint, {
            **data, "request_id": self.snapshot("vv").ticket.request_id, "step": "remove", "expected_product_id": "11",
        })
        self.single.side_effect = lambda text, store, address, *, needs, pinned: Basket(store, needs, [[]])
        response = self.client.post(self.endpoint, {
            **data, "request_id": self.snapshot("vv").ticket.request_id, "step": "restore",
        }, follow=True)
        self.assertContains(response, "Убрано из этой корзины")
        self.assertContains(response, "Магазин не подтвердил удалённый товар в текущем количестве")
        self.assertEqual(self.snapshot("vv").basket.quantities, {})
        self.line.refresh_from_db()
        self.assertTrue(self.line.quantities["removed:lv-vv"])

    def test_undo_then_common_plus_accepts_empty_picks_and_legacy_payload(self):
        for store in ("lenta", "vv"):
            self.refresh(store)
        def choose(action, **fields):
            return self.client.post(self.base + "live/choose/", {
                "store": "lenta", "revision": self.purchase.revision,
                "request_id": self.snapshot("lenta").ticket.request_id,
                "line_id": self.line.pk, "action": action, **fields,
            })
        self.assertEqual(choose("replace", offer_key="12").status_code, 302)
        self.assertEqual(choose("undo").status_code, 302)
        slot = PurchaseStoreSearch.objects.get(purchase=self.purchase, store="lenta")
        self.assertNotIn("picks", slot.last_success_payload)
        slot.last_success_payload["picks"] = {}
        slot.save(update_fields=["last_success_payload"])
        response = self.client.post(self.endpoint, {
            "store": "all", "step": "1", "quantity": "1", "live": "1", "revision": self.purchase.revision,
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        for store in ("lenta", "vv"):
            self.assertEqual(self.snapshot(store).basket.quantities, {11: 2})

    def test_latest_replacement_overrides_old_quantity_pin_on_refresh(self):
        self.refresh("vv")
        self.edit("vv", "2", request_id=self.snapshot("vv").ticket.request_id)
        response = self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.purchase.revision,
            "request_id": self.snapshot("vv").ticket.request_id,
            "line_id": self.line.pk, "offer_key": "12",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.snapshot("vv").basket.quantities, {12: 2})
        self.assertEqual(self.refresh("vv").status_code, 302)
        self.assertEqual(self.snapshot("vv").basket.quantities, {12: 2})

    def test_stale_product_id_is_rejected_even_with_new_ticket_after_other_row_edit(self):
        self.purchase.text += "\nМолоко 1 л"
        self.purchase.save(update_fields=["text"])
        second = self.purchase.lines.create(position=1, text="Молоко 1 л")
        for store in ("lenta", "vv"):
            self.refresh(store)
        self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.purchase.revision,
            "request_id": self.snapshot("vv").ticket.request_id,
            "line_id": self.line.pk, "offer_key": "12",
        })
        result = self.client.post(f"/purchases/{self.purchase.pk}/lines/{second.pk}/quantity/", {
            "store": "all", "step": "1", "quantity": "1", "live": "1", "revision": self.purchase.revision,
        }, follow=True)
        self.assertEqual(result.status_code, 200)
        self.purchase.refresh_from_db()
        updated_ticket = self.snapshot("vv").ticket.request_id
        response = self.client.post(self.endpoint, {
            "store": "vv", "step": "remove", "live": "1", "revision": self.purchase.revision,
            "request_id": updated_ticket, "expected_product_id": "11",
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.snapshot("vv").basket.at(0).pid, 12)
        self.assertEqual(self.snapshot("vv").basket.at(0).count, 1)
        self.assertEqual(self.snapshot("vv").basket.at(1).count, 2)

    def test_quantity_step_uses_current_article_and_applies_to_one_store(self):
        self.refresh("vv")
        for step, expected in (("1", 2), ("-1", 1)):
            ticket = self.snapshot("vv").ticket
            response = self.client.post(self.endpoint, {
                "store": "vv", "step": step, "quantity": "99", "request_id": ticket.request_id, "expected_product_id": "11",
                "live": "1", "revision": self.purchase.revision,
            })
            self.assertEqual(response.status_code, 302)
            self.assertEqual(self.snapshot("vv").basket.quantities, {11: expected})
        self.assertEqual(Purchase.objects.get().text, self.purchase.text)

    def test_removal_is_local_persistent_and_reversible(self):
        self.refresh("vv")
        self.refresh("lenta")
        def action(step):
            return self.client.post(self.endpoint, {
                "store": "vv", "step": step, "live": "1", "revision": self.purchase.revision,
                "expected_product_id": "11", "request_id": self.snapshot("vv").ticket.request_id,
            }, follow=True)

        self.assertContains(action("remove"), "Убрано из этой корзины")
        self.assertEqual(self.snapshot("vv").basket.quantities, {})
        self.assertEqual(self.snapshot("lenta").basket.quantities, {11: 1})
        self.assertEqual(Purchase.objects.get().text, self.purchase.text)
        self.refresh("vv")
        self.assertEqual(self.snapshot("vv").basket.quantities, {})
        self.assertEqual(action("restore").status_code, 200)
        self.assertEqual(self.snapshot("vv").basket.quantities, {11: 1})

    @patch("storefront.services.handoff.Client")
    def test_handoff_preview_contains_both_selected_articles(self, retailer):
        self.refresh("vv")
        ticket = self.snapshot("vv").ticket
        self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.purchase.revision, "request_id": ticket.request_id,
            "line_id": self.line.pk, "action": "add", "offer_key": "12",
        })
        retailer.return_value.call.side_effect = lambda method, id: {
            "id": id, "name": f"Молоко {id}, 1 л", "unit": "шт",
            "price": {"current": id * 10, "currency": "RUB"},
        }
        preview = self.client.post(self.base + "live/vv/handoff/", {
            "action": "review", "revision": self.purchase.revision,
        }, follow=True)
        self.assertEqual(preview.status_code, 200)
        review = preview.context["review"]
        self.assertEqual(len(review["rows"]), 2)
        self.assertEqual(review["subtotal"], "230 ₽")
        self.assertFalse(review["issue"])
        self.assertEqual({offer["pid"] for offer in review["offers"]}, {11, 12})

    @patch("storefront.services.handoff.Client")
    def test_removed_position_does_not_prevent_preview_for_other_positions(self, retailer):
        self.purchase.text += "\nМолоко 2 л"
        self.purchase.save(update_fields=["text"])
        self.purchase.lines.create(position=1, text="Молоко 2 л")
        self.refresh("vv")
        self.client.post(self.endpoint, {
            "store": "vv", "step": "remove", "live": "1", "revision": self.purchase.revision,
            "expected_product_id": "11", "request_id": self.snapshot("vv").ticket.request_id,
        })
        retailer.return_value.call.return_value = {
            "id": 11, "name": "Молоко 1 л", "unit": "шт", "price": {"current": 110, "currency": "RUB"},
        }
        preview = self.client.post(self.base + "live/vv/handoff/", {
            "action": "review", "revision": self.purchase.revision,
        }, follow=True)
        self.assertEqual(len(preview.context["review"]["rows"]), 1)
        self.assertContains(preview, "Упаковок: 2")
        self.assertContains(preview, "Подтвердить состав")

    @patch("storefront.services.handoff.Market")
    @patch("storefront.services.handoff.Client")
    def test_seller_receives_new_pack_count(self, retailer, market):
        self.refresh("vv")
        self.edit("vv", "3", request_id=self.snapshot("vv").ticket.request_id)
        route = self.base + "live/vv/handoff/"
        retailer.return_value.call.return_value = {
            "id": 11, "name": "Молоко 1 л", "unit": "шт", "price": {"current": 110, "currency": "RUB"},
        }
        data = {"action": "review", "revision": self.purchase.revision}
        preview = self.client.post(route, data, follow=True)
        self.assertContains(preview, "Упаковок: 3")
        market.return_value.share.return_value = "https://vkusvill.ru/preview/"
        self.client.post(route, {**data, "action": "confirm", "review_id": preview.context["review"]["id"]})
        self.assertEqual(market.return_value.share.call_args.args[0].quantities, {11: 3})

    def test_included_basket_checks_extra_in_its_own_unit(self):
        need = parse("Молоко 1 л")[0]
        milk = Offer(11, "Молоко 1 л", 1, 10000, 1000, "мл", 10)
        kefir = Offer(12, "Кефир 900 г", 1, 20000, 900, "г", 10)
        basket = Basket("vv", [need], [[milk]], extras={0: [kefir]})

        included = included_basket(basket, check_quantity=True)

        self.assertEqual([item.unit for item in included.needs], ["мл", "г"])
        self.assertEqual(included.selected, [milk, kefir])
        self.assertFalse(included.issue)

    def test_extra_stock_shortage_is_excluded_from_comparison_summary(self):
        needs = parse("Молоко 1 л\nМолоко 2 л")
        self.purchase.text = "Молоко 1 л\nМолоко 2 л"
        self.purchase.revision += 1
        self.purchase.save(update_fields=["text", "revision"])
        self.purchase.lines.create(position=1, text="Молоко 2 л")
        milk = Offer(11, "Молоко", 2, 20000, 2000, "мл", 10)
        extra = Offer(12, "Кефир 900 г", 1, 20000, 900, "г", 1)
        self.search.side_effect = None
        self.search.return_value = Basket("vv", needs, [[milk], [milk]],
                                          extras={0: [extra], 1: [extra]})

        refreshed = self.refresh("vv")
        self.assertEqual(refreshed.status_code, 302)
        page = self.client.get(self.base + "?live=1")

        self.assertEqual(self.snapshot("vv").basket.quantities, {11: 4, 12: 2})
        self.assertTrue(page.context["rows"][0]["right"].get("quantity_issue"), page.context["rows"][0]["right"])
        self.assertIn("Подобрано 0 из 2", page.context["vv"]["coverage_label"])
        self.assertNotContains(page, "Все позиции списка подобраны")
        self.assertIsNone(page.context["vv"]["sum"])
        review = page.context["basket_reviews"][1]
        self.assertEqual([p["offer_name"] for p in review["products"]], ["Молоко", "Молоко"])
        self.assertEqual([(p["label"], p["reason"]) for p in review["missing"]],
                         [("Кефир 900 г", "Недостаточно товара")] * 2)

    def test_extra_promotion_is_not_a_confirmed_price_after_lookup_failure(self):
        needs = parse(self.purchase.text)
        milk = Offer(11, "Молоко 1 л", 1, 20000, 1000, "мл", None)
        kefir = Offer(12, "Кефир 1 л", 1, 6000, 1000, "мл", None,
                      promotion="При покупке от 1 шт", promo_unit_cost=6000)
        self.search.side_effect = [
            Basket("vv", needs, [[milk, kefir]]),
            Basket("vv", needs, [[milk]]),
            StoreError("нет ответа"),
        ]
        self.refresh("vv")
        page = self.client.post(self.base + "live/choose/", {
            "store": "vv", "revision": self.purchase.revision,
            "request_id": self.snapshot("vv").ticket.request_id,
            "line_id": self.line.pk, "action": "add", "offer_key": kefir.pid,
        }, follow=True)
        self.assertEqual(page.context["vv"]["sum"], "260 ₽")
        self.assertEqual(len(page.context["basket_reviews"][1]["products"]), 2)
        self.refresh("vv")
        page = self.client.get(self.base + "?live=1")
        self.assertEqual(page.context["vv"]["sum"], "200 ₽")
        self.assertEqual(page.context["vv"]["known"], 1)
        self.assertContains(page, "Цена не подтверждена")
