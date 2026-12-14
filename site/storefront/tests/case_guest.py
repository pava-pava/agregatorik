from django.test import TestCase, Client
from storefront.models import Purchase

class GuestPurchaseTests(TestCase):
    def test_saves_and_restores_guest_purchase(self):
        c = Client()
        result = c.post("/", {"address": "Тверская 13", "text": "молоко 2 л\nяйца 10 шт"})
        self.assertContains(result, "Распознали продукты")
        page = c.get("/")
        self.assertContains(page, "Тверская 13")
        self.assertContains(page, "молоко 2 л")
        self.assertNotContains(Client().get("/"), "Тверская 13")

    def test_invalid_input_is_preserved(self):
        c = Client()
        result = c.post("/", {"address": "Тверская 13", "text": "123"})
        self.assertContains(result, "Проверьте название")
        self.assertContains(c.get("/"), "123")

    def test_new_purchase_keeps_previous(self):
        c = Client()
        c.post("/", {"address": "Тверская 13", "text": "молоко"})
        c.post("/purchases/new/")
        self.assertEqual(Purchase.objects.count(), 2)
        self.assertEqual(c.get("/").context["purchase"].address, "")

    def test_health(self):
        self.assertEqual(Client().get("/healthz").content, b"ok")

    def test_resume_isolated_and_stays_selected_when_edited(self):
        c = Client()
        c.post("/", {"address": "Тверская 13", "text": "молоко 2 л\nяйца"})
        first = Purchase.objects.get()
        c.post("/purchases/new/")
        c.post("/", {"address": "Мира 1", "text": "хлеб"})
        page = c.get("/")
        self.assertContains(page, "Недавние списки")
        self.assertContains(page, "Тверская 13")
        self.assertContains(page, "Позиций: 2")
        self.assertEqual(Client().post(f"/purchases/{first.pk}/resume/").status_code, 404)
        self.assertEqual(c.get(f"/purchases/{first.pk}/resume/").status_code, 405)
        c.post(f"/purchases/{first.pk}/resume/")
        self.assertContains(c.get("/"), "молоко 2 л")
        c.post("/", {"address": "Тверская 13", "text": "молоко 3 л"})
        first.refresh_from_db()
        self.assertEqual(first.text, "молоко 3 л")
        self.assertContains(c.get("/"), "Мира 1")

