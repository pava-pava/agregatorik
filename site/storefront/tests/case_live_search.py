from urllib.error import HTTPError
from unittest import TestCase
from unittest.mock import patch

from agregatorik.stores import Client, LENTA, VV, StoreError
from storefront.services.live_search import compare_list


LIST = 'молоко 1 л\nхлеб 1 уп'


class FakeClient:
    made = []
    failures = {}

    def __init__(self, store):
        self.store = store
        self.resolved = []
        self.searches = []
        type(self).made.append(self)

    def resolve(self, address):
        self.resolved.append(address)
        if failure := type(self).failures.get((self.store, 'resolve')):
            raise StoreError(failure)
        return f'sid:{address}', f'Москва, {address}'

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
        self.assertEqual([store_id for _, store_id in first_lenta.searches], ['sid:Тверская 13'] * 2)
        self.assertEqual([store_id for _, store_id in first_vv.searches], [None, None])
        self.assertEqual([store_id for _, store_id in second_lenta.searches], ['sid:Арбат 1'] * 2)
        self.assertEqual([store_id for _, store_id in second_vv.searches], [None, None])
        self.assertEqual(first.needs, second.needs)
        self.assertEqual([need.label() for need in first.needs], ['молоко · 1 л', 'хлеб · 1 уп'])
        self.assertIsNot(first.baskets[LENTA], second.baskets[LENTA])
        self.assertEqual(first.baskets[LENTA].at(0).pid, 101)
        self.assertEqual(first.baskets[VV].at(0).pid, 1101)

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
        FakeClient.failures[(LENTA, 'resolve')] = 'адрес не разрешён'
        result = self.compare_with_fakes()

        self.assertEqual(result.baskets[LENTA].errors, {
            0: 'адрес не разрешён',
            1: 'адрес не разрешён',
        })
        self.assertEqual(result.baskets[VV].errors, {})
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
