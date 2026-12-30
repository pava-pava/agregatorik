from urllib.error import HTTPError
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from agregatorik.model import parse
from agregatorik.service import Market
from agregatorik.stores import Client, LENTA, VV, StoreError
from storefront.services.live_search import compare_list, search_live_comparison, search_store


LIST = 'молоко 1 л\nхлеб 1 уп'


class FakeClient:
    made = []
    failures = {}
    resolve_barrier = None

    def __init__(self, store):
        self.store = store
        self.resolved = []
        self.searches = []
        type(self).made.append(self)

    def resolve(self, address):
        self.resolved.append(address)
        if type(self).resolve_barrier:
            type(self).resolve_barrier.wait(timeout=3)
        if failure := type(self).failures.get((self.store, 'resolve')):
            raise StoreError(failure)
        return (1453 if address == 'Тверская 13' else 1454), f'Москва, {address}'

    def search(self, query, store_id=None):
        self.searches.append((query, store_id))
        failure = type(self).failures.get((self.store, query)) or type(self).failures.get((self.store, '*'))
        if failure:
            raise StoreError(failure)
        if query == 'молоко':
            name, package, product_id = 'Молоко 3,2% 1 л', '1 л', 101
        else:
            name, package, product_id = 'Хлеб ржаной 400 г', '400 г', 202
        if self.store == LENTA:
            return [{'id': product_id, 'name': name, 'package': package, 'price': 159.0, 'stock': 9}]
        return [{'id': product_id + 1000, 'name': name, 'package': package,
                 'price': {'current': 149.0, 'old': None, 'discount_info': ''},
                 'available_quantity': 9}]

    def details(self, *_args):
        raise AssertionError('the fake rows already include package details')