class DemoTests(TestCase):
    def test_offer_details_use_only_known_matching_base_quantities(self):
        from unittest.mock import patch
        from agregatorik.model import Basket, Need, Offer
        needs = [Need('молоко', 2000, 'мл'), Need('крупа', 1, 'уп'),
                 Need('бананы', 1000, 'г'), Need('яйца', 6, 'шт')]
        offers = [
            [Offer(1, 'Молоко тестовое', 2, 24000, 2000, 'мл', None)],
            [Offer(2, 'Крупа тестовая', 2, 50000, 2, 'уп', None)],
            [Offer(3, 'Бананы тестовые', 1, 20000, 800, 'г', None)],
            [Offer(4, 'Яйца тестовые', 1, 12000, 10, 'шт', None)],
        ]
        left = Basket('Лента', needs, offers)
        right = Basket('ВкусВилл', needs, [[], [], [], []])
        with patch('storefront.views.example', return_value=(needs, left, right)):
            page = self.client.get('/demo/')
        rows = {row['id']: row['left'] for row in page.context['rows']}
        self.assertEqual(rows[1]['actual'], '2 л')
        self.assertEqual(rows[1]['rate'], '120 ₽/л')
        self.assertEqual(rows[1]['difference'], 'Количество совпадает с запросом')
        self.assertEqual(rows[1]['price'], '240 ₽')
        self.assertIsNone(rows[2]['rate'], 'упаковки нельзя автоматически считать поштучно')
        self.assertEqual(rows[3]['difference'], 'На 200 г меньше запроса')
        self.assertEqual(rows[4]['difference'], 'На 4 шт больше запроса')
        self.assertContains(page, 'Сумма за строку</span><strong>240 ₽')
        self.assertContains(page, 'Фактическое количество: 2 л')

    def test_unknown_or_incompatible_amount_is_not_used_for_rate_or_difference(self):
        from unittest.mock import patch
        from agregatorik.model import Basket, Need, Offer
        needs = [Need('молоко', 1, 'л'), Need('товар', 1, 'уп')]
        offers = [[Offer(1, 'Молоко', 1, 10000, 0, 'мл', None)],
                  [Offer(2, 'Товар', 1, 10000, 3, 'неизвестно', None)]]
        left = Basket('Лента', needs, offers)
        right = Basket('ВкусВилл', needs, [
            [Offer(11, 'Молоко', 1, 10000, 1000, 'мл', None)],
            [Offer(12, 'Хлеб', 1, 10000, 1, 'уп', None)],
        ])
        with patch('storefront.views.example', return_value=(needs, left, right)):
            page = self.client.get('/demo/')
        rows = {row['id']: row['left'] for row in page.context['rows']}
        self.assertTrue(rows[1]['amount_unknown'])
        self.assertIsNone(rows[1]['rate'])
        self.assertIsNone(rows[1]['difference'])
        self.assertTrue(rows[2]['amount_unknown'])
        self.assertIsNone(rows[2]['rate'])
        self.assertIsNone(rows[2]['difference'])
        self.assertContains(page, 'Фактическое количество: неизвестно')

    def test_short_quantity_is_unresolved_sorted_first_and_included_in_filter(self):
        from unittest.mock import patch
        from agregatorik.model import Basket, Need, Offer
        needs = [Need('молоко', 1000, 'мл'), Need('хлеб', 1, 'уп')]
        left = Basket('Лента', needs, [
            [Offer(1, 'Молока недостаточно', 1, 10000, 500, 'мл', None)],
            [Offer(2, 'Хлеб', 1, 10000, 1, 'уп', None)],
        ])
        right = Basket('ВкусВилл', needs, [
            [Offer(11, 'Молоко', 1, 10000, 1000, 'мл', None)],
            [Offer(12, 'Хлеб', 1, 10000, 1, 'уп', None)],
        ])
        with patch('storefront.views.example', return_value=(needs, left, right)):
            page = self.client.get('/demo/')
        rows = page.context['rows']
        self.assertEqual(rows[0]['label'], 'молоко · 1 л')
        self.assertTrue(rows[0]['unresolved'])
        self.assertEqual(rows[0]['left']['difference'], 'На 500 мл меньше запроса')
        self.assertIn('Недостаточное количество для запроса', rows[0]['left']['problem'])
        self.assertNotIn('нельзя сопоставить', rows[0]['left']['problem'])
        self.assertEqual(page.context['unresolved_count'], 1)
        self.assertContains(page, 'data-unresolved="true"')
        self.assertContains(page, 'Требуют выбора: 1')

    def test_weighted_offer_does_not_claim_package_count(self):
        from unittest.mock import patch
        from agregatorik.model import Basket, Need, Offer
        needs = [Need('бананы', 500, 'г')]
        left = Basket('Лента', needs, [[Offer(1, 'Бананы весовые', .75, 15000,
                                               750, 'г', None, weighted=True)]])
        right = Basket('ВкусВилл', needs, [[]])
        with patch('storefront.views.example', return_value=(needs, left, right)):
            page = self.client.get('/demo/')
        offer = page.context['rows'][0]['left']
        self.assertIsNone(offer['sale_count'])
        self.assertEqual(offer['actual'], '750 г')
        self.assertEqual(offer['rate'], '200 ₽/кг')
        self.assertContains(page, 'Фактическое количество: 750 г')
        self.assertNotContains(page, 'Упаковок: 0,75')

    def test_incomplete_basket_not_presented_as_cheaper(self):
        c = Client()
        page = c.get("/demo/")
        self.assertContains(page, "Демонстрационные данные")
        self.assertContains(page, "1240 ₽")
        self.assertContains(page, "970 ₽")
        self.assertContains(page, "Только найденные товары")
        self.assertContains(page, "Не найдено")
        self.assertContains(page, '<span class="mobile-store" aria-hidden="true">Лента</span>', count=5, html=True)
        self.assertContains(page, '<span class="mobile-store" aria-hidden="true">ВкусВилл</span>', count=5, html=True)
        self.assertContains(page, 'headers="product-3 store-vv"')
        self.assertNotContains(page, "Дешевле")
        self.assertContains(page, "перейти к продавцу нельзя")
        self.assertEqual(Purchase.objects.count(), 0)

    def test_unresolved_rows_are_first_and_summaries_explain_coverage(self):
        page = self.client.get('/demo/')
        self.assertEqual(page.context['unresolved_count'], 1)
        self.assertEqual(page.context['rows'][0]['id'], 3)
        self.assertEqual([row['id'] for row in page.context['rows']], [3, 1, 2, 4, 5])
        self.assertContains(page, 'Известно цен: 4')
        self.assertContains(page, 'Наличие по адресу не проверено')
        self.assertContains(page, 'Требуют выбора: 1')

    def test_unknown_price_stock_and_store_error_are_not_reported_as_zero(self):
        from unittest.mock import patch
        from agregatorik.model import Basket, Need, Offer
        needs = [Need('молоко', 1, 'уп'), Need('хлеб', 1, 'уп'), Need('яйца', 1, 'уп')]
        unknown = Offer(1, 'Молоко', 1, None, 1, 'уп', None)
        short = Offer(2, 'Хлеб', 2, 10000, 1, 'уп', 1)
        available = Offer(3, 'Яйца', 1, 12000, 1, 'уп', None)
        left = Basket('Лента', needs, [[unknown], [short], [available]])
        right = Basket('ВкусВилл', needs, [[], [], []], errors={2: 'сбой'})
        with patch('storefront.views.example', return_value=(needs, left, right)):
            page = self.client.get('/demo/')
        self.assertContains(page, 'Цена не подтверждена')
        self.assertContains(page, 'Недостаточно товара')
        self.assertContains(page, 'Не удалось проверить предложение')
        self.assertEqual(page.context['vv']['sum'], None)
        self.assertContains(page, 'Нет цен')
        self.assertEqual(page.context['unresolved_count'], 3)

