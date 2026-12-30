import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from agregatorik.model import Basket, Offer, parse
from agregatorik.stores import STORES, LIVE_CHOICE_KEYS, StoreError
from storefront.models import AccountOwner, Purchase, PurchaseOfferChoice, PurchaseStoreSearch
from storefront.services.store_searches import (
    begin_store_search,
    finish_store_search,
    read_store_search,
    read_store_search_status,
)


class StoreSearchRequestTests(TestCase):
    def create_purchase(self, *, address='Тверская 13', text='молоко 1 л'):
        client = Client()
        response = client.post('/', {
            'address': address,
            'text': text,
            'intent': 'compare',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        purchase = Purchase.objects.get(owner=client.session['site_owner'])
        return client, purchase

    def ticket(self, client, purchase, store):
        return begin_store_search(
            owner_id=client.session['site_owner'],
            purchase_id=purchase.pk,
            store=store,
        )

    def make_basket(self, ticket):
        purchase = Purchase.objects.get(pk=ticket.purchase_id)
        needs = parse(purchase.text)
        pid = 101 if ticket.store == 'lenta' else 202
        offer = Offer(pid, 'Тестовая позиция из каталога', 1, 12500, 1, 'уп', 5)
        return Basket(ticket.store, needs, [[offer] for _ in needs])

    def finish(self, client, ticket, *, failed=False):
        return finish_store_search(
            owner_id=client.session['site_owner'],
            ticket=ticket,
            basket=None if failed else self.make_basket(ticket),
            failed=failed,
        )

    def read(self, client, purchase, store):
        return read_store_search(
            owner_id=client.session['site_owner'], purchase_id=purchase.pk, store=store
        )

    def test_both_networks_finish_in_either_order_without_changing_purchase_revision(self):
        for completion_order in (('lenta', 'vv'), ('vv', 'lenta')):
            with self.subTest(completion_order=completion_order):
                client, purchase = self.create_purchase()
                original_revision = purchase.revision
                tickets = {
                    store: self.ticket(client, purchase, store)
                    for store in ('lenta', 'vv')
                }
                self.assertNotEqual(tickets['lenta'].request_id, tickets['vv'].request_id)
                purchase.refresh_from_db()
                self.assertEqual(purchase.revision, original_revision)
                for store in completion_order:
                    self.assertTrue(self.finish(client, tickets[store]))
                purchase.refresh_from_db()
                self.assertEqual(purchase.revision, original_revision)
                states = {
                    row.store: row.status
                    for row in PurchaseStoreSearch.objects.filter(purchase=purchase)
                }
                self.assertEqual(states, {'lenta': 'ready', 'vv': 'ready'})
                lenta_result = self.read(client, purchase, 'lenta')
                vv_result = self.read(client, purchase, 'vv')
                self.assertEqual(lenta_result.ticket, tickets['lenta'])
                self.assertEqual(vv_result.ticket, tickets['vv'])
                self.assertFalse(lenta_result.is_stale)
                self.assertFalse(vv_result.is_stale)
                self.assertEqual(lenta_result.basket.at(0).pid, 101)
                self.assertEqual(vv_result.basket.at(0).pid, 202)
                row = PurchaseStoreSearch.objects.get(purchase=purchase, store='lenta')
                payload_text = str(row.last_success_payload)
                self.assertNotIn(purchase.address, payload_text)
                self.assertNotIn(purchase.text, payload_text)
                self.assertEqual(set(row.last_success_payload), {'choices', 'errors'})

    def test_four_store_slots_and_choices_keep_independent_state(self):
        client, purchase = self.create_purchase()
        line = purchase.lines.get()
        self.assertEqual(tuple(STORES), ("lenta", "vv", "5ka", "perek"))
        tickets = {store: self.ticket(client, purchase, store) for store in STORES}
        self.assertEqual(len({ticket.request_id for ticket in tickets.values()}), 4)
        for store in STORES:
            choice = PurchaseOfferChoice(
                line=line, store=LIVE_CHOICE_KEYS[store], offer_key="live-101", revision=purchase.revision,
            )
            choice.full_clean()
            choice.save()
        self.assertEqual(line.offer_choices.count(), 4)

        self.assertTrue(self.finish(client, tickets["perek"]))
        self.assertTrue(self.finish(client, tickets["vv"]))
        self.assertTrue(self.finish(client, tickets["5ka"], failed=True))
        self.assertTrue(self.finish(client, tickets["lenta"]))
        self.assertIsNone(self.read(client, purchase, "5ka"))
        failed = read_store_search_status(owner_id=purchase.owner, purchase_id=purchase.pk, store="5ka")
        self.assertEqual(failed.status, "failed")
        retry = self.ticket(client, purchase, "5ka")
        self.assertFalse(self.finish(client, tickets["5ka"]))
        self.assertTrue(self.finish(client, retry))
        for store in STORES:
            result = self.read(client, purchase, store)
            self.assertEqual(result.basket.store, store)
            self.assertEqual(result.ticket, retry if store == "5ka" else tickets[store])
            self.assertIsNone(read_store_search(owner_id=uuid.uuid4(),
                                                purchase_id=purchase.pk, store=store))
        purchase.refresh_from_db()
        self.assertEqual(purchase.revision, retry.revision)

    def test_pyaterochka_metadata_round_trips_and_legacy_snapshot_still_loads(self):
        client, purchase = self.create_purchase()
        needs = parse(purchase.text)
        ticket = self.ticket(client, purchase, "5ka")
        item = Offer(2111189, "Молоко Красная Цена, 970 мл", 2, 13398, 1940, "мл", None,
                     promotion="От 3 шт.", promo_unit_cost=5999, available=True, stock_limit=51,
                     max_qty_per_order=10, sale_step=1, regular_unit_cost=6699, promo_min_qty=3)
        basket = Basket("5ka", needs, [[item]], extras={0: [item]})
        self.assertTrue(finish_store_search(owner_id=purchase.owner, ticket=ticket, basket=basket))
        restored = self.read(client, purchase, "5ka").basket
        self.assertEqual(restored.choices, [[item]])
        self.assertEqual(restored.extras, {0: [item]})
        self.assertEqual(restored.subtotal, 23996)
        self.assertEqual(restored.at(0).stock_limit, 51)
        self.assertIsNone(restored.at(0).stock)

        legacy_ticket = self.ticket(client, purchase, "lenta")
        self.assertTrue(self.finish(client, legacy_ticket))
        row = PurchaseStoreSearch.objects.get(purchase=purchase, store="lenta")
        payload = row.last_success_payload
        for field in ("available", "stock_limit", "max_qty_per_order", "sale_step", "min_sale_qty",
                      "initial_sale_qty", "regular_unit_cost", "promo_min_qty"):
            payload["choices"][0][0].pop(field, None)
        row.last_success_payload = payload
        row.save(update_fields=["last_success_payload"])
        self.assertEqual(self.read(client, purchase, "lenta").basket.at(0).pid, 101)

    def test_disabled_x5_search_routes_do_not_create_live_requests(self):
        client, purchase = self.create_purchase()
        for store in ("5ka", "perek"):
            response = client.post(f"/purchases/{purchase.pk}/comparison/live/refresh/", {
                "store": store, "revision": purchase.revision,
            })
            self.assertEqual(response.status_code, 409)
        self.assertFalse(PurchaseStoreSearch.objects.filter(purchase=purchase).exists())

    def test_guest_x5_pilot_requires_allowlisted_account_and_current_purchase(self):
        client = Client()
        user = get_user_model().objects.create_user(username="closed-x5-pilot")
        current_owner = AccountOwner.objects.create(user=user).owner_id
        client.force_login(user)
        purchase = Purchase.objects.create(owner=current_owner, address="Тверская 13", text="молоко 1 л")
        url = f"/purchases/{purchase.pk}/comparison/live/refresh/"
        form = {"store": "5ka", "revision": purchase.revision}
        needs = parse(purchase.text)
        offers = [[Offer(70709, "Молоко 1 л", 1, 12999, 1000, "мл", None)]]
        with patch("storefront.services.live_purchase_search.search_guest_pyaterochka",
                   return_value=(Basket("5ka", needs, offers), "34JW")) as search:
            with override_settings(X5_GUEST_PILOT_OWNER_IDS=frozenset()):
                self.assertEqual(client.post(url, form).status_code, 409)
            with override_settings(X5_GUEST_PILOT_OWNER_IDS={str(current_owner)}):
                guest, other_purchase = self.create_purchase()
                guest_url = f"/purchases/{other_purchase.pk}/comparison/live/refresh/"
                self.assertEqual(guest.post(guest_url, form).status_code, 409)
                self.assertEqual(client.post(guest_url, form).status_code, 404)
                self.assertEqual(client.post(url, {**form, "revision": -1}).status_code, 409)
                search.assert_not_called()
                response = client.post(url, form)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["sap"], "34JW")
                self.assertEqual(response.json()["choices"][0][0]["pid"], 70709)
                search.assert_called_once_with(needs, "Тверская 13")
                self.assertEqual(read_store_search(
                    owner_id=current_owner, purchase_id=purchase.pk, store="5ka"
                ).basket.at(0).pid, 70709)
                search.side_effect = StoreError("Сбой соединения с гостевым транспортом")
                response = client.post(url, form)
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json(), {"store": "5ka", "status": "failed", "error": "unavailable"})
        self.assertFalse(STORES["5ka"].live_search)

    def test_new_request_for_same_store_supersedes_old_request_and_duplicate_finish_is_noop(self):
        client, purchase = self.create_purchase()
        original_revision = purchase.revision
        old = self.ticket(client, purchase, 'lenta')
        new = self.ticket(client, purchase, 'lenta')
        self.assertNotEqual(old.request_id, new.request_id)
        self.assertEqual(PurchaseStoreSearch.objects.filter(purchase=purchase).count(), 1)
        self.assertFalse(self.finish(client, old))
        self.assertTrue(self.finish(client, new))
        row = PurchaseStoreSearch.objects.get(purchase=purchase, store='lenta')
        finished_at = row.finished_at
        self.assertFalse(self.finish(client, new))
        row.refresh_from_db()
        purchase.refresh_from_db()
        self.assertEqual(row.status, 'ready')
        self.assertEqual(row.finished_at, finished_at)
        snapshot = self.read(client, purchase, 'lenta')
        self.assertEqual(snapshot.ticket.request_id, new.request_id)
        self.assertEqual(purchase.revision, original_revision)

    def test_failed_network_is_recorded_independently_of_other_network(self):
        client, purchase = self.create_purchase()
        lenta = self.ticket(client, purchase, 'lenta')
        vv = self.ticket(client, purchase, 'vv')
        self.assertTrue(self.finish(client, lenta, failed=True))
        vv_row = PurchaseStoreSearch.objects.get(purchase=purchase, store='vv')
        self.assertEqual(vv_row.status, 'pending')
        self.assertTrue(self.finish(client, vv))
        states = {
            row.store: row.status
            for row in PurchaseStoreSearch.objects.filter(purchase=purchase)
        }
        self.assertEqual(states, {'lenta': 'failed', 'vv': 'ready'})
        self.assertIsNone(self.read(client, purchase, 'lenta'))
        self.assertEqual(self.read(client, purchase, 'vv').ticket, vv)

    def test_finish_then_list_or_address_change_prevents_reading_stored_result(self):
        for change in ('list', 'address'):
            with self.subTest(change=change):
                client, purchase = self.create_purchase()
                ticket = self.ticket(client, purchase, 'lenta')
                self.assertTrue(self.finish(client, ticket))
                if change == 'list':
                    address, text = purchase.address, 'яйца 10 шт'
                else:
                    address, text = 'Арбат 1', purchase.text
                client.post('/', {
                    'purchase_id': str(purchase.pk),
                    'revision': str(purchase.revision),
                    'address': address,
                    'text': text,
                    'intent': 'compare',
                })
                purchase.refresh_from_db()
                self.assertIsNone(self.read(client, purchase, 'lenta'))
                self.assertEqual(purchase.revision, ticket.revision + 1)

    def test_success_then_begin_retains_last_result_marked_pending(self):
        client, purchase = self.create_purchase()
        old = self.ticket(client, purchase, 'vv')
        self.assertTrue(self.finish(client, old))
        old_snapshot = self.read(client, purchase, 'vv')
        self.assertEqual(old_snapshot.ticket, old)
        self.assertFalse(old_snapshot.is_stale)

        new = self.ticket(client, purchase, 'vv')
        pending_snapshot = self.read(client, purchase, 'vv')
        self.assertEqual(pending_snapshot.ticket, old)
        self.assertEqual(pending_snapshot.refresh_status, 'pending')
        self.assertTrue(pending_snapshot.is_stale)
        self.assertFalse(self.finish(client, old))
        self.assertTrue(self.finish(client, new))
        result = self.read(client, purchase, 'vv')
        self.assertEqual(result.ticket, new)
        self.assertEqual(result.basket.at(0).pid, 202)
        self.assertFalse(result.is_stale)

    def test_success_then_failed_refresh_retains_previous_basket_and_marks_failed(self):
        client, purchase = self.create_purchase()
        initial = self.ticket(client, purchase, 'lenta')
        self.assertTrue(self.finish(client, initial))
        refresh = self.ticket(client, purchase, 'lenta')
        self.assertTrue(self.finish(client, refresh, failed=True))
        snapshot = self.read(client, purchase, 'lenta')
        self.assertEqual(snapshot.ticket, initial)
        self.assertEqual(snapshot.request_id, refresh.request_id)
        self.assertEqual(snapshot.refresh_status, 'failed')
        self.assertEqual(snapshot.failure_code, 'unavailable')
        self.assertTrue(snapshot.is_stale)
        self.assertEqual(snapshot.basket.at(0).pid, 101)
        self.assertIsNotNone(snapshot.last_success_at)

    def test_market_full_error_basket_is_failure_and_preserves_previous_success(self):
        client, purchase = self.create_purchase(text='молоко 1 л\nяйца 10 шт')
        initial = self.ticket(client, purchase, 'lenta')
        self.assertTrue(self.finish(client, initial))
        started = self.ticket(client, purchase, 'lenta')
        needs = parse(purchase.text)
        full_error = Basket(
            'lenta', needs, [[] for _ in needs],
            errors={0: 'timeout', 1: 'HTTP 429'},
        )
        self.assertTrue(finish_store_search(
            owner_id=client.session['site_owner'], ticket=started, basket=full_error
        ))
        snapshot = self.read(client, purchase, 'lenta')
        self.assertEqual(snapshot.ticket, initial)
        self.assertEqual(snapshot.refresh_status, 'failed')
        self.assertEqual(snapshot.failure_code, 'network_error')
        self.assertTrue(snapshot.is_stale)
        self.assertEqual(snapshot.basket.at(0).pid, 101)

    def test_rate_limit_has_safe_code_and_new_request_clears_previous_failure_code(self):
        client, purchase = self.create_purchase(text='молоко 1 л\nяйца 10 шт')
        ticket = self.ticket(client, purchase, 'lenta')
        needs = parse(purchase.text)
        blocked = Basket('lenta', needs, [[], []], errors={0: 'HTTP 429', 1: 'HTTP 429'})
        self.assertTrue(finish_store_search(
            owner_id=client.session['site_owner'], ticket=ticket, basket=blocked
        ))
        failed_status = read_store_search_status(
            owner_id=client.session['site_owner'], purchase_id=purchase.pk, store='lenta'
        )
        self.assertEqual(failed_status.status, 'failed')
        self.assertEqual(failed_status.failure_code, 'rate_limited')
        refreshed = self.ticket(client, purchase, 'lenta')
        pending_status = read_store_search_status(
            owner_id=client.session['site_owner'], purchase_id=purchase.pk, store='lenta'
        )
        self.assertEqual(pending_status.ticket, refreshed)
        self.assertEqual(pending_status.failure_code, '')

    def test_partial_market_basket_is_stored_as_partial_success(self):
        client, purchase = self.create_purchase(text='молоко 1 л\nяйца 10 шт')
        ticket = self.ticket(client, purchase, 'vv')
        needs = parse(purchase.text)
        offer = Offer(202, 'Яйца тестовые', 1, 12500, 10, 'шт', 5)
        partial = Basket('vv', needs, [[offer], []], errors={1: 'HTTP 503'})
        self.assertTrue(finish_store_search(
            owner_id=client.session['site_owner'], ticket=ticket, basket=partial
        ))
        snapshot = self.read(client, purchase, 'vv')
        self.assertEqual(snapshot.refresh_status, 'ready')
        self.assertFalse(snapshot.is_stale)
        self.assertEqual(snapshot.basket.at(0).pid, 202)
        self.assertIsNone(snapshot.basket.at(1))

    def test_status_is_readable_before_first_success_and_owner_revision_scoped(self):
        client, purchase = self.create_purchase()
        self.assertIsNone(read_store_search_status(
            owner_id=client.session['site_owner'], purchase_id=purchase.pk, store='vv'
        ))
        ticket = self.ticket(client, purchase, 'vv')
        status = read_store_search_status(
            owner_id=client.session['site_owner'], purchase_id=purchase.pk, store='vv'
        )
        self.assertEqual(status.ticket, ticket)
        self.assertEqual(status.status, 'pending')
        self.assertIsNone(status.last_success_at)
        self.assertEqual(status.failure_code, '')
        self.assertIsNone(read_store_search_status(
            owner_id='00000000-0000-0000-0000-000000000001',
            purchase_id=purchase.pk, store='vv'
        ))
        client.post('/', {
            'purchase_id': str(purchase.pk), 'revision': str(purchase.revision),
            'address': 'Арбат 2', 'text': purchase.text, 'intent': 'compare',
        })
        purchase.refresh_from_db()
        self.assertIsNone(read_store_search_status(
            owner_id=client.session['site_owner'], purchase_id=purchase.pk, store='vv'
        ))

    def test_status_omits_last_success_time_after_purchase_revision_changes(self):
        client, purchase = self.create_purchase()
        first = self.ticket(client, purchase, 'lenta')
        self.assertTrue(self.finish(client, first))
        initial_status = read_store_search_status(
            owner_id=client.session['site_owner'], purchase_id=purchase.pk, store='lenta'
        )
        self.assertIsNotNone(initial_status.last_success_at)
        client.post('/', {
            'purchase_id': str(purchase.pk), 'revision': str(purchase.revision),
            'address': 'Арбат 2', 'text': purchase.text, 'intent': 'compare',
        })
        purchase.refresh_from_db()
        second = self.ticket(client, purchase, 'lenta')
        self.assertEqual(second.revision, first.revision + 1)
        changed_status = read_store_search_status(
            owner_id=client.session['site_owner'], purchase_id=purchase.pk, store='lenta'
        )
        self.assertEqual(changed_status.status, 'pending')
        self.assertIsNone(changed_status.last_success_at)
        self.assertEqual(changed_status.failure_code, '')

    def test_successful_refresh_replaces_only_its_network_result(self):
        client, purchase = self.create_purchase()
        lenta_old = self.ticket(client, purchase, 'lenta')
        vv_old = self.ticket(client, purchase, 'vv')
        self.assertTrue(self.finish(client, lenta_old))
        self.assertTrue(self.finish(client, vv_old))
        lenta_new = self.ticket(client, purchase, 'lenta')
        self.assertEqual(self.read(client, purchase, 'vv').ticket, vv_old)
        self.assertTrue(self.finish(client, lenta_new))
        self.assertEqual(self.read(client, purchase, 'lenta').ticket, lenta_new)
        self.assertEqual(self.read(client, purchase, 'vv').ticket, vv_old)

    def test_list_change_invalidates_pending_response(self):
        client, purchase = self.create_purchase()
        ticket = self.ticket(client, purchase, 'vv')
        client.post('/', {
            'purchase_id': str(purchase.pk),
            'revision': str(purchase.revision),
            'address': purchase.address,
            'text': 'яйца 10 шт',
            'intent': 'compare',
        })
        purchase.refresh_from_db()
        self.assertFalse(self.finish(client, ticket))
        self.assertEqual(purchase.revision, ticket.revision + 1)
        self.assertEqual(PurchaseStoreSearch.objects.get(purchase=purchase, store='vv').status, 'pending')

    def test_address_change_invalidates_pending_response(self):
        client, purchase = self.create_purchase()
        ticket = self.ticket(client, purchase, 'lenta')
        client.post('/', {
            'purchase_id': str(purchase.pk),
            'revision': str(purchase.revision),
            'address': 'Арбат 1',
            'text': purchase.text,
            'intent': 'compare',
        })
        purchase.refresh_from_db()
        self.assertFalse(self.finish(client, ticket))
        self.assertEqual(purchase.revision, ticket.revision + 1)
        self.assertEqual(PurchaseStoreSearch.objects.get(purchase=purchase, store='lenta').status, 'pending')

    def test_owner_is_required_to_start_and_finish_search(self):
        client, purchase = self.create_purchase()
        ticket = self.ticket(client, purchase, 'vv')
        with self.assertRaises(Purchase.DoesNotExist):
            begin_store_search(owner_id='00000000-0000-0000-0000-000000000001',
                               purchase_id=purchase.pk, store='vv')
        self.assertFalse(finish_store_search(
            owner_id='00000000-0000-0000-0000-000000000001', ticket=ticket,
            basket=self.make_basket(ticket),
        ))
        self.assertEqual(PurchaseStoreSearch.objects.get(purchase=purchase, store='vv').status, 'pending')
        self.assertIsNone(read_store_search(
            owner_id='00000000-0000-0000-0000-000000000001',
            purchase_id=purchase.pk,
            store='vv',
        ))
        self.assertTrue(self.finish(client, ticket))

    def test_invalid_store_is_rejected_without_creating_a_request(self):
        client, purchase = self.create_purchase()
        with self.assertRaisesRegex(ValueError, 'неизвестная сеть'):
            self.ticket(client, purchase, 'other')
        self.assertFalse(PurchaseStoreSearch.objects.filter(purchase=purchase).exists())

    def test_purchase_owner_and_revision_are_bound_in_the_request_slot(self):
        client, purchase = self.create_purchase()
        ticket = self.ticket(client, purchase, 'lenta')
        row = PurchaseStoreSearch.objects.get(purchase=purchase, store='lenta')
        self.assertEqual(row.revision, purchase.revision)
        self.assertEqual(row.request_id, ticket.request_id)
        self.assertEqual(row.purchase.owner, purchase.owner)
        self.assertEqual(row.status, 'pending')
        self.assertEqual(
            {field.name for field in PurchaseStoreSearch._meta.fields}
            & {'address', 'text', 'url', 'token'},
            set(),
        )