class LiveSearchAdapterTests(TestCase):
    def setUp(self):
        FakeClient.made = []
        FakeClient.failures = {}
        FakeClient.resolve_barrier = None

    def compare_with_fakes(self, address='Тверская 13'):
        with patch('agregatorik.service.Client', FakeClient), \
             patch('agregatorik.stores.request.urlopen', side_effect=AssertionError('network must be disabled')) as urlopen:
            result = compare_list(LIST, address)
        urlopen.assert_not_called()
        return result

    def test_each_call_owns_fresh_clients_and_only_lenta_receives_address(self):
        with patch('agregatorik.service.Client', FakeClient), \
             patch('agregatorik.stores.request.urlopen', side_effect=AssertionError('network must be disabled')) as urlopen:
            first = compare_list(LIST, ' Тверская 13 ')
            second = compare_list(LIST, 'Арбат 1')
        urlopen.assert_not_called()

        self.assertEqual(len(FakeClient.made), 4)
        self.assertEqual(len({id(client) for client in FakeClient.made}), 4)
        first_lenta, first_vv, second_lenta, second_vv = FakeClient.made
        self.assertEqual(first_lenta.resolved, ['Тверская 13'])
        self.assertEqual(second_lenta.resolved, ['Арбат 1'])
        self.assertEqual(first_vv.resolved, [])
        self.assertEqual(second_vv.resolved, [])
        self.assertEqual([query for query, _ in first_lenta.searches], ['молоко', 'хлеб'])
        self.assertEqual([query for query, _ in first_vv.searches], ['молоко', 'хлеб'])
        self.assertEqual([store_id for _, store_id in first_lenta.searches], [1453] * 2)
        self.assertEqual([store_id for _, store_id in first_vv.searches], [None, None])
        self.assertEqual([store_id for _, store_id in second_lenta.searches], [1454] * 2)
        self.assertEqual([store_id for _, store_id in second_vv.searches], [None, None])
        self.assertEqual(first.needs, second.needs)
        self.assertEqual([need.label() for need in first.needs], ['молоко · 1 л', 'хлеб · 1 уп'])
        self.assertIsNot(first.baskets[LENTA], second.baskets[LENTA])
        self.assertEqual(first.baskets[LENTA].at(0).pid, 101)
        self.assertEqual(first.baskets[VV].at(0).pid, 1101)

    def test_single_store_search_never_calls_the_other_network(self):
        with patch('agregatorik.service.Client', FakeClient), \
             patch('agregatorik.stores.request.urlopen', side_effect=AssertionError('network must be disabled')) as urlopen:
            vv_result = search_store(LIST, VV, address='Тверская 13')
        urlopen.assert_not_called()
        lenta_client, vv_client = FakeClient.made
        self.assertEqual(vv_result.basket.store, VV)
        self.assertEqual(vv_result.basket.at(0).pid, 1101)
        self.assertIsNone(vv_result.resolved_address)
        self.assertIsNone(vv_result.store_id)
        self.assertEqual(lenta_client.resolved, [])
        self.assertEqual(lenta_client.searches, [])
        self.assertEqual(vv_client.resolved, [])
        self.assertEqual([store_id for _, store_id in vv_client.searches], [None, None])

        FakeClient.made = []
        with patch('agregatorik.service.Client', FakeClient), \
             patch('agregatorik.stores.request.urlopen', side_effect=AssertionError('network must be disabled')) as urlopen:
            lenta_result = search_store(LIST, LENTA, address='Тверская 13')
        urlopen.assert_not_called()
        lenta_client, vv_client = FakeClient.made
        self.assertEqual(lenta_result.basket.store, LENTA)
        self.assertEqual(lenta_result.basket.at(0).pid, 101)
        self.assertEqual(lenta_result.resolved_address, 'Москва, Тверская 13')
        self.assertEqual(lenta_result.store_id, 1453)
        self.assertEqual(lenta_client.resolved, ['Тверская 13'])
        self.assertEqual(vv_client.resolved, [])
        self.assertEqual(vv_client.searches, [])

    def test_single_store_rate_limit_stays_on_requested_basket(self):
        FakeClient.failures[(VV, '*')] = 'HTTP 429'
        with patch('agregatorik.service.Client', FakeClient), \
             patch('agregatorik.stores.request.urlopen', side_effect=AssertionError('network must be disabled')) as urlopen:
            result = search_store(LIST, VV)
        urlopen.assert_not_called()
        self.assertEqual(result.basket.errors, {0: 'HTTP 429', 1: 'HTTP 429'})
        self.assertEqual(FakeClient.made[0].searches, [])

    def test_public_market_single_store_validation_and_two_store_compatibility(self):
        with patch('agregatorik.service.Client', FakeClient):
            market = Market()
            with self.assertRaisesRegex(ValueError, 'неизвестная сеть'):
                market.search_store('other', parse('молоко 1 л'))
            with self.assertRaisesRegex(ValueError, 'укажите адрес'):
                market.search_store(LENTA, parse('молоко 1 л'))
            with self.assertRaisesRegex(ValueError, 'адрес не передаётся'):
                market.search_store(VV, parse('молоко 1 л'), address='Тверская 13')
            self.assertEqual(sum(bool(c.searches or c.resolved) for c in FakeClient.made), 0)

            baskets = market.compare(parse(LIST), 'Тверская 13')
        self.assertEqual([basket.store for basket in baskets], [LENTA, VV])
        self.assertEqual([basket.at(0).pid for basket in baskets], [101, 1101])

    def test_registered_ids_route_to_correct_adapter_and_disabled_x5_never_calls_mcp(self):
        with (patch('agregatorik.service.Client', FakeClient),
              patch('agregatorik.stores.request.urlopen', side_effect=AssertionError('network must be disabled'))):
            market = Market()
            for store in ("5ka", "perek"):
                with self.assertRaisesRegex(StoreError, 'недоступен'):
                    market.search_store(store, parse(LIST), address='Тверская 13')
                with self.assertRaisesRegex(StoreError, 'недоступен'):
                    search_live_comparison(LIST, store, 'Тверская 13')
            self.assertFalse(any(c.searches or c.resolved for c in FakeClient.made))
            self.assertEqual(market.search_store('lenta', parse(LIST), address='Тверская 13').store, 'lenta')
            self.assertEqual(market.search_store('vv', parse(LIST)).at(0).pid, 1101)
            self.assertEqual(market.resolved_stores['lenta'][0], 1453)
            self.assertEqual(search_store(LIST, 'vv').basket.store, 'vv')

    def test_parallel_lenta_searches_keep_addresses_and_resolved_stores_isolated(self):
        FakeClient.resolve_barrier = Barrier(2)
        with patch('agregatorik.service.Client', FakeClient), \
             patch('agregatorik.stores.request.urlopen', side_effect=AssertionError('network must be disabled')) as urlopen:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(search_store, LIST, LENTA, address='Тверская 13')
                second = pool.submit(search_store, LIST, LENTA, address='Арбат 1')
                first_result, second_result = first.result(timeout=5), second.result(timeout=5)
        urlopen.assert_not_called()
        lenta_clients = [client for client in FakeClient.made if client.store == LENTA]
        self.assertEqual(len(lenta_clients), 2)
        by_address = {client.resolved[0]: [sid for _, sid in client.searches] for client in lenta_clients}
        self.assertEqual(by_address, {
            'Тверская 13': [1453] * 2,
            'Арбат 1': [1454] * 2,
        })
        self.assertEqual(first_result.basket.at(0).pid, 101)
        self.assertEqual(second_result.basket.at(0).pid, 101)
        self.assertEqual(first_result.resolved_address, 'Москва, Тверская 13')
        self.assertEqual(first_result.store_id, 1453)
        self.assertEqual(second_result.resolved_address, 'Москва, Арбат 1')
        self.assertEqual(second_result.store_id, 1454)
        self.assertTrue(all(not client.searches and not client.resolved for client in FakeClient.made
                            if client.store == VV))

    def test_rate_limit_marks_only_failing_store_and_keeps_other_basket(self):
        FakeClient.failures[(VV, '*')] = 'HTTP 429'
        result = self.compare_with_fakes()

        self.assertEqual(result.baskets[LENTA].errors, {})
        self.assertEqual(result.baskets[LENTA].at(0).pid, 101)
        self.assertEqual(result.baskets[VV].errors, {0: 'HTTP 429', 1: 'HTTP 429'})
        self.assertEqual(len(result.baskets[VV].choices), 2)

    def test_item_level_failure_is_partial_and_does_not_replace_successful_items(self):
        FakeClient.failures[(LENTA, 'хлеб')] = 'сбой поиска этой позиции'
        result = self.compare_with_fakes()

        self.assertEqual(result.baskets[LENTA].at(0).pid, 101)
        self.assertIsNone(result.baskets[LENTA].at(1))
        self.assertEqual(result.baskets[LENTA].errors, {1: 'сбой поиска этой позиции'})
        self.assertEqual(result.baskets[VV].errors, {})
        self.assertEqual(result.baskets[VV].at(0).pid, 1101)
        self.assertEqual(result.baskets[VV].at(1).pid, 1202)

    def test_timeout_marks_entire_failing_store_without_blocking_the_other(self):
        FakeClient.failures[(VV, '*')] = 'сбой соединения или формата данных'
        result = self.compare_with_fakes()

        self.assertEqual(result.baskets[VV].errors, {
            0: 'сбой соединения или формата данных',
            1: 'сбой соединения или формата данных',
        })
        self.assertEqual(result.baskets[LENTA].errors, {})
        self.assertEqual(result.baskets[LENTA].at(1).pid, 202)

    def test_lenta_address_resolution_failure_leaves_public_catalog_available(self):
        with patch('agregatorik.service.Client', FakeClient), \
             patch('agregatorik.stores.request.urlopen', side_effect=AssertionError('network must be disabled')) as urlopen:
            successful = search_store(LIST, LENTA, address='Тверская 13')
        urlopen.assert_not_called()
        self.assertEqual(successful.resolved_address, 'Москва, Тверская 13')
        self.assertEqual(successful.store_id, 1453)

        FakeClient.made = []
        FakeClient.failures[(LENTA, 'resolve')] = 'адрес не разрешён'
        with patch('agregatorik.service.Client', FakeClient), \
             patch('agregatorik.stores.request.urlopen', side_effect=AssertionError('network must be disabled')) as urlopen:
            result = search_store(LIST, LENTA, address='Тверская 13')
        urlopen.assert_not_called()

        self.assertEqual(result.basket.errors, {
            0: 'адрес не разрешён',
            1: 'адрес не разрешён',
        })
        self.assertIsNone(result.resolved_address)
        self.assertIsNone(result.store_id)
        with patch('agregatorik.service.Client', FakeClient), \
             patch('agregatorik.stores.request.urlopen', side_effect=AssertionError('network must be disabled')) as urlopen:
            both = compare_list(LIST, 'Тверская 13')
        urlopen.assert_not_called()
        self.assertEqual(both.baskets[LENTA].errors[0], 'адрес не разрешён')
        self.assertEqual(both.baskets[VV].at(0).pid, 1101)

    def test_invalid_alias_id_becomes_lenta_error_without_blocking_vv(self):
        calls = []

        def fake_client(store):
            if store == LENTA:
                client = Client(LENTA)

                def response(name, **_kwargs):
                    calls.append(name)
                    return {"hubs": [{"format": "super", "aliasId": None}],
                            "addressUsed": "Москва, Тверская 13"}

                client.call = response
                return client
            return FakeClient(store)

        with patch('agregatorik.service.Client', side_effect=fake_client), \
             patch('agregatorik.stores.geocode_moscow', return_value=(55.76, 37.61, 'Москва, Тверская 13')), \
             patch('agregatorik.stores.request.urlopen', side_effect=AssertionError('network must be disabled')) as urlopen:
            result = compare_list(LIST, 'Тверская 13')
        urlopen.assert_not_called()
        self.assertEqual(calls, ['storefront_resolve_store'])
        self.assertEqual(result.baskets[LENTA].errors, {
            0: 'не удалось подтвердить точку магазина',
            1: 'не удалось подтвердить точку магазина',
        })
        self.assertNotIn('Тверская 13', repr(result.baskets[LENTA].errors))
        self.assertEqual(result.baskets[VV].at(0).pid, 1101)

    def test_empty_address_is_rejected_before_any_market_or_client_is_created(self):
        with patch('storefront.services.live_search.Market') as market_factory:
            with self.assertRaisesRegex(ValueError, 'укажите адрес'):
                compare_list(LIST, '  ')
        market_factory.assert_not_called()
        self.assertEqual(FakeClient.made, [])

    def test_market_client_translates_timeout_and_429_without_external_traffic(self):
        from agregatorik import stores

        with patch('agregatorik.stores.request.urlopen', side_effect=TimeoutError('offline')) as urlopen, \
             patch('agregatorik.stores.time.sleep') as sleep:
            with self.assertRaisesRegex(StoreError, 'сбой соединения'):
                Client(LENTA).call('storefront_products_search', query='молоко')
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once()

        too_many = HTTPError(stores.ENDPOINTS[VV], 429, 'rate limited', {}, None)
        with patch('agregatorik.stores.request.urlopen', side_effect=too_many) as urlopen, \
             patch('agregatorik.stores.time.sleep') as sleep:
            with self.assertRaisesRegex(StoreError, 'HTTP 429'):
                Client(VV).call('vkusvill_products_search', q='молоко')
        urlopen.assert_called_once()
        sleep.assert_not_called()