class LineEditingTests(TestCase):
    def setUp(self):
        self.client.post('/', {'address': 'Тверская 13', 'text': 'молоко 1 л\nмолоко 2 л'})
        self.purchase = Purchase.objects.get()
        self.first, self.second = list(self.purchase.lines.all())

    def snapshot(self):
        import hashlib
        self.purchase.refresh_from_db()
        return hashlib.sha256(self.purchase.text.encode()).hexdigest()

    def url(self, line):
        return f'/purchases/{self.purchase.pk}/lines/{line.pk}/'

    def test_edit_duplicate_independently_and_delete(self):
        snapshot = self.snapshot()
        self.client.post(self.url(self.second), {'snapshot': snapshot, 'line_text': 'молоко 3 л', 'action': 'save'})
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 1 л\nмолоко 3 л')
        self.second.refresh_from_db()
        self.assertEqual(self.second.text, 'молоко 3 л')
        self.assertEqual(self.purchase.lines.first().pk, self.first.pk)
        self.client.post(self.url(self.first), {'snapshot': self.snapshot(), 'line_text': self.first.text, 'action': 'delete'})
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 3 л')
        self.assertEqual(self.purchase.lines.get().pk, self.second.pk)

    def test_comparison_edits_uuid_line_and_returns_to_same_comparison_anchor(self):
        comparison_url = f'/purchases/{self.purchase.pk}/comparison/'
        page = self.client.post('/', {
            'address': 'Тверская 13', 'text': 'молоко 1 л\nмолоко 2 л', 'intent': 'compare'
        }, follow=True)
        self.assertEqual(page.request['PATH_INFO'], comparison_url)
        self.assertNotContains(page, 'Тестовое сравнение обновлено после изменения списка')
        self.assertContains(page, f'?edit_line={self.first.pk}#edit-{self.first.pk}')
        self.assertContains(page, f'?edit_line={self.second.pk}#edit-{self.second.pk}')
        self.assertContains(page, f'headers="product-{self.first.pk} store-vv"')
        snapshot = self.snapshot()
        response = self.client.post(self.url(self.second), {
            'snapshot': snapshot, 'line_text': 'молоко 3 л', 'action': 'save',
            'return_to': 'comparison',
        })
        self.assertEqual(response.status_code, 302)
        self.assertIn(f'#product-{self.second.pk}', response['Location'])
        self.assertIn('?updated=1', response['Location'])
        result = self.client.get(response['Location'])
        self.assertContains(result, 'молоко · 3 л')
        self.assertEqual(result.context['updated_line'], str(self.second.pk))
        self.assertContains(result, 'role="status" aria-live="polite">Тестовое сравнение обновлено после изменения списка.')
        self.assertContains(result, f'id="product-{self.second.pk}" tabindex="-1"')
        replay = self.client.get(response['Location'])
        self.assertNotContains(replay, 'Тестовое сравнение обновлено после изменения списка')
        self.purchase.refresh_from_db()
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 1 л\nмолоко 3 л')
        self.assertEqual(self.first.text, 'молоко 1 л')
        self.assertEqual(self.second.text, 'молоко 3 л')
        open_redirect = self.client.post(self.url(self.second), {
            'snapshot': self.snapshot(), 'line_text': 'молоко 3 л', 'action': 'save',
            'return_to': 'https://example.invalid/',
        })
        self.assertEqual(open_redirect['Location'], '/')

    def test_comparison_edit_error_and_stale_version_keep_the_draft(self):
        comparison_url = f'/purchases/{self.purchase.pk}/comparison/'
        page = self.client.get(comparison_url + f'?edit_line={self.second.pk}#edit-{self.second.pk}')
        self.assertContains(page, 'value="молоко 2 л"')
        snapshot = self.snapshot()
        invalid = self.client.post(self.url(self.second), {
            'snapshot': snapshot, 'line_text': '123', 'action': 'save', 'return_to': 'comparison',
        }, follow=True)
        self.assertContains(invalid, 'Проверьте название')
        self.assertContains(invalid, 'value="123"')
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 1 л\nмолоко 2 л')

        stale = self.snapshot()
        self.client.post('/', {'address': 'Тверская 13', 'text': 'молоко 4 л\nмолоко 2 л'})
        response = self.client.post(self.url(self.second), {
            'snapshot': stale, 'line_text': 'молоко 5 л', 'action': 'save', 'return_to': 'comparison',
        }, follow=True)
        self.assertContains(response, 'изменился в другой вкладке')
        self.assertContains(response, 'value="молоко 5 л"')
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 4 л\nмолоко 2 л')

    def test_comparison_is_owner_scoped_and_demo_has_no_edit_actions(self):
        url = f'/purchases/{self.purchase.pk}/comparison/'
        self.assertEqual(self.client.get(url + '?edit_line=not-a-uuid').status_code, 404)
        self.assertEqual(Client().get(url).status_code, 404)
        self.assertEqual(Client().get(f'{url}?edit_line={self.first.pk}').status_code, 404)
        page = self.client.get('/demo/')
        self.assertNotContains(page, 'Изменить запрос')
        self.assertEqual(Client().get(url + '?edit_line=not-a-uuid').status_code, 404)
        owned_page = self.client.get(url + '?updated=1')
        self.assertEqual(owned_page.context['updated_line'], '')
        self.assertNotContains(owned_page, 'Тестовое сравнение обновлено после изменения списка')

    def test_error_preserves_input_and_others(self):
        response = self.client.post(self.url(self.first), {'snapshot': self.snapshot(), 'line_text': '123', 'action': 'save'}, follow=True)
        self.assertContains(response, 'Проверьте название')
        self.assertContains(response, 'value="123"')
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 1 л\nмолоко 2 л')

    def test_stale_and_foreign_session_cannot_change(self):
        stale = self.snapshot()
        self.client.post(self.url(self.first), {'snapshot': stale, 'line_text': 'молоко 4 л', 'action': 'save'})
        response = self.client.post(self.url(self.second), {'snapshot': stale, 'line_text': 'молоко 5 л', 'action': 'save'}, follow=True)
        self.assertContains(response, 'изменился в другой вкладке')
        self.assertEqual(Client().post(self.url(self.second), {'snapshot': stale, 'line_text': 'молоко 5 л', 'action': 'save'}).status_code, 404)
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 4 л\nмолоко 2 л')

    def test_bulk_edit_keeps_unchanged_id(self):
        self.client.post('/', {'address': 'Тверская 13', 'text': 'хлеб\nмолоко 1 л\nмолоко 2 л'})
        lines = list(self.purchase.lines.all())
        self.assertEqual([x.pk for x in lines[1:]], [self.first.pk, self.second.pk])

class TestComparisonTests(TestCase):
    def test_compares_saved_list_without_changing_it(self):
        c = Client()
        c.post('/', {'address': 'Тверская 13', 'text': 'молоко 2 л\nяйца 10 шт'})
        purchase = Purchase.objects.get()
        response = c.post('/compare-test/', follow=True)
        self.assertContains(response, 'молоко')
        self.assertContains(response, 'яйца')
        self.assertContains(response, 'Товары и цены вымышлены')
        self.assertContains(response, 'Не найдено')
        self.assertContains(response, 'перейти к продавцу нельзя')
        purchase.refresh_from_db()
        self.assertEqual(purchase.text, 'молоко 2 л\nяйца 10 шт')
        self.assertEqual(Client().post('/compare-test/').status_code, 302)

    def test_invalid_saved_list_is_not_compared(self):
        c = Client()
        c.post('/', {'address': 'Тверская 13', 'text': '123'})
        response = c.post('/compare-test/', follow=True)
        self.assertContains(response, 'Проверьте сохранённый список')
        self.assertNotContains(response, 'Товары и цены вымышлены')

class CommonTotalsTests(TestCase):
    def test_only_shared_available_prices_are_included(self):
        page = self.client.get('/demo/')
        self.assertEqual(page.context['common_count'], 4)
        self.assertEqual(page.context['common_lenta'], '1040 ₽')
        self.assertEqual(page.context['common_vv'], '970 ₽')
        self.assertContains(page, 'Товары и марки могут отличаться')

    def test_no_shared_positions_has_no_zero_price_claim(self):
        self.client.post('/', {'address': 'Тверская 13', 'text': 'бананы 1 кг'})
        page = self.client.post('/compare-test/', follow=True)
        self.assertEqual(page.context['common_count'], 0)
        self.assertIsNone(page.context['common_lenta'])
        self.assertContains(page, 'Общих позиций с известными ценами нет')


class MainComparisonTests(TestCase):
    def test_compare_from_unsaved_list_saves_then_compares(self):
        page = self.client.post('/', {'address': 'Тверская 13', 'text': 'молоко 2 л\nяйца 10 шт', 'intent': 'compare'}, follow=True)
        self.assertContains(page, 'Товары и цены вымышлены')
        self.assertContains(page, 'молоко')
        self.assertEqual(Purchase.objects.get().text, 'молоко 2 л\nяйца 10 шт')

    def test_main_page_example_and_navigation(self):
        page = self.client.get('/')
        self.assertContains(page, 'Пример сравнения')
        self.assertContains(page, 'Цены вымышлены')
        self.assertContains(page, 'Недавние списки')
        self.assertContains(page, 'Сравнить цены')
