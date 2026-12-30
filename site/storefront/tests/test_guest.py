import hashlib
from django.test import TestCase, Client
from agregatorik.model import parse
from storefront.catalog import CATALOG
from storefront.models import Purchase, PurchaseConflict, PurchaseOfferChoice
from storefront.services.purchases import sync_lines


def post_home(client, address, text, intent=None, follow=False):
    selected = client.session.get('site_purchase')
    purchase = Purchase.objects.filter(pk=selected).first() if selected is not None else None
    data = {'address': address, 'text': text,
            'purchase_id': str(purchase.pk) if purchase else '',
            'revision': str(purchase.revision) if purchase else ''}
    if intent is not None:
        data['intent'] = intent
    return client.post('/', data, follow=follow)


class GuestPurchaseTests(TestCase):
    def test_demo_catalog_lines_keep_name_and_packaging_parser_compatible(self):
        expected = [
            ('молоко', 930, 'мл'), ('молоко', 1000, 'мл'),
            ('яйца куриные', 10, 'шт'), ('бананы', 1000, 'г'),
            ('хлеб пшеничный', 1, 'уп'), ('гречка ядрица', 800, 'г'),
        ]
        self.assertEqual(len(CATALOG), 6)
        for item, want in zip(CATALOG, expected):
            needs = parse(f"{item['name']} {item['pack']}")
            self.assertEqual(len(needs), 1)
            self.assertEqual((needs[0].query, needs[0].amount, needs[0].unit), want)
        page = Client().get('/')
        self.assertContains(page, 'data-search="Молоко 930 мл молочное"')
        self.assertContains(page, 'data-search="Гречка ядрица 800 г бакалея"')

    def test_exact_catalog_offer_is_saved_and_retained_for_an_unchanged_line(self):
        client = Client()
        response = client.post("/", {
            "address": "Тверская, 13",
            "text": "Яйца 10 шт\nМолоко 930 мл",
            "intent": "compare",
            "catalog_choice": ["1:lenta:catalog-milk-930", "1:vv:catalog-milk-930", "0:lenta:catalog-milk-930"],
        })
        choice = PurchaseOfferChoice.objects.get()
        self.assertEqual((choice.line.position, choice.store, choice.offer_key),
                         (1, "lenta", "catalog-milk-930"))
        url = response["Location"].split("?", 1)[0]
        self.assertContains(client.get(url), "89 ₽")
        post_home(client, "Тверская, 13", "Молоко 930 мл", "compare")
        self.assertContains(client.get(url), "89 ₽")
        self.assertEqual(PurchaseOfferChoice.objects.get().line_id, choice.line_id)

    def test_home_keeps_demo_and_live_catalog_choices_after_pack_quantity_changes(self):
        client = Client()
        data = {"address": "Тверская, 13", "text": "Яйца 10 шт\nМолоко 1860 мл",
                "catalog_choice": ["1:lenta:catalog-milk-930", "1:vv:live-123:Молоко 930 мл"]}
        client.post("/", data)
        purchase = Purchase.objects.get()
        milk = purchase.lines.get(position=1)
        self.assertEqual(dict(milk.offer_choices.values_list("store", "offer_key")),
                         {"lenta": "catalog-milk-930", PurchaseOfferChoice.LIVE_STORES["vv"]: "live-123"})
        page = client.get("/")
        self.assertContains(page, 'data-saved-catalog-choice="1:lenta:catalog-milk-930"')
        self.assertContains(page, 'data-saved-catalog-choice="1:vv:live-123"')
        self.assertContains(page, 'data-saved-catalog-pack="Молоко 930 мл"', count=2)
        self.assertContains(client.get(f"/purchases/{purchase.pk}/comparison/"), "178 ₽")

    def test_home_catalog_pack_is_scoped_to_the_chosen_product_and_article(self):
        client = Client()
        data = {"address": "Тверская, 13", "text": "Молоко 1860 мл",
                "catalog_choice": ["0:vv:catalog-milk-930", "0:vv:live-123:Хлеб 930 мл"]}
        client.post("/", data)
        self.assertFalse(PurchaseOfferChoice.objects.filter(offer_key="catalog-milk-930").exists())
        self.assertContains(client.get("/"), 'data-saved-catalog-choice="0:vv:live-123"')
        self.assertNotContains(client.get("/"), 'data-saved-catalog-pack="Хлеб 930 мл"')

    def test_guest_address_book_preserves_list_and_is_session_scoped(self):
        client = Client()
        post_home(client, "Тверская 13", "молоко 1 л")
        purchase = Purchase.objects.get()
        def action(data):
            purchase.refresh_from_db()
            return client.post('/', {**data, 'purchase_id': purchase.pk, 'revision': purchase.revision})
        action({'intent': 'save_address', 'new_address': 'Мира, 1', 'label': 'Дом', 'address': 'Тверская 13', 'text': 'яйца 10 шт'})
        purchase.refresh_from_db()
        action({'intent': 'save_address', 'new_address': 'Ленина, 2', 'label': 'Работа', 'address': 'Мира, 1', 'text': 'яйца 10 шт'})
        purchase.refresh_from_db()
        response = action({'select_address': 'Мира, 1', 'address': 'Ленина, 2', 'text': 'яйца 10 шт'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/')
        page = client.get('/')
        self.assertContains(page, 'Мира, 1')
        self.assertContains(page, 'Москва · Дом')
        self.assertContains(page, 'value="Мира, 1" placeholder="Тверская, 13"')
        self.assertContains(page, 'яйца 10 шт')
        self.assertContains(page, 'Сделать основным')
        self.assertContains(page, 'action="#result"')
        self.assertContains(page, 'name="select_address"')
        self.assertContains(page, 'name="set_primary"')
        self.assertContains(page, 'name="rename_address"')
        self.assertContains(page, 'data-delete-address="Мира, 1"')
        self.assertContains(page, 'id="delete-address-confirm-cancel" autofocus')
        self.assertContains(page, 'class="brand-home" href="/"')
        comparison = client.get(f'/purchases/{purchase.pk}/comparison/')
        self.assertContains(comparison, 'class="brand-home" href="/"')
        purchase.refresh_from_db()
        old_revision, old_text, old_address = purchase.revision, purchase.text, purchase.address
        response = action({'set_primary': 'Ленина, 2', 'address': 'Мира, 1', 'text': 'черновой список'})
        purchase.refresh_from_db()
        self.assertEqual((purchase.revision, purchase.text, purchase.address), (old_revision, old_text, old_address))
        page = client.get(response['Location'])
        self.assertContains(page, 'черновой список')
        self.assertContains(page, 'Основной')
        self.assertContains(page, 'Москва · Дом')
        post_home(client, '', 'новый список')
        page = client.get('/')
        self.assertContains(page, 'Ленина, 2')
        self.assertContains(page, 'Москва · Работа')
        other = Client().get('/')
        self.assertNotContains(other, 'Мира, 1')

    def test_invalid_address_keeps_each_unsaved_tab_separate(self):
        client = Client()
        client.get('/')

        def submit(text):
            return client.post('/', {
                'intent': 'save_address', 'text': text, 'address': 'Арбат, 1',
                'purchase_id': '', 'revision': '', 'new_address': '',
            })

        first = submit('Молоко 1 л')
        second = submit('Сок 500 мл')
        for response, text in [(first, 'Молоко 1 л'), (second, 'Сок 500 мл')]:
            page = client.get(response['Location']) if response.status_code == 302 else response
            self.assertContains(page, 'Укажите улицу и дом')
            self.assertEqual(page.context['form_text'], text)
            self.assertEqual(page.context['form_address'], 'Арбат, 1')
            self.assertIsNone(page.context['purchase'])
        self.assertFalse(Purchase.objects.exists())

    def test_address_redirects_return_their_own_drafts_for_the_same_purchase(self):
        client = Client()
        post_home(client, 'Арбат, 1', 'Хлеб')
        purchase = Purchase.objects.get()
        data = {'purchase_id': purchase.pk, 'revision': purchase.revision,
                'address': purchase.address, 'intent': 'save_address', 'new_address': ''}
        first = client.post('/', {**data, 'text': 'Творог 300 г'})
        second = client.post('/', {**data, 'text': 'Сок 500 мл'})
        for response, text in [(second, 'Сок 500 мл'), (first, 'Творог 300 г')]:
            page = client.get(response['Location'])
            self.assertContains(page, 'Укажите улицу и дом')
            self.assertEqual(page.context['form_text'], text)
            replay = client.get(response['Location'])
            self.assertEqual(replay.context['form_text'], 'Хлеб')
        self.assertEqual(client.get('/').context['form_text'], 'Хлеб')

    def test_address_draft_uses_canonical_purchase_id(self):
        client = Client()
        post_home(client, 'Арбат, 1', 'Хлеб')
        purchase = Purchase.objects.get()
        response = client.post('/', {
            'purchase_id': f'0{purchase.pk}', 'revision': purchase.revision,
            'address': purchase.address, 'intent': 'save_address',
            'new_address': '', 'text': 'Бананы 1 кг',
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response['Location'].startswith(f'/?purchase_id={purchase.pk}&address_draft='))
        page = client.get(response['Location'])
        self.assertContains(page, 'Укажите улицу и дом')
        self.assertEqual(page.context['form_text'], 'Бананы 1 кг')

    def test_address_draft_rejects_malformed_purchase_id(self):
        client = Client()
        response = client.post('/', {
            'intent': 'save_address', 'purchase_id': 'invalid',
            'new_address': '', 'text': 'молоко 1 л',
        })
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Purchase.objects.exists())

    def test_rejected_address_deletion_preserves_guest_address_book(self):
        client = Client()
        addresses = [{'address': 'Мира, 1', 'label': 'Дом'}]
        session = client.session
        session['site_addresses'] = addresses
        session['site_primary_address'] = 'Мира, 1'
        session.save()
        foreign_purchase = Purchase.objects.create(owner='11111111-1111-4111-8111-111111111111')
        for purchase_id in ('invalid', foreign_purchase.pk, foreign_purchase.pk + 1):
            with self.subTest(purchase_id=purchase_id):
                response = client.post('/', {'delete_address': 'Мира, 1', 'purchase_id': purchase_id})
                self.assertEqual(response.status_code, 404)
                self.assertEqual(client.session['site_addresses'], addresses)
                self.assertEqual(client.session['site_primary_address'], 'Мира, 1')

    def test_address_book_rejects_empty_and_duplicate_without_creating_purchase(self):
        client = Client()
        client.post('/', {'intent': 'save_address', 'new_address': '', 'label': 'Дом', 'address': '', 'text': 'молоко 1 л'})
        self.assertFalse(Purchase.objects.exists())
        session = client.session
        session['site_addresses'] = [{'address': 'Мира, 1', 'label': 'Дом'}]
        session.save()
        page = client.post('/', {'intent': 'save_address', 'new_address': 'Мира, 1', 'label': 'Работа', 'address': '', 'text': 'молоко 1 л'})
        self.assertFalse(Purchase.objects.exists())
        self.assertEqual(len(client.session['site_addresses']), 1)

    def test_address_book_rename_delete_keeps_purchase_and_clears_primary(self):
        client = Client()
        post_home(client, 'Мира, 1', 'молоко 1 л')
        purchase = Purchase.objects.get()
        session = client.session
        session['site_addresses'] = [
            {'address': 'Мира, 1', 'label': 'Дом'},
            {'address': 'Ленина, 2', 'label': 'Работа'},
        ]
        session['site_primary_address'] = 'Мира, 1'
        session.save()
        original = (purchase.address, purchase.text, purchase.revision)
        data = {'purchase_id': purchase.pk, 'revision': purchase.revision, 'address': purchase.address, 'text': 'несохранённый список'}
        response = client.post('/', {**data, 'rename_address': 'Мира, 1', 'rename_label_Мира, 1': 'Квартира'})
        self.assertEqual(response.status_code, 302)
        page = client.get(response['Location'])
        self.assertContains(page, 'Москва · Квартира')
        self.assertContains(page, 'несохранённый список')
        self.assertEqual(client.session['site_addresses'][0]['label'], 'Квартира')
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text, purchase.revision), original)

        response = client.post('/', {**data, 'text': 'текущий черновик', 'delete_address': 'Мира, 1'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(client.session.get('site_primary_address'), '')
        page = client.get(response['Location'])
        self.assertContains(page, 'Москва · Адрес')
        self.assertContains(page, 'текущий черновик')
        self.assertEqual([item['address'] for item in client.session['site_addresses']], ['Ленина, 2'])
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text, purchase.revision), original)

        response = client.post('/', {**data, 'intent': 'save_address', 'new_address': 'Садовая, 3', 'label': 'После удаления', 'text': 'список после удаления'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(client.session.get('site_primary_address'), '')
        self.assertEqual(client.session['site_addresses'][-1]['label'], 'После удаления')
        client.post('/purchases/new/')
        new_page = client.get('/')
        self.assertEqual(new_page.context['form_address'], '')
        self.assertEqual(client.session.get('site_primary_address'), '')

    def test_address_rename_stays_bound_to_original_purchase_and_catalog_choice(self):
        client = Client()
        post_home(client, 'Тверская, 13', 'Молоко 930 мл')
        original = Purchase.objects.get()
        session = client.session
        session['site_addresses'] = [{'address': 'Тверская, 13', 'label': 'Адрес'}]
        session.save()
        original_choice = '0:lenta:catalog-milk-930'
        PurchaseOfferChoice.objects.create(line=original.lines.get(), store='lenta', offer_key='catalog-milk-930', revision=original.revision)
        client.post('/purchases/new/')
        post_home(client, 'Арбат, 1', 'Сыр 200 г')
        other = Purchase.objects.exclude(pk=original.pk).get()

        response = client.post('/', {
            'purchase_id': original.pk, 'revision': original.revision,
            'address': original.address, 'text': original.text,
            'catalog_choice': [original_choice],
            'rename_address': 'Тверская, 13', 'rename_label_Тверская, 13': 'Дом',
        })
        self.assertIn(f'purchase_id={original.pk}', response['Location'])
        page = client.get(response['Location'])
        self.assertEqual(page.context['purchase'].pk, original.pk)
        self.assertContains(page, 'Молоко 930 мл')
        self.assertContains(page, 'data-saved-catalog-choice="0:lenta:catalog-milk-930"')
        self.assertContains(page, 'data-saved-catalog-line="Молоко 930 мл"')

        client.post('/', {
            'purchase_id': original.pk, 'revision': original.revision,
            'address': original.address, 'text': original.text,
            'catalog_choice': [original_choice], 'intent': 'compare',
        })
        original.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(original.text, 'Молоко 930 мл')
        self.assertEqual(other.text, 'Сыр 200 г')
        self.assertEqual(PurchaseOfferChoice.objects.get(line__purchase=original).offer_key, 'catalog-milk-930')

    def test_deleting_line_renumbers_and_retains_neighbor_selection(self):
        client = Client()
        post_home(client, 'Тверская, 13', 'Молоко 1 л\nКефир 900 г')
        purchase = Purchase.objects.get()
        first, second = list(purchase.lines.all())
        PurchaseOfferChoice.objects.create(line=second, store='vv', offer_key='test-sub-3', revision=purchase.revision)
        snapshot = hashlib.sha256(purchase.text.encode()).hexdigest()

        response = client.post(f'/purchases/{purchase.pk}/lines/{first.pk}/', {
            'snapshot': snapshot, 'revision': purchase.revision,
            'line_text': first.text, 'action': 'delete', 'return_to': 'comparison',
        })

        self.assertEqual(response.status_code, 302)
        purchase.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(purchase.text, 'Кефир 900 г')
        self.assertEqual(second.position, 0)
        self.assertEqual(second.offer_choices.get().revision, purchase.revision)
        page = client.get(f'/purchases/{purchase.pk}/comparison/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'вариант')

    def test_reordering_lines_keeps_catalog_article_and_saved_quantity(self):
        client = Client()
        post_home(client, 'Тверская, 13', 'Сок 500 мл\nМолоко 930 мл')
        purchase = Purchase.objects.get()
        juice, milk = list(purchase.lines.all())
        milk.quantities = {'common-base': [930, 'мл'], 'vv': [2, 'уп']}
        milk.save(update_fields=['quantities'])
        PurchaseOfferChoice.objects.create(line=milk, store='vv', offer_key='catalog-milk-930', revision=purchase.revision)
        purchase.text = 'Молоко 930 мл\nСок 500 мл'
        purchase.revision += 1
        purchase.save(update_fields=['text', 'revision'])

        lines = sync_lines(purchase)

        self.assertEqual(lines[0].pk, milk.pk)
        self.assertEqual(lines[0].quantities, {'common-base': [930, 'мл'], 'vv': [2, 'уп']})
        self.assertEqual(lines[0].offer_choices.get().offer_key, 'catalog-milk-930')
        self.assertEqual(lines[0].offer_choices.get().revision, purchase.revision)
        self.assertEqual(lines[1].pk, juice.pk)

    def test_editing_first_of_duplicate_lines_keeps_last_duplicate_quantity(self):
        client = Client()
        post_home(client, 'Тверская, 13', 'Молоко 500 мл\nСок 500 мл\nМолоко 500 мл')
        purchase = Purchase.objects.get()
        first, _, last = list(purchase.lines.all())
        last.quantities = {'common-base': [1000, 'мл'], 'vv': [2, 'уп']}
        last.save(update_fields=['quantities'])
        purchase.text = 'Молоко 1 л\nСок 500 мл\nМолоко 500 мл'
        purchase.revision += 1
        purchase.save(update_fields=['text', 'revision'])

        lines = sync_lines(purchase)

        self.assertNotEqual(lines[0].pk, last.pk)
        self.assertEqual(lines[2].pk, last.pk)
        self.assertEqual(lines[2].quantities, {'common-base': [1000, 'мл'], 'vv': [2, 'уп']})

    def test_inserting_rows_before_duplicate_lines_keeps_their_original_order(self):
        client = Client()
        post_home(client, 'Тверская, 13', 'Молоко 500 мл\nСок 500 мл\nМолоко 500 мл')
        purchase = Purchase.objects.get()
        first, _, last = list(purchase.lines.all())
        first.quantities = {'common-base': [500, 'мл'], 'vv': [1, 'уп']}
        last.quantities = {'common-base': [1000, 'мл'], 'vv': [2, 'уп']}
        first.save(update_fields=['quantities'])
        last.save(update_fields=['quantities'])
        purchase.text = 'Хлеб 400 г\nЯйца 10 шт\nМолоко 500 мл\nСок 500 мл\nМолоко 500 мл'
        purchase.revision += 1
        purchase.save(update_fields=['text', 'revision'])

        lines = sync_lines(purchase)

        self.assertEqual(lines[2].pk, first.pk)
        self.assertEqual(lines[4].pk, last.pk)
        self.assertEqual(lines[2].quantities, {'common-base': [500, 'мл'], 'vv': [1, 'уп']})
        self.assertEqual(lines[4].quantities, {'common-base': [1000, 'мл'], 'vv': [2, 'уп']})

    def test_editing_first_adjacent_duplicate_keeps_second_duplicate_quantity(self):
        client = Client()
        post_home(client, 'Тверская, 13', 'Молоко 500 мл\nМолоко 500 мл')
        purchase = Purchase.objects.get()
        first, second = list(purchase.lines.all())
        second.quantities = {'common-base': [1000, 'мл'], 'vv': [2, 'уп']}
        second.save(update_fields=['quantities'])
        purchase.text = 'Сок 500 мл\nМолоко 500 мл'
        purchase.revision += 1
        purchase.save(update_fields=['text', 'revision'])

        lines = sync_lines(purchase)

        self.assertEqual(lines[1].pk, second.pk)
        self.assertEqual(lines[1].quantities, {'common-base': [1000, 'мл'], 'vv': [2, 'уп']})

    def test_general_conflict_resolution_restores_catalog_choice(self):
        client = Client()
        post_home(client, 'Тверская, 13', 'Сок 500 мл\nМолоко 930 мл')
        purchase = Purchase.objects.get()
        choice = '1:lenta:catalog-milk-930'
        client.post('/', {
            'purchase_id': purchase.pk, 'revision': purchase.revision,
            'address': purchase.address, 'text': purchase.text,
            'catalog_choice': [choice], 'intent': 'compare',
        })
        purchase.refresh_from_db()
        self.assertEqual(PurchaseOfferChoice.objects.get(line__purchase=purchase, store='lenta').offer_key, 'catalog-milk-930')
        stale_revision = purchase.revision
        post_home(client, purchase.address, 'Сок 500 мл\nМолоко 930 мл\nХлеб 400 г')
        purchase.refresh_from_db()
        response = client.post('/', {
            'purchase_id': purchase.pk, 'revision': stale_revision,
            'address': purchase.address, 'text': 'Сок 500 мл\nМолоко 930 мл',
            'catalog_choice': [choice], 'intent': 'compare',
        })
        self.assertIn('conflict=', response['Location'])
        conflict = PurchaseConflict.objects.get(purchase=purchase)
        self.assertEqual(conflict.catalog_choices, [choice])

        client.post('/', {
            'purchase_id': purchase.pk, 'revision': purchase.revision,
            'conflict_id': conflict.pk, 'intent': 'resolve_conflict',
        })

        purchase.refresh_from_db()
        milk_choice = PurchaseOfferChoice.objects.get(line__purchase=purchase, line__text='Молоко 930 мл', store='lenta')
        self.assertEqual(milk_choice.offer_key, 'catalog-milk-930')
        self.assertEqual(milk_choice.revision, purchase.revision)

    def test_stale_address_form_becomes_conflict_instead_of_overwriting_purchase(self):
        client = Client()
        post_home(client, 'Тверская, 13', 'Молоко 930 мл')
        purchase = Purchase.objects.get()
        choice = '0:vv:catalog-milk-930'
        response = client.post('/', {
            'purchase_id': purchase.pk, 'revision': purchase.revision,
            'address': purchase.address, 'text': purchase.text, 'catalog_choice': [choice],
            'rename_address': 'Тверская, 13', 'rename_label_Тверская, 13': 'Дом',
        })
        Purchase.objects.filter(pk=purchase.pk).update(
            address='Арбат, 1', revision=purchase.revision + 1,
        )

        conflict_redirect = client.get(response['Location'])
        conflict_page = client.get(conflict_redirect['Location'])
        conflict = PurchaseConflict.objects.get(purchase=purchase)
        self.assertContains(conflict_page, 'Черновик этой вкладки сохранён отдельно')
        self.assertEqual(conflict.text, 'Молоко 930 мл')
        self.assertEqual(conflict.catalog_choices, [choice])

        resolved = client.post('/', {
            'purchase_id': purchase.pk, 'revision': purchase.revision + 1,
            'conflict_id': conflict.pk, 'intent': 'resolve_conflict',
        })
        self.assertIn(f'purchase_id={purchase.pk}', resolved['Location'])
        self.assertNotIn('conflict=', resolved['Location'])
        purchase.refresh_from_db()
        self.assertEqual(purchase.address, 'Тверская, 13')

    def test_first_address_on_empty_guest_purchase_uses_prg_without_list_error(self):
        client = Client()
        response = client.post('/', {'intent': 'save_address', 'new_address': 'Тверская, 13', 'label': 'Дом', 'address': '', 'text': ''})
        self.assertEqual(response.status_code, 302)
        page = client.get(response['Location'])
        self.assertContains(page, 'Тверская, 13')
        self.assertNotContains(page, 'Добавьте хотя бы один продукт')

    def test_saves_and_restores_guest_purchase(self):
        c = Client()
        result = post_home(c, "Тверская 13", "молоко 2 л\nяйца 10 шт")
        self.assertContains(result, "Распознали продукты")
        page = c.get("/")
        self.assertContains(page, "Тверская 13")
        self.assertContains(page, "молоко 2 л")
        self.assertNotContains(Client().get("/"), "Тверская 13")

    def test_invalid_input_is_preserved(self):
        c = Client()
        result = post_home(c, "Тверская 13", "123")
        self.assertContains(result, "Проверьте название")
        self.assertContains(c.get("/"), "123")

    def test_multiple_line_errors_keep_duplicates_text_and_address(self):
        c = Client()
        entered = '123\nмолоко 1 л\nмолоко 1 л\n456'
        response = post_home(c, 'Тверская 13, подъезд 2', entered, 'compare')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Строка 1:')
        self.assertContains(response, 'Строка 4:')
        self.assertContains(response, 'id="text" name="text"')
        self.assertContains(response, entered)
        self.assertContains(response, 'value="Тверская 13, подъезд 2"')
        self.assertEqual(response.context['list_line_errors'][0]['line'], 1)
        self.assertEqual(response.context['list_line_errors'][1]['line'], 4)

    def test_empty_list_and_more_than_fifteen_have_common_errors(self):
        c = Client()
        empty = post_home(c, 'Тверская 13', '', 'compare')
        self.assertContains(empty, 'Добавьте хотя бы один продукт')
        self.assertContains(empty, 'value="Тверская 13"')
        too_many_text = '\n'.join(f'молоко {index} уп' for index in range(1, 17))
        too_many = post_home(c, 'Тверская 13', too_many_text, 'compare')
        self.assertContains(too_many, 'не больше 15')
        self.assertEqual(too_many.context['list_line_errors'], [])
        self.assertContains(too_many, too_many_text)

    def test_product_limit_counts_comma_and_semicolon_separated_items(self):
        c = Client()
        for separator in (', ', '; '):
            entered = separator.join(f'молоко {index} уп' for index in range(1, 17))
            response = post_home(c, 'Тверская 13', entered, 'compare')
            self.assertContains(response, 'не больше 15')
            self.assertEqual(response.context['list_line_errors'], [])

    def test_invalid_product_inside_multi_product_physical_line_gets_line_number(self):
        c = Client()
        response = post_home(c, 'Тверская 13', 'молоко 1 л, 123, яйца 10 шт')
        self.assertEqual([x['line'] for x in response.context['list_line_errors']], [1])
        self.assertContains(response, 'Строка 1:')
        self.assertContains(response, 'aria-invalid="true"')
        self.assertContains(response, 'aria-describedby="list-hint quantities list-error list-line-errors"')
        self.assertContains(response, 'id="list-line-errors"')

    def test_address_error_is_associated_only_with_address_field(self):
        c = Client()
        response = post_home(c, '', 'молоко 1 л')
        textarea = response.content.decode().split('<textarea', 1)[1].split('>', 1)[0]
        address = response.content.decode().split('<input id="address"', 1)[1].split('>', 1)[0]
        self.assertNotIn('aria-invalid="true"', textarea)
        self.assertIn('aria-invalid="true"', address)
        self.assertIn('address-error', address)

    def test_same_invalid_line_is_reported_for_each_occurrence(self):
        c = Client()
        entered = '123\n123'
        response = post_home(c, 'Тверская 13', entered)
        self.assertContains(response, 'Строка 1:')
        self.assertContains(response, 'Строка 2:')
        self.assertEqual([x['line'] for x in response.context['list_line_errors']], [1, 2])

    def test_compare_rejects_empty_or_whitespace_address_and_preserves_input(self):
        for address in ('', '   '):
            client = Client()
            response = post_home(client, address, 'молоко 1 л', 'compare')
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, 'Укажите адрес доставки')
            self.assertContains(response, 'aria-invalid="true"')
            self.assertContains(response, 'id="address-error"')
            self.assertNotContains(response, 'Сравнение корзин')
            self.assertEqual(response.context['form_address'], address)
            purchase = Purchase.objects.get(owner=client.session['site_owner'])
            self.assertEqual(purchase.address, address)
            denied = client.post('/compare-test/', {'purchase_id': purchase.pk}, follow=True)
            self.assertNotContains(denied, 'Сравнение корзин')

    def test_resolving_conflict_with_blank_address_keeps_error_and_input(self):
        client = Client()
        post_home(client, 'Тверская 13', 'молоко 1 л')
        purchase = Purchase.objects.get()
        stale = purchase.revision
        post_home(client, 'Тверская 14', 'яйца 10 шт')
        client.post('/', {'purchase_id': purchase.pk, 'revision': stale,
                          'address': '   ', 'text': 'хлеб 1 уп'})
        draft = PurchaseConflict.objects.get(purchase=purchase)
        purchase.refresh_from_db()
        saved_revision = purchase.revision
        response = client.post('/', {'intent': 'resolve_conflict', 'after_resolve': 'compare',
                                     'purchase_id': purchase.pk, 'revision': purchase.revision,
                                     'conflict_id': draft.pk}, follow=True)
        self.assertContains(response, 'Укажите адрес доставки')
        self.assertContains(response, 'value="   "')
        self.assertNotContains(response, 'Сравнение корзин')
        self.assertEqual(response.context['form_address'], 'Тверская 14')
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text, purchase.revision), ('Тверская 14', 'яйца 10 шт', saved_revision))
        self.assertTrue(PurchaseConflict.objects.filter(pk=draft.pk).exists())
        response = client.post('/', {'intent': 'resolve_conflict', 'purchase_id': purchase.pk,
                                     'revision': saved_revision, 'conflict_id': draft.pk,
                                     'draft_address': 'Байкальская 41к2'})
        self.assertEqual(response.status_code, 302)
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text, purchase.revision), ('Байкальская 41к2', 'хлеб 1 уп', saved_revision + 1))
        self.assertFalse(PurchaseConflict.objects.filter(pk=draft.pk).exists())

    def test_correcting_conflict_address_keeps_catalog_choice_and_respects_new_revision(self):
        client = Client()
        post_home(client, 'Тверская 13', 'молоко 1 л')
        purchase = Purchase.objects.get()
        stale = purchase.revision
        post_home(client, 'Тверская 14', 'яйца 10 шт')
        choice = '0:lenta:catalog-milk-930'
        client.post('/', {'purchase_id': purchase.pk, 'revision': stale,
                          'address': 'Москва, Байкальская улица,', 'text': 'Молоко 930 мл',
                          'catalog_choice': [choice]})
        draft = PurchaseConflict.objects.get(purchase=purchase)
        purchase.refresh_from_db()
        opened_revision = purchase.revision
        post_home(client, 'Тверская 15', 'хлеб 1 уп')
        response = client.post('/', {'intent': 'resolve_conflict', 'purchase_id': purchase.pk,
                                     'revision': opened_revision, 'conflict_id': draft.pk,
                                     'draft_address': 'Байкальская 41к2'}, follow=True)
        self.assertContains(response, 'Байкальская 41к2')
        draft.refresh_from_db()
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text), ('Тверская 15', 'хлеб 1 уп'))
        self.assertEqual((draft.address, draft.text, draft.catalog_choices), ('Байкальская 41к2', 'Молоко 930 мл', [choice]))
        client.post('/', {'intent': 'resolve_conflict', 'purchase_id': purchase.pk,
                          'revision': purchase.revision, 'conflict_id': draft.pk,
                          'draft_address': draft.address})
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text), ('Байкальская 41к2', 'Молоко 930 мл'))
        self.assertEqual(PurchaseOfferChoice.objects.get(line__purchase=purchase, store='lenta').offer_key, 'catalog-milk-930')
        self.assertFalse(PurchaseConflict.objects.filter(pk=draft.pk).exists())

    def test_new_purchase_keeps_previous(self):
        c = Client()
        post_home(c, "Тверская 13", "молоко")
        c.post("/purchases/new/")
        self.assertEqual(Purchase.objects.count(), 2)
        self.assertEqual(c.get("/").context["purchase"].address, "")

    def test_health(self):
        self.assertEqual(Client().get("/healthz").content, b"ok")

    def test_resume_isolated_and_stays_selected_when_edited(self):
        c = Client()
        post_home(c, "Тверская 13", "молоко 2 л\nяйца")
        first = Purchase.objects.get()
        c.post("/purchases/new/")
        post_home(c, "Мира 1", "хлеб")
        page = c.get("/")
        self.assertContains(page, "Недавние списки")
        self.assertContains(page, "Тверская 13")
        self.assertContains(page, "Позиций: 2")
        self.assertEqual(Client().post(f"/purchases/{first.pk}/resume/").status_code, 404)
        self.assertEqual(c.get(f"/purchases/{first.pk}/resume/").status_code, 405)
        c.post(f"/purchases/{first.pk}/resume/")
        self.assertContains(c.get("/"), "молоко 2 л")
        post_home(c, "Тверская 13", "молоко 3 л")
        first.refresh_from_db()
        self.assertEqual(first.text, "молоко 3 л")
        self.assertContains(c.get("/"), "Мира 1")


class MassEditConcurrencyTests(TestCase):
    def test_address_only_change_invalidates_an_older_list_form(self):
        client = Client()
        post_home(client, 'Волхонка 1', 'молоко 1 л')
        purchase = Purchase.objects.get()
        stale_revision = purchase.revision
        post_home(client, 'Волхонка 2', 'молоко 1 л')
        purchase.refresh_from_db()
        self.assertEqual(purchase.revision, stale_revision + 1)

        stale_tab = client.post('/', {
            'purchase_id': str(purchase.pk), 'revision': str(stale_revision),
            'address': 'Волхонка 1', 'text': 'яйца 10 шт',
        }, follow=True)
        self.assertContains(stale_tab, 'Черновик этой вкладки сохранён отдельно')
        self.assertContains(stale_tab, 'Волхонка 1')
        self.assertContains(stale_tab, 'яйца 10 шт')
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text), ('Волхонка 2', 'молоко 1 л'))

    def test_two_tabs_keep_both_drafts_and_require_explicit_resolution(self):
        client = Client()
        post_home(client, 'Садовая 1', 'молоко 1 л')
        first_tab = client.get('/')
        second_tab = client.get('/')
        purchase = Purchase.objects.get()
        self.assertEqual(first_tab.context['purchase'].revision, second_tab.context['purchase'].revision)
        old_fields = {'purchase_id': str(purchase.pk), 'revision': str(purchase.revision)}

        first = client.post('/', {**old_fields, 'address': 'Садовая 2', 'text': 'молоко 2 л'})
        self.assertEqual(first.status_code, 200)
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text, purchase.revision), ('Садовая 2', 'молоко 2 л', 2))

        second = client.post('/', {**old_fields, 'address': 'Садовая 3', 'text': 'яйца 10 шт'}, follow=True)
        self.assertContains(second, 'Черновик этой вкладки сохранён отдельно')
        self.assertContains(second, 'яйца 10 шт')
        self.assertContains(second, 'Садовая 2')
        self.assertContains(second, 'молоко 2 л')

        third = client.post('/', {**old_fields, 'address': 'Садовая 4', 'text': 'хлеб'}, follow=True)
        self.assertContains(third, 'хлеб')
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text, purchase.revision), ('Садовая 2', 'молоко 2 л', 2))
        drafts = list(PurchaseConflict.objects.filter(purchase=purchase))
        self.assertEqual(len(drafts), 2)
        self.assertNotEqual(drafts[0].pk, drafts[1].pk)
        self.assertEqual({draft.address for draft in drafts}, {'Садовая 3', 'Садовая 4'})

        # A current tab can save normally without clearing either conflict.
        post_home(client, 'Садовая 5', 'молоко 5 л')
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text), ('Садовая 5', 'молоко 5 л'))
        self.assertEqual(PurchaseConflict.objects.filter(purchase=purchase).count(), 2)

        # A normal GET still lists both durable, separately stored drafts.
        restored = client.get(f'/?purchase_id={purchase.pk}')
        self.assertContains(restored, 'яйца 10 шт')
        self.assertContains(restored, 'хлеб')
        self.assertContains(restored, 'молоко 5 л')

        # Replacing saved data is explicit and still uses the latest revision.
        draft = drafts[0]
        resolved = client.post('/', {
            'intent': 'resolve_conflict', 'purchase_id': str(purchase.pk),
            'revision': str(purchase.revision), 'conflict_id': str(draft.pk),
        })
        self.assertEqual(resolved.status_code, 302)
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text, purchase.revision), (draft.address, draft.text, 4))
        self.assertFalse(PurchaseConflict.objects.filter(pk=draft.pk).exists())
        self.assertTrue(PurchaseConflict.objects.filter(pk=drafts[1].pk).exists())
        discarded = client.post('/', {
            'intent': 'discard_conflict', 'purchase_id': str(purchase.pk),
            'conflict_id': str(drafts[1].pk),
        })
        self.assertEqual(discarded.status_code, 302)
        self.assertFalse(PurchaseConflict.objects.filter(pk=drafts[1].pk).exists())
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text), (draft.address, draft.text))

    def test_individual_line_edit_invalidates_open_bulk_form(self):
        client = Client()
        post_home(client, 'Мира 1', 'молоко 1 л\nяйца 10 шт')
        purchase = Purchase.objects.get()
        revision = purchase.revision
        first = purchase.lines.first()
        client.post(f'/purchases/{purchase.pk}/lines/{first.pk}/', {
            'snapshot': hashlib.sha256(purchase.text.encode()).hexdigest(),
            'revision': revision, 'line_text': 'молоко 2 л', 'action': 'save',
        })
        purchase.refresh_from_db()
        self.assertEqual(purchase.revision, revision + 1)

        stale = client.post('/', {
            'purchase_id': str(purchase.pk), 'revision': revision,
            'address': 'Мира 9', 'text': 'сохранённый черновик из вкладки',
        }, follow=True)
        self.assertContains(stale, 'сохранённый черновик из вкладки')
        self.assertContains(stale, 'Мира 9')
        self.assertContains(stale, 'сохранённый черновик из вкладки')
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text), ('Мира 1', 'молоко 2 л\nяйца 10 шт'))

    def test_missing_purchase_id_or_revision_cannot_bypass_version_check(self):
        client = Client()
        post_home(client, 'Тверская 13', 'молоко 1 л')
        purchase = Purchase.objects.get()
        original = (purchase.address, purchase.text, purchase.revision)
        missing_revision = client.post('/', {
            'purchase_id': str(purchase.pk), 'address': 'Потерянный адрес', 'text': 'потерянный черновик',
        }, follow=True)
        self.assertContains(missing_revision, 'потерянный черновик')
        self.assertEqual(PurchaseConflict.objects.filter(purchase=purchase).count(), 1)
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text, purchase.revision), original)

        missing_id = client.post('/', {
            'revision': str(purchase.revision), 'address': 'Другой адрес', 'text': 'другой черновик',
        }, follow=True)
        self.assertContains(missing_id, 'другой черновик')
        self.assertEqual(PurchaseConflict.objects.filter(purchase=purchase).count(), 2)
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text, purchase.revision), original)

    def test_conflict_remains_available_when_resolution_itself_goes_stale(self):
        client = Client()
        post_home(client, 'Покровка 1', 'молоко 1 л')
        purchase = Purchase.objects.get()
        stale_revision = purchase.revision
        post_home(client, 'Покровка 2', 'молоко 2 л')
        stale_response = client.post('/', {
            'purchase_id': str(purchase.pk), 'revision': stale_revision,
            'address': 'Покровка 3', 'text': 'яйца 10 шт',
        }, follow=True)
        draft = PurchaseConflict.objects.get(purchase=purchase)
        self.assertContains(stale_response, str(draft.pk))

        purchase.refresh_from_db()
        opened_revision = purchase.revision
        post_home(client, 'Покровка 4', 'молоко 4 л')
        failed_resolution = client.post('/', {
            'intent': 'resolve_conflict', 'purchase_id': str(purchase.pk),
            'revision': opened_revision, 'conflict_id': str(draft.pk),
        }, follow=True)
        self.assertContains(failed_resolution, 'изменилась после создания черновика')
        self.assertContains(failed_resolution, 'яйца 10 шт')
        self.assertContains(failed_resolution, 'Проверьте текущие значения выше перед подтверждением')
        self.assertTrue(PurchaseConflict.objects.filter(pk=draft.pk).exists())
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text), ('Покровка 4', 'молоко 4 л'))

        resolved = client.post('/', {
            'intent': 'resolve_conflict', 'purchase_id': str(purchase.pk),
            'revision': str(purchase.revision), 'conflict_id': str(draft.pk),
        })
        self.assertEqual(resolved.status_code, 302)
        self.assertFalse(PurchaseConflict.objects.filter(pk=draft.pk).exists())
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text), ('Покровка 3', 'яйца 10 шт'))

    def test_conflict_draft_cannot_be_resolved_or_discarded_by_another_owner(self):
        owner_client = Client()
        post_home(owner_client, 'Арбат 1', 'молоко 1 л')
        purchase = Purchase.objects.get()
        old_revision = purchase.revision
        post_home(owner_client, 'Арбат 2', 'молоко 2 л')
        owner_client.post('/', {
            'purchase_id': str(purchase.pk), 'revision': old_revision,
            'address': 'Чужой черновик', 'text': 'яйца 10 шт',
        })
        draft = PurchaseConflict.objects.get(purchase=purchase)

        other_client = Client()
        post_home(other_client, 'Мира 1', 'хлеб')
        own_purchase = Purchase.objects.exclude(pk=purchase.pk).get()
        for action in ('resolve_conflict', 'discard_conflict'):
            response = other_client.post('/', {
                'intent': action, 'purchase_id': str(own_purchase.pk),
                'revision': own_purchase.revision, 'conflict_id': str(draft.pk),
            })
            self.assertEqual(response.status_code, 404)
        self.assertTrue(PurchaseConflict.objects.filter(pk=draft.pk, purchase=purchase).exists())
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text), ('Арбат 2', 'молоко 2 л'))

class DemoTests(TestCase):
    def test_delivery_fee_form_saves_known_zero_and_demo_session_values(self):
        client = Client()
        page = client.get('/demo/')
        left = page.context['basket_reviews'][0]['fees']
        response = client.post('/demo/fees/', {
            'store': 'lenta', 'signature': left['signature'], 'fee': ['0', '0', '0'],
        })
        self.assertEqual(response.status_code, 302)
        self.assertIn('fees_saved=left', response['Location'])
        page = client.get(response['Location'])
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['basket_reviews'][0]['fees']['signature'], left['signature'])
        self.assertTrue(page.context['basket_reviews'][0]['fees']['saved'])
        self.assertContains(page, 'К оплате сейчас')
        self.assertEqual(page.context['basket_reviews'][0]['fees']['values'], ['0', '0', '0'])
        self.assertContains(page, 'id="fee-delivery-left" name="fee"', html=False)
        self.assertContains(page, 'id="fee-charges-left" name="fee"', html=False)
        self.assertContains(page, 'id="fee-minimum-left" name="fee"', html=False)
        self.assertEqual(client.session['delivery_fees:demo:lenta']['fees'], [0, 0, 0])
        self.assertNotIn('delivery_fees:demo:vv', client.session)

    def test_cashback_rate_applies_to_full_payment_without_limit(self):
        client = Client()
        signature = client.get('/demo/').context['basket_reviews'][0]['fees']['signature']
        data = {'store': 'lenta', 'signature': signature, 'fee': ['99', '30', '0'],
                'cashback_card': 'Моя карта', 'cashback_rate': '10'}
        page = client.post('/demo/fees/', data, follow=True)
        fees = page.context['basket_reviews'][0]['fees']
        self.assertEqual(fees['total'], '1369 ₽')
        self.assertEqual(fees['cashback']['return'], '136,90 ₽')
        self.assertEqual(fees['cashback']['net'], '1232,10 ₽')
        self.assertIsNone(page.context['basket_reviews'][1]['fees']['cashback']['return'])
        self.assertContains(page, 'Моя карта')
        self.assertNotContains(page, 'name="cashback_limit"')
        session = client.session
        record = session['delivery_fees:demo:lenta']
        record['cashback']['limit'] = 100
        session['delivery_fees:demo:lenta'] = record
        session.save()
        fees = client.get('/demo/').context['basket_reviews'][0]['fees']
        self.assertEqual(fees['cashback']['return'], '136,90 ₽')
        self.assertTrue(fees['cashback']['estimated'])
        data['cashback_rate'] = '101'
        fees = client.post('/demo/fees/', data, follow=True).context['basket_reviews'][0]['fees']
        self.assertTrue(fees['error'])
        self.assertIsNone(fees['cashback']['return'])

    def test_purchase_delivery_fees_stay_per_store_and_report_minimum_shortage(self):
        client = Client()
        post_home(client, 'Арбат 1', 'молоко 1 л')
        purchase = Purchase.objects.get()
        page = client.get(f'/purchases/{purchase.pk}/comparison/')
        left = page.context['basket_reviews'][0]['fees']
        response = client.post(f'/purchases/{purchase.pk}/comparison/fees/', {
            'store': 'lenta', 'signature': left['signature'], 'revision': purchase.revision,
            'fee': ['99', '49', '200'],
        })
        self.assertEqual(response.status_code, 302)
        page = client.get(response['Location'])
        fees = page.context['basket_reviews'][0]['fees']
        self.assertTrue(fees['saved'])
        self.assertEqual(fees['shortage'], '100 ₽')
        self.assertIsNone(fees['total'])
        self.assertNotIn('delivery_fees:demo:lenta', client.session)

    def test_static_demo_has_native_composition_reviews_for_four_baskets(self):
        page = Client().get('/demo/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '<section class="basket-composition" id="basket-composition"', html=False)
        self.assertContains(page, '<details class="basket-composition-store" name="basket-composition">', count=4, html=False)
        self.assertContains(page, 'id="basket-action-left"', html=False)
        self.assertContains(page, 'id="basket-action-right"', html=False)
        self.assertContains(page, '<strong>Выбрать корзину</strong>', html=False)
        self.assertContains(page, '<strong>Посмотреть корзину</strong>', html=False)
        self.assertContains(page, 'name="basket-composition"', count=4, html=False)
        self.assertContains(page, 'осталось подобрать 1')
        self.assertContains(page, 'href="#basket-action-left" data-composition-return', html=False)
        self.assertContains(page, 'href="#basket-action-right" data-composition-return', html=False)
        self.assertContains(page, 'Лента · 5/5')
        self.assertContains(page, 'ВкусВилл · осталось подобрать 1')
        milk = next(product for product in page.context['basket_reviews'][1]['products'] if product['label'].startswith('молоко'))
        self.assertEqual(len(milk['substitute_options']), 6)
        self.assertContains(page, 'name="offer_key"', html=False)
        self.assertContains(page, 'По известным ценам: <strong>1240 ₽</strong>')
        self.assertContains(page, 'По известным ценам: <strong>970 ₽</strong>')
        self.assertContains(page, 'бананы · 1 кг')
        self.assertContains(page, 'Не найдено')
        self.assertContains(page, 'Вымышленная тестовая марка «Утро»')
        self.assertContains(page, 'Вымышленная тестовая марка «Десяток»')
        self.assertContains(page, 'Фасовка</dt><dd>1 л')
        self.assertContains(page, 'Фасовка</dt><dd>10 шт')
        self.assertContains(page, 'Доставка, сборы и минимум неизвестны.')
        self.assertContains(page, 'только тестовые данные, без покупки и перехода к продавцу')
        self.assertNotContains(page, 'Купить')

    def test_four_store_demo_keeps_independent_choices_and_failure_retries(self):
        client = Client()
        initial = client.get('/demo/')
        summaries = {item['key']: item for item in initial.context['store_summaries']}
        self.assertEqual(list(summaries), ['lenta', 'vv', '5ka', 'perek'])
        row = next(row for row in initial.context['rows'] if row['position'] == 0)
        card = next(card for card in row['cards'] if card['key'] == '5ka')
        candidate = card['options'][0]
        updated = client.post('/demo/offers/choose/', {
            'store': '5ka', 'position': '0', 'offer_key': candidate['key'], 'signature': card['signature'],
        }, follow=True)
        self.assertEqual(updated.status_code, 200)
        row = next(row for row in updated.context['rows'] if row['position'] == 0)
        chosen = next(card for card in row['cards'] if card['key'] == '5ka')
        self.assertEqual(chosen['offer']['cost'], candidate['cost'])
        self.assertEqual(chosen['selected'], candidate['key'])
        self.assertEqual(row['perek']['cost'], 23998)
        client.get('/demo/?failure=lenta')
        failed = client.get('/demo/?failure=perek')
        states = {item['key']: item for item in failed.context['store_summaries']}
        self.assertTrue(states['lenta']['failed'])
        self.assertTrue(states['perek']['failed'])
        self.assertIsNone(states['perek']['sum'])
        self.assertFalse(states['5ka']['failed'])
        self.assertEqual(failed.context['common_count'], 0)
        recovered = client.post('/demo/refresh/', {'store': 'perek'}, follow=True)
        states = {item['key']: item for item in recovered.context['store_summaries']}
        self.assertFalse(states['perek']['failed'])
        self.assertTrue(states['lenta']['failed'])
        row = next(row for row in recovered.context['rows'] if row['position'] == 0)
        chosen = next(card for card in row['cards'] if card['key'] == '5ka')
        undone = client.post('/demo/offers/choose/', {
            'store': '5ka', 'position': '0', 'action': 'undo', 'signature': chosen['signature'],
        }, follow=True)
        self.assertEqual(next(row for row in undone.context['rows'] if row['position'] == 0)['5ka']['cost'], 19998)

    def test_four_store_demo_quantities_recalculate_promotion_and_keep_other_stores(self):
        client = Client()
        page = client.get('/demo/')
        row = next(row for row in page.context['rows'] if row['position'] == 0)
        self.assertEqual(row['quantity_common']['value'], '2')
        page = client.post('/demo/quantity/', {'store': '5ka', 'position': '0', 'step': '1'}, follow=True)
        row = next(row for row in page.context['rows'] if row['position'] == 0)
        self.assertEqual(row['left']['cost'], 24000)
        self.assertEqual(row['5ka']['cost'], 23997)
        self.assertEqual(row['5ka']['quantity_control']['value'], '3')
        self.assertEqual(row['perek']['cost'], 23998)
        page = client.post('/demo/quantity/', {'store': 'all', 'position': '0', 'quantity': '4'}, follow=True)
        row = next(row for row in page.context['rows'] if row['position'] == 0)
        self.assertEqual(row['quantity_common']['value'], '4')
        self.assertEqual(row['left']['cost'], 48000)
        self.assertEqual(row['5ka']['cost'], 31996)
        self.assertEqual(row['perek']['cost'], 47996)
        removed = client.post('/demo/quantity/', {'store': 'perek', 'position': '0', 'step': 'remove'}, follow=True)
        row = next(row for row in removed.context['rows'] if row['position'] == 0)
        self.assertTrue(row['perek']['removed'])
        self.assertEqual(row['5ka']['cost'], 31996)
        restored = client.post('/demo/quantity/', {'store': 'perek', 'position': '0', 'step': 'restore'}, follow=True)
        self.assertEqual(next(row for row in restored.context['rows'] if row['position'] == 0)['perek']['cost'], 47996)
        self.assertEqual(client.post('/demo/quantity/', {'store': 'unknown', 'position': '0', 'step': '1'}).status_code, 400)

    def test_demo_price_basis_matches_the_amount_displayed(self):
        page = self.client.post('/demo/quantity/', {
            'store': 'lenta', 'position': '1', 'step': '1',
        }, follow=True)
        self.assertContains(page, '<small class="offer-price-basis">20 шт · 18 ₽/шт</small>', html=True)
        self.assertNotContains(page, '20 шт · 180 ₽/шт')
        self.assertContains(page, '1,4 кг · 174,99 ₽/кг')

    def test_four_store_demo_weighted_offer_uses_its_own_step_and_price(self):
        client = Client()
        page = client.get('/demo/')
        row = next(row for row in page.context['rows'] if row['position'] == 2)
        self.assertEqual(row['quantity_common']['unit'], 'кг')
        self.assertEqual(row['5ka']['quantity_control']['value'], '1,4')
        self.assertEqual(row['5ka']['cost'], 24499)
        self.assertEqual(row['5ka']['price_unit'], 'кг')
        updated = client.post('/demo/quantity/', {'store': '5ka', 'position': '2', 'step': '1'}, follow=True)
        row = next(row for row in updated.context['rows'] if row['position'] == 2)
        self.assertEqual(row['5ka']['quantity_control']['value'], '2,1')
        self.assertEqual(row['5ka']['cost'], 36748)
        self.assertEqual(row['left']['cost'], 20000)
        self.assertEqual(row['quantity_common']['value'], '1')
        updated = client.post('/demo/quantity/', {'store': 'all', 'position': '2', 'quantity': '2'}, follow=True)
        row = next(row for row in updated.context['rows'] if row['position'] == 2)
        self.assertEqual(row['left']['cost'], 40000)
        self.assertEqual(row['5ka']['quantity_control']['value'], '2,1')
        self.assertEqual(row['quantity_common']['value'], '2')

    def test_selected_but_problematic_complete_basket_invites_review_without_zero_missing_count(self):
        from unittest.mock import patch
        from agregatorik.model import Basket, Need, Offer

        need = Need('яблоки', 1000, 'г')
        short = Basket('Лента', [need], [[Offer(901, 'Яблоки тестовые', 1, 20000, 500, 'г', None)]])
        complete = Basket('ВкусВилл', [need], [[Offer(902, 'Яблоки тестовые', 1, 25000, 1000, 'г', None)]])
        with patch('storefront.demo_views.example', return_value=([need], short, complete)):
            page = Client().get('/demo/')

        self.assertEqual(page.context['basket_reviews'][0]['remaining'], 0)
        self.assertTrue(page.context['basket_reviews'][0]['has_issues'])
        self.assertContains(page, '<strong>Посмотреть состав</strong>', html=False)
        self.assertNotContains(page, 'осталось подобрать 0')
        self.assertContains(page, 'Недостаточное количество для запроса')

    def test_demo_banana_choice_stays_unmodified_until_explicit_confirmation(self):
        client = Client()
        initial = client.get('/demo/')
        self.assertEqual(initial.context['lenta']['sum'], '1240 ₽')
        self.assertEqual(initial.context['vv']['sum'], '970 ₽')
        self.assertEqual(initial.context['lenta']['selected'], 5)
        self.assertEqual(initial.context['vv']['selected'], 4)
        self.assertEqual(initial.context['common_count'], 4)
        self.assertContains(initial, 'Заменить на аналог', count=40)
        self.assertContains(initial, 'price-change-down')
        self.assertContains(initial, '↓ 60 ₽')
        self.assertContains(initial, 'на 60 ₽ дешевле')
        self.assertContains(initial, 'data-store="vv" data-position="2"', count=2)

        picker = client.get('/demo/?choose=bananas#product-3')
        self.assertEqual(picker.context['lenta']['sum'], '1240 ₽')
        self.assertEqual(picker.context['vv']['sum'], '970 ₽')
        self.assertEqual(picker.context['unresolved_count'], 1)
        banana = next(row for row in picker.context['rows'] if row['position'] == 2)
        self.assertEqual(len(banana['right_demo_substitute_options']), 6)
        self.assertTrue(banana['right_demo_substitute_open'])
        self.assertFalse(banana['left_demo_substitute_open'])
        self.assertContains(picker, '<details class="substitute-entry" data-demo-substitute data-store="vv" data-position="2" open>', count=2, html=False)
        self.assertContains(picker, 'Бананы «Южные»')
        self.assertContains(picker, 'Бананы «Солнечные»')
        self.assertContains(picker, '1 кг')
        self.assertContains(picker, '245 ₽')
        self.assertContains(picker, '275 ₽')
        self.assertContains(picker, 'Подтвердить замену')

    def test_demo_banana_cancel_returns_to_original_row_and_basket(self):
        client = Client()
        picker = client.get('/demo/?choose=bananas#product-3')
        self.assertContains(picker, 'data-demo-substitute', html=False)
        cancelled = client.get('/demo/#product-3')
        self.assertEqual(cancelled.context['lenta']['sum'], '1240 ₽')
        self.assertEqual(cancelled.context['vv']['sum'], '970 ₽')
        self.assertEqual(cancelled.context['unresolved_count'], 1)
        self.assertContains(cancelled, 'Не найдено')
        self.assertNotContains(cancelled, 'checked')
        self.assertFalse(client.session.get('demo_banana_choice'))

    def test_demo_substitutions_keep_multiple_choices_and_invalidate_only_the_changed_store_fees(self):
        client = Client()
        initial = client.get('/demo/')
        left_sig = initial.context['basket_reviews'][0]['fees']['signature']
        right_sig = initial.context['basket_reviews'][1]['fees']['signature']
        client.post('/demo/fees/', {'store': 'lenta', 'signature': left_sig, 'fee': ['0', '0', '0']})
        client.post('/demo/fees/', {'store': 'vv', 'signature': right_sig, 'fee': ['0', '0', '0']})
        page = client.get('/demo/')
        left_sig = page.context['basket_reviews'][0]['fees']['signature']
        first_row = next(row for row in page.context['rows'] if row['position'] == 0)
        left_offer = first_row['left_demo_substitute_options'][1]
        response = client.post('/demo/offers/choose/', {
            'store': 'lenta', 'position': '0', 'offer_key': left_offer['key'], 'signature': left_sig,
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response['Location'].endswith('?offer_selected=0&offer_store=lenta#product-1'))
        page = client.get(response['Location'].split('#', 1)[0])
        self.assertEqual(page.context['lenta']['sum'], '1220 ₽')
        self.assertTrue(page.context['basket_reviews'][0]['fees']['stale'])
        self.assertTrue(page.context['basket_reviews'][1]['fees']['saved'])
        left_sig = page.context['basket_reviews'][0]['fees']['signature']
        second_row = next(row for row in page.context['rows'] if row['position'] == 1)
        second = second_row['left_demo_substitute_options'][0]
        client.post('/demo/offers/choose/', {
            'store': 'lenta', 'position': '1', 'offer_key': second['key'], 'signature': left_sig,
        })
        page = client.get('/demo/')
        self.assertEqual(page.context['lenta']['sum'], '1290 ₽')
        self.assertEqual(len(client.session['demo_offer_choices']['lenta']), 2)
        right_sig = page.context['basket_reviews'][1]['fees']['signature']
        banana_response = client.post('/demo/offers/choose/', {
            'store': 'vv', 'position': '2', 'offer_key': 'banana-a', 'signature': right_sig,
        })
        self.assertEqual(banana_response.status_code, 302)
        page = client.get('/demo/')
        self.assertEqual(page.context['vv']['sum'], '1215 ₽')
        self.assertEqual(page.context['lenta']['sum'], '1290 ₽')
        self.assertTrue(page.context['basket_reviews'][1]['fees']['stale'])
        undo = client.post('/demo/offers/choose/', {
            'action': 'undo', 'store': 'vv', 'position': '2',
            'signature': page.context['basket_reviews'][1]['fees']['signature'],
        })
        self.assertEqual(undo.status_code, 302)
        self.assertNotIn('demo_banana_choice', client.session)
        page = client.get('/demo/')
        self.assertEqual(page.context['vv']['sum'], '970 ₽')
        self.assertEqual(page.context['lenta']['sum'], '1290 ₽')
        self.assertEqual(len(client.session['demo_offer_choices']['lenta']), 2)
        self.assertEqual(Purchase.objects.count(), 0)

    def test_demo_substitute_cost_and_savings_use_current_quantity(self):
        from storefront.demo_comparison import apply_demo_offer_choices, test_substitute_options
        from storefront.demo import test_substitute as _test_substitute
        from storefront.demo import example
        needs, lenta, vv = example()
        selected = _test_substitute(needs[0], "test-sub-0", 0, "vv")
        self.assertEqual(selected["cost"], 18000)
        choices = apply_demo_offer_choices(vv, needs, "vv", {"vv": {"0": "test-sub-0"}})
        scaled = choices.choices[0][0]
        self.assertEqual((scaled.count, scaled.cost), (1, 18000))
        self.assertEqual(test_substitute_options(needs[0], 0, current_cost=20000)[0]["price_difference"], "20 ₽")

    def test_demo_legacy_banana_choice_migrates_without_changing_fee_signature(self):
        from storefront.demo import example
        from storefront.services.fees import _fee_signature
        client = Client()
        session = client.session
        session['demo_banana_choice'] = 'banana-b'
        session.save()
        page = client.get('/demo/')
        self.assertEqual(page.context['vv']['sum'], '1245 ₽')
        needs, _, _ = example()
        expected = _fee_signature('Демонстрационный адрес', ';'.join(need.label() for need in needs), {'demo': 'banana-b'})
        self.assertEqual(page.context['basket_reviews'][1]['fees']['signature'], expected)

    def test_demo_lenta_banana_offer_price_matches_the_applied_choice(self):
        client = Client()
        page = client.get('/demo/')
        banana = next(row for row in page.context['rows'] if row['position'] == 2)
        candidate = banana['left_demo_substitute_options'][0]
        response = client.post('/demo/offers/choose/', {
            'store': 'lenta', 'position': '2', 'offer_key': candidate['key'],
            'signature': page.context['basket_reviews'][0]['fees']['signature'],
        })
        self.assertEqual(response.status_code, 302)
        page = client.get(response['Location'].split('#', 1)[0])
        applied = next(row for row in page.context['rows'] if row['position'] == 2)
        self.assertEqual(applied['left']['price'], candidate['price'])
        self.assertEqual(applied['left']['name'], candidate['name'])

    def test_demo_banana_confirmation_rejects_unknown_candidate(self):
        client = Client()
        client.get('/demo/?choose=bananas#product-3')
        response = client.post('/demo/bananas/choose/', {'offer_key': 'real-product-url'})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(client.session.get('demo_banana_choice'))
        self.assertEqual(Purchase.objects.count(), 0)

    def test_saved_purchase_composition_uses_its_test_baskets(self):
        client = Client()
        post_home(client, 'Тверская 13', 'молоко 1 л\nхлеб пшеничный 1 уп', 'compare')
        purchase = Purchase.objects.get(owner=client.session['site_owner'])
        page = client.get(f'/purchases/{purchase.pk}/comparison/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '<section class="basket-composition" id="basket-composition"', html=False)
        self.assertContains(page, 'id="basket-action-left"', html=False)
        self.assertContains(page, 'id="basket-action-right"', html=False)
        self.assertContains(page, 'Лента · 2/2 подобрано')
        self.assertContains(page, 'ВкусВилл · осталось подобрать 1')
        milk = next(product for product in page.context['basket_reviews'][1]['products'] if product['label'].startswith('молоко'))
        self.assertEqual(len(milk['substitute_options']), 6)
        self.assertContains(page, 'price-change-up')
        self.assertContains(page, '↑ 80 ₽')
        self.assertContains(page, 'на 80 ₽ дороже')
        vv_line_id = purchase.lines.last().pk
        vv_cell = page.content.decode().split(f'headers="product-{vv_line_id} store-vv"', 1)[1].split('</td>', 1)[0]
        self.assertEqual(vv_cell.count('name="offer_key"'), 6)
        self.assertContains(page, '<strong>Выбрать корзину</strong>', html=False)
        self.assertContains(page, '<strong>Посмотреть корзину</strong>', html=False)
        self.assertContains(page, 'href="#basket-action-left" data-composition-return', html=False)
        self.assertContains(page, 'href="#basket-action-right" data-composition-return', html=False)
        self.assertContains(page, 'Тестовая позиция')
        self.assertContains(page, 'хлеб пшеничный · 1 уп')
        self.assertContains(page, 'Марка</dt><dd>Не указана в тестовых данных')
        self.assertContains(page, 'Фасовка</dt><dd>Не указана в тестовых данных')
        self.assertNotContains(page, 'Вымышленная тестовая марка')
        self.assertContains(page, 'Не найдено')
        self.assertContains(page, 'Доставка, сборы и минимум неизвестны.')
        self.assertNotContains(page, 'Купить')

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
        with patch('storefront.demo_views.example', return_value=(needs, left, right)):
            page = self.client.get('/demo/')
        rows = {row['id']: row['left'] for row in page.context['rows']}
        self.assertEqual(rows[1]['actual'], '2 л')
        self.assertEqual(rows[1]['rate'], '120 ₽/л')
        self.assertEqual(rows[1]['difference'], 'Количество совпадает с запросом')
        self.assertEqual(rows[1]['price'], '240 ₽')
        self.assertIsNone(rows[2]['rate'], 'упаковки нельзя автоматически считать поштучно')
        self.assertEqual(rows[3]['difference'], 'На 200 г меньше запроса')
        self.assertEqual(rows[4]['difference'], 'На 4 шт больше запроса')
        self.assertContains(page, 'class="offer-card"')
        self.assertContains(page, 'Марка')
        self.assertContains(page, 'Не указана в тестовых данных')
        self.assertContains(page, 'Сумма позиции</dt><dd>240 ₽')
        self.assertNotContains(page, 'Фактическое количество')
        self.assertNotContains(page, 'Удельная цена')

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
        with patch('storefront.demo_views.example', return_value=(needs, left, right)):
            page = self.client.get('/demo/')
        rows = {row['id']: row['left'] for row in page.context['rows']}
        self.assertTrue(rows[1]['amount_unknown'])
        self.assertIsNone(rows[1]['rate'])
        self.assertIsNone(rows[1]['difference'])
        self.assertTrue(rows[2]['amount_unknown'])
        self.assertIsNone(rows[2]['rate'])
        self.assertIsNone(rows[2]['difference'])
        self.assertContains(page, 'Количество нельзя сопоставить с запросом')
        self.assertNotContains(page, 'Фактическое количество')
        self.assertNotContains(page, 'Удельная цена')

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
        with patch('storefront.demo_views.example', return_value=(needs, left, right)):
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
        left = Basket('Лента', needs, [[Offer(9002, 'Бананы весовые', .75, 15000,
                                               750, 'г', None, weighted=True)]])
        right = Basket('ВкусВилл', needs, [[]])
        with patch('storefront.demo_views.example', return_value=(needs, left, right)):
            page = self.client.get('/demo/')
        offer = page.context['rows'][0]['left']
        self.assertIsNone(offer['sale_count'])
        self.assertEqual(offer['actual'], '750 г')
        self.assertEqual(offer['rate'], '200 ₽/кг')
        self.assertContains(page, 'Фасовка</dt><dd>Не указана в тестовых данных')
        self.assertNotContains(page, 'Фактическое количество')
        self.assertNotContains(page, 'Удельная цена')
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
        with patch('storefront.demo_views.example', return_value=(needs, left, right)):
            page = self.client.get('/demo/')
        self.assertContains(page, 'Цена не подтверждена')
        self.assertContains(page, 'Недостаточно товара')
        self.assertContains(page, 'Не удалось проверить предложение')
        self.assertEqual(page.context['vv']['sum'], None)
        self.assertContains(page, 'неполная проверка')
        self.assertEqual(page.context['unresolved_count'], 3)

    def test_full_store_failure_is_explicit_and_other_store_stays_visible(self):
        from unittest.mock import patch
        from agregatorik.model import Basket, Need, Offer
        needs = [Need('молоко', 1, 'уп'), Need('хлеб', 1, 'уп')]
        failed = Basket('Лента', needs, [[], []], errors={0: 'timeout', 1: 'unavailable'})
        healthy = Basket('ВкусВилл', needs, [[Offer(11, 'Товар 1', 1, 15000, 1, 'уп', None)],
                                               [Offer(12, 'Товар 2', 1, 23000, 1, 'уп', None)]])
        with patch('storefront.demo_views.example', return_value=(needs, failed, healthy)):
            page = self.client.get('/demo/')
        self.assertTrue(page.context['lenta']['failed'])
        self.assertIsNone(page.context['lenta']['sum'])
        self.assertEqual(page.context['vv']['sum'], '380 ₽')
        self.assertContains(page, 'Не удалось проверить')
        self.assertContains(page, '380 ₽')
        lenta_header = page.content.decode().split('id="store-lenta"', 1)[1].split('</th>', 1)[0]
        self.assertEqual(lenta_header.count('Не удалось проверить'), 1)
        self.assertIn('Сумма неизвестна', lenta_header)
        self.assertNotIn('0 ₽', lenta_header)
        self.assertNotIn('Победитель', page.content.decode())

    def test_partial_store_failure_is_distinct_from_missing_and_keeps_other_prices(self):
        from unittest.mock import patch
        from agregatorik.model import Basket, Need, Offer
        needs = [Need('молоко', 1, 'уп'), Need('хлеб', 1, 'уп'), Need('яйца', 1, 'уп')]
        left = Basket('Лента', needs, [[Offer(1, 'Молоко', 1, 12000, 1, 'уп', None)], [], []])
        right = Basket('ВкусВилл', needs, [[], [], []], errors={1: 'HTTP 429'})
        with patch('storefront.demo_views.example', return_value=(needs, left, right)):
            page = self.client.get('/demo/')
        self.assertIn('неполная проверка', page.context['vv']['coverage_label'])
        self.assertEqual(page.context['lenta']['sum'], '120 ₽')
        self.assertContains(page, 'Не удалось проверить предложение')
        self.assertContains(page, 'Не найдено')
        self.assertContains(page, 'неполная проверка')
        self.assertContains(page, '120 ₽')
        vv_header = page.content.decode().split('id="store-vv"', 1)[1].split('</th>', 1)[0]
        self.assertEqual(vv_header.count('неполная проверка'), 1)

    def test_empty_result_without_failure_and_zero_price_are_not_collapsed(self):
        from unittest.mock import patch
        from agregatorik.model import Basket, Need, Offer
        needs = [Need('молоко', 1, 'уп'), Need('хлеб', 1, 'уп')]
        empty = Basket('Лента', needs, [[], []])
        zero = Basket('ВкусВилл', needs, [[Offer(11, 'Бесплатный тестовый товар', 1, 0, 1, 'уп', None)], []])
        with patch('storefront.demo_views.example', return_value=(needs, empty, zero)):
            page = self.client.get('/demo/')
        self.assertEqual(page.context['lenta']['sum_label'], 'Товары не найдены')
        self.assertFalse(page.context['lenta']['failed'])
        self.assertIsNone(page.context['lenta']['sum'])
        self.assertEqual(page.context['vv']['sum'], '0 ₽')
        self.assertContains(page, 'Товары не найдены')
        self.assertContains(page, '0 ₽')
        vv_header = page.content.decode().split('id="store-vv"', 1)[1].split('</th>', 1)[0]
        self.assertEqual(vv_header.count('0 ₽'), 1)
        self.assertNotContains(page, 'Не удалось проверить')

class LineEditingTests(TestCase):
    def setUp(self):
        post_home(self.client, 'Тверская 13', 'молоко 1 л\nмолоко 2 л')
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
        self.client.post(self.url(self.second), {'snapshot': snapshot, 'revision': self.purchase.revision, 'line_text': 'молоко 3 л', 'action': 'save'})
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 1 л\nмолоко 3 л')
        self.second.refresh_from_db()
        self.assertEqual(self.second.text, 'молоко 3 л')
        self.assertEqual(self.purchase.lines.first().pk, self.first.pk)
        self.client.post(self.url(self.first), {'snapshot': self.snapshot(), 'revision': self.purchase.revision, 'line_text': self.first.text, 'action': 'delete'})
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 3 л')
        self.assertEqual(self.purchase.lines.get().pk, self.second.pk)

    def test_editing_one_line_drops_only_its_offer_choices(self):
        first_choice = PurchaseOfferChoice.objects.create(
            line=self.first, store="lv-vv", offer_key="live-1", revision=self.purchase.revision,
        )
        PurchaseOfferChoice.objects.create(
            line=self.second, store="lv-vv", offer_key="live-2", revision=self.purchase.revision,
        )
        self.client.post(self.url(self.second), {
            "snapshot": self.snapshot(), "revision": self.purchase.revision,
            "line_text": "сок 2 л", "action": "save",
        })
        self.assertFalse(PurchaseOfferChoice.objects.filter(line=self.second).exists())
        self.assertTrue(PurchaseOfferChoice.objects.filter(pk=first_choice.pk).exists())

    def test_comparison_edits_uuid_line_and_returns_to_same_comparison_anchor(self):
        comparison_url = f'/purchases/{self.purchase.pk}/comparison/'
        page = post_home(self.client, 'Тверская 13', 'молоко 1 л\nмолоко 2 л', 'compare', follow=True)
        self.assertEqual(page.request['PATH_INFO'], comparison_url)
        page = self.client.get(comparison_url)
        self.assertNotContains(page, 'Тестовое сравнение обновлено после изменения списка')
        self.assertContains(page, f'?edit_line={self.first.pk}#edit-{self.first.pk}')
        self.assertContains(page, f'?edit_line={self.second.pk}#edit-{self.second.pk}')
        self.assertContains(page, f'headers="product-{self.first.pk} store-vv"')
        snapshot = self.snapshot()
        revision = self.purchase.revision
        response = self.client.post(self.url(self.second), {
            'snapshot': snapshot, 'revision': revision, 'line_text': 'молоко 3 л', 'action': 'save',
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
        self.assertContains(result, f'id="product-{self.second.pk}" tabindex="-1" aria-describedby="store-lenta store-vv comparison-cost-scope"', html=False)
        replay = self.client.get(response['Location'])
        self.assertNotContains(replay, 'Тестовое сравнение обновлено после изменения списка')
        self.purchase.refresh_from_db()
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 1 л\nмолоко 3 л')
        self.assertEqual(self.first.text, 'молоко 1 л')
        self.assertEqual(self.second.text, 'молоко 3 л')
        open_redirect = self.client.post(self.url(self.second), {
            'snapshot': self.snapshot(), 'revision': self.purchase.revision, 'line_text': 'молоко 3 л', 'action': 'save',
            'return_to': 'https://example.invalid/',
        })
        self.assertEqual(open_redirect['Location'], '/')

    def test_comparison_edit_error_and_stale_version_keep_the_draft(self):
        comparison_url = f'/purchases/{self.purchase.pk}/comparison/'
        page = self.client.get(comparison_url + f'?edit_line={self.second.pk}#edit-{self.second.pk}')
        self.assertContains(page, 'value="молоко 2 л"')
        snapshot = self.snapshot()
        revision = self.purchase.revision
        invalid = self.client.post(self.url(self.second), {
            'snapshot': snapshot, 'revision': revision, 'line_text': '123', 'action': 'save', 'return_to': 'comparison',
        }, follow=True)
        self.assertContains(invalid, 'Проверьте название')
        self.assertContains(invalid, 'value="123"')
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 1 л\nмолоко 2 л')

        stale = self.snapshot()
        stale_revision = self.purchase.revision
        post_home(self.client, 'Тверская 13', 'молоко 4 л\nмолоко 2 л')
        response = self.client.post(self.url(self.second), {
            'snapshot': stale, 'revision': stale_revision, 'line_text': 'молоко 5 л', 'action': 'save', 'return_to': 'comparison',
        }, follow=True)
        self.assertContains(response, 'изменился в другой вкладке')
        self.assertContains(response, 'value="молоко 5 л"')
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 4 л\nмолоко 2 л')

    def test_comparison_opens_substitutes_only_for_matching_saved_rows(self):
        url = f'/purchases/{self.purchase.pk}/comparison/'
        query = {"substitute": str(self.second.pk), "store": "vv"}
        page = self.client.get(url, query)
        self.assertEqual((page.context["substitute_store"], page.context["substitute_line"]), ("vv", str(self.second.pk)))

        bad_store = self.client.get(url, {**query, "store": "unknown"})
        self.assertEqual((bad_store.context["substitute_store"], bad_store.context["substitute_line"]), ("", ""))

        self.first.text = "молоко 4 л"
        self.first.save(update_fields=["text"])
        outdated = self.client.get(url, {**query, "edit_line": str(self.second.pk)})
        self.assertFalse(outdated.context["edit_available"])
        self.assertEqual((outdated.context["substitute_store"], outdated.context["substitute_line"]), ("", ""))
        self.assertEqual(outdated.context["line_feedback"]["error"], "Строка не совпала с текущим списком. Обновите список перед правкой.")

    def test_comparison_is_owner_scoped_and_demo_has_no_edit_actions(self):
        url = f'/purchases/{self.purchase.pk}/comparison/'
        self.assertEqual(self.client.get(url + '?edit_line=not-a-uuid').status_code, 404)
        another_purchase = Purchase.objects.create(owner=self.purchase.owner)
        another_line = another_purchase.lines.create(text=self.first.text, position=0)
        self.assertEqual(self.client.get(f'{url}?edit_line={another_line.pk}').status_code, 404)
        self.assertEqual(Client().get(url).status_code, 404)
        self.assertEqual(Client().get(f'{url}?edit_line={self.first.pk}').status_code, 404)
        page = self.client.get('/demo/')
        self.assertNotContains(page, 'Изменить запрос')
        self.assertEqual(Client().get(url + '?edit_line=not-a-uuid').status_code, 404)
        owned_page = self.client.get(url + '?updated=1')
        self.assertEqual(owned_page.context['updated_line'], '')
        self.assertNotContains(owned_page, 'Тестовое сравнение обновлено после изменения списка')

    def test_error_preserves_input_and_others(self):
        response = self.client.post(self.url(self.first), {'snapshot': self.snapshot(), 'revision': self.purchase.revision, 'line_text': '123', 'action': 'save'}, follow=True)
        self.assertContains(response, 'Проверьте название')
        self.assertContains(response, 'value="123"')
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 1 л\nмолоко 2 л')

    def test_stale_and_foreign_session_cannot_change(self):
        stale = self.snapshot()
        stale_revision = self.purchase.revision
        self.client.post(self.url(self.first), {'snapshot': stale, 'revision': stale_revision, 'line_text': 'молоко 4 л', 'action': 'save'})
        response = self.client.post(self.url(self.second), {'snapshot': stale, 'revision': stale_revision, 'line_text': 'молоко 5 л', 'action': 'save'}, follow=True)
        self.assertContains(response, 'изменился в другой вкладке')
        self.assertEqual(Client().post(self.url(self.second), {'snapshot': stale, 'revision': stale_revision, 'line_text': 'молоко 5 л', 'action': 'save'}).status_code, 404)
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 4 л\nмолоко 2 л')

    def test_bulk_edit_keeps_unchanged_id(self):
        post_home(self.client, 'Тверская 13', 'хлеб\nмолоко 1 л\nмолоко 2 л')
        lines = list(self.purchase.lines.all())
        self.assertEqual([x.pk for x in lines[1:]], [self.first.pk, self.second.pk])

class TestComparisonTests(TestCase):
    def test_compare_saved_form_targets_the_displayed_purchase(self):
        client = Client()
        post_home(client, 'Тверская 13', 'молоко 1 л')
        first = Purchase.objects.get()
        client.post('/purchases/new/')
        post_home(client, 'Мира 1', 'хлеб')
        second = Purchase.objects.exclude(pk=first.pk).get()
        self.assertEqual(client.session['site_purchase'], second.pk)

        page = client.get(f'/?purchase_id={first.pk}')
        self.assertContains(page, f'name="purchase_id" value="{first.pk}"')
        self.assertEqual(client.session['site_purchase'], second.pk, 'GET preview must not switch session selection')
        compared = client.post('/compare-test/', {'purchase_id': first.pk}, follow=True)
        self.assertEqual(compared.context['purchase'].pk, first.pk)
        self.assertContains(compared, 'молоко · 1 л')
        self.assertNotContains(compared, 'хлеб · 1 уп')
        self.assertEqual(Client().post('/compare-test/', {'purchase_id': first.pk}).status_code, 404)

    def test_invalid_conflict_draft_remains_saved_and_its_parse_error_is_shown(self):
        client = Client()
        post_home(client, 'Тверская 13', 'молоко 1 л')
        purchase = Purchase.objects.get()
        stale_revision = purchase.revision
        post_home(client, 'Тверская 14', 'молоко 2 л')
        client.post('/', {
            'purchase_id': str(purchase.pk), 'revision': stale_revision,
            'address': 'Тверская 15', 'text': '123',
        })
        draft = PurchaseConflict.objects.get(purchase=purchase)
        purchase.refresh_from_db()
        response = client.post('/', {
            'intent': 'resolve_conflict', 'purchase_id': str(purchase.pk),
            'revision': purchase.revision, 'conflict_id': str(draft.pk),
        }, follow=True)
        self.assertContains(response, 'Проверьте название')
        self.assertContains(response, 'value="Тверская 15"')
        self.assertContains(response, '>123</textarea>')
        purchase.refresh_from_db()
        self.assertEqual((purchase.address, purchase.text), ('Тверская 15', '123'))
        self.assertFalse(PurchaseConflict.objects.filter(pk=draft.pk).exists())

    def test_compares_saved_list_without_changing_it(self):
        c = Client()
        post_home(c, 'Тверская 13', 'молоко 2 л\nяйца 10 шт')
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
        post_home(c, 'Тверская 13', '123')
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
        post_home(self.client, 'Тверская 13', 'бананы 1 кг')
        page = self.client.post('/compare-test/', follow=True)
        self.assertEqual(page.context['common_count'], 0)
        self.assertIsNone(page.context['common_lenta'])
        self.assertContains(page, 'Общих позиций с известными ценами нет')

    def test_quantity_short_position_is_excluded_from_common_totals(self):
        from agregatorik.model import Basket, Offer, parse
        from agregatorik.stores import LENTA, VV
        from unittest.mock import patch

        needs = parse('Яйца 10 шт\nмолоко 2 л')
        egg_left = Offer(1, 'Яйца 10 шт', 1, 15000, 10, 'шт', None)
        milk_left = Offer(2, 'Молоко 1 л', 1, 10000, 1000, 'мл', None)
        egg_right = Offer(3, 'Яйца 10 шт', 1, 12000, 10, 'шт', None)
        milk_right = Offer(4, 'Молоко 1 л', 2, 20000, 2000, 'мл', None)
        lenta = Basket(LENTA, needs, [[egg_left], [milk_left]])
        vv = Basket(VV, needs, [[egg_right], [milk_right]])
        post_home(self.client, 'Тверская 13', 'Яйца 10 шт\nмолоко 2 л', 'compare', follow=True)
        purchase = Purchase.objects.get()
        with patch('storefront.saved_comparison.for_list', return_value=(needs, lenta, vv)):
            page = self.client.get(f'/purchases/{purchase.pk}/comparison/')
        short = next(row for row in page.context['rows'] if row['position'] == 1)
        self.assertTrue(short['left']['quantity_issue'])
        self.assertEqual(page.context['common_count'], 1)
        self.assertEqual(page.context['common_lenta'], '150 ₽')
        self.assertEqual(page.context['common_vv'], '120 ₽')


class MainComparisonTests(TestCase):
    def test_compare_from_unsaved_list_saves_then_compares(self):
        page = post_home(self.client, 'Тверская 13', 'молоко 2 л\nяйца 10 шт', 'compare', follow=True)
        self.assertContains(page, 'Живое сравнение')
        self.assertContains(page, '>Тестовое сравнение</a>')
        self.assertContains(page, 'молоко')
        self.assertEqual(Purchase.objects.get().text, 'молоко 2 л\nяйца 10 шт')

    def test_main_page_example_and_navigation(self):
        page = self.client.get('/')
        self.assertContains(page, 'Пример сравнения')
        self.assertContains(page, 'Цены вымышлены')
        self.assertContains(page, 'Недавние списки')
        self.assertContains(page, 'Сравнить цены')


class ComparisonRefreshTests(TestCase):
    def setUp(self):
        self.client = Client()
        post_home(self.client, 'Тверская 13', 'молоко 1 л')
        self.purchase = Purchase.objects.get()
        self.url = f'/purchases/{self.purchase.pk}/comparison/refresh/'

    def test_refresh_is_owner_and_revision_scoped_and_restores_filter(self):
        page = self.client.get(f'/purchases/{self.purchase.pk}/comparison/')
        self.assertContains(page, 'Обновить тестовое сравнение')
        self.assertContains(page, 'comparison.js')
        self.assertContains(page, f'data-comparison-url="/purchases/{self.purchase.pk}/comparison/"')
        response = self.client.post(self.url, {'revision': self.purchase.revision, 'issues_only': '1'})
        self.assertEqual(response.status_code, 302)
        refreshed = self.client.get(response['Location'])
        self.assertEqual(refreshed.status_code, 200)
        self.assertTrue(refreshed.context['issues_only'])
        self.assertTrue(refreshed.context['restore_focus'])
        self.assertContains(refreshed, 'id="issues-filter" aria-pressed="true" aria-controls="comparison-products" aria-describedby="store-lenta store-vv comparison-cost-scope"', html=False)
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.revision, 1, 'refresh must not mutate the purchase')
        self.assertEqual(self.purchase.text, 'молоко 1 л')
        self.assertEqual(Client().post(self.url, {'revision': 1}).status_code, 404)

    def test_stale_refresh_is_rejected(self):
        stale = self.purchase.revision
        post_home(self.client, 'Тверская 14', 'молоко 2 л')
        response = self.client.post(self.url, {'revision': stale})
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, 'изменился', status_code=409)

    def test_open_comparison_validates_refresh_revision_before_redirecting_for_invalid_input(self):
        url = f'/purchases/{self.purchase.pk}/comparison/'
        Purchase.objects.filter(pk=self.purchase.pk).update(address=" ")
        self.assertEqual(self.client.get(url, {"refresh_revision": "invalid"}).status_code, 400)
        stale = self.client.get(url, {"refresh_revision": self.purchase.revision - 1})
        self.assertContains(stale, "Список изменился. Откройте актуальную покупку и сравните её снова.", status_code=409)

        missing_address = self.client.get(url, follow=True)
        self.assertEqual(missing_address.redirect_chain, [("/", 302)])
        self.assertContains(missing_address, "Сначала сохраните адрес.")

        Purchase.objects.filter(pk=self.purchase.pk).update(address="Тверская, 13", text="123")
        invalid_list = self.client.get(url, follow=True)
        self.assertEqual(invalid_list.redirect_chain, [("/", 302)])
        self.assertContains(invalid_list, "Проверьте сохранённый список: в нём есть ошибка.")

    def test_refresh_form_enforces_csrf(self):
        from re import search
        client = self.client
        client.handler.enforce_csrf_checks = True
        page = client.get(f'/purchases/{self.purchase.pk}/comparison/')
        self.assertEqual(page.status_code, 200)
        match = search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content)
        self.assertIsNotNone(match)
        token = match.group(1).decode()
        self.assertEqual(client.post(self.url, {'revision': self.purchase.revision}).status_code, 403)
        accepted = client.post(self.url, {'revision': self.purchase.revision, 'csrfmiddlewaretoken': token})
        self.assertEqual(accepted.status_code, 302)

    def test_open_line_edit_hides_refresh_and_offers_explicit_cancel(self):
        line = self.purchase.lines.get(position=0)
        page = self.client.get(f'/purchases/{self.purchase.pk}/comparison/?edit_line={line.pk}#edit-{line.pk}')
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'class="refresh-comparison"')
        self.assertContains(page, 'Сначала сохраните правку или отмените её')
        self.assertContains(page, 'Отменить редактирование')
        self.assertContains(page, f'href="/purchases/{self.purchase.pk}/comparison/"')

    def test_comparison_timestamp_uses_moscow_time_and_refresh_gets_a_new_time(self):
        from datetime import datetime, timezone as datetime_timezone
        from unittest.mock import patch

        initial = datetime.now(datetime_timezone.utc).replace(hour=12, minute=0, second=1, microsecond=0)
        regenerated = initial.replace(minute=7, second=8)
        date_label = initial.strftime("%d.%m.%Y")
        with patch('storefront.comparison_presentation.timezone.now', return_value=initial):
            page = self.client.get(f'/purchases/{self.purchase.pk}/comparison/')
        self.assertContains(page, f'Тестовое сравнение сформировано {date_label}, 15:00:01 (МСК).')

        response = self.client.post(self.url, {'revision': self.purchase.revision})
        self.assertEqual(response.status_code, 302)
        with patch('storefront.comparison_presentation.timezone.now', return_value=regenerated):
            refreshed = self.client.get(response['Location'])
        self.assertContains(refreshed, f'Тестовое сравнение сформировано {date_label}, 15:07:08 (МСК).')
        self.assertNotContains(refreshed, '15:00:01 (МСК)')

    def test_static_demo_does_not_claim_a_generation_time(self):
        page = self.client.get('/demo/')
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'Тестовое сравнение сформировано')

    def test_refresh_preserves_an_explicit_test_offer_selection(self):
        from storefront.models import PurchaseOfferChoice
        client = Client()
        post_home(client, 'Тверская 13', 'молоко 1 л\nяйца 10 шт\nбананы 1 кг\nтворог 2 уп\nхлеб 1 уп')
        purchase = Purchase.objects.get(pk=client.session['site_purchase'])
        line = purchase.lines.get(position=4)
        chosen = client.post(f'/purchases/{purchase.pk}/offers/choose/', {
            'line_id': str(line.pk), 'store': 'vv', 'offer_key': 'test-bread', 'revision': purchase.revision,
        })
        self.assertEqual(chosen.status_code, 302)
        purchase.refresh_from_db()
        choice = PurchaseOfferChoice.objects.get(line=line, store='vv')
        revision = purchase.revision
        response = client.post(f'/purchases/{purchase.pk}/comparison/refresh/', {'revision': revision})
        self.assertEqual(response.status_code, 302)
        refreshed = client.get(response['Location'])
        self.assertEqual(refreshed.context['vv']['selected'], 5)
        self.assertContains(refreshed, 'Вымышленное тестовое предложение «Хлеб»')
        self.assertContains(refreshed, 'ВкусВилл · 5/5')
        self.assertContains(refreshed, 'По известным ценам: <strong>1260 ₽</strong>')
        self.assertEqual(PurchaseOfferChoice.objects.get(pk=choice.pk).revision, revision)
        purchase.refresh_from_db()
        self.assertEqual(purchase.revision, revision)

    def test_local_recalculation_programming_error_is_not_converted_to_http_response(self):
        from unittest.mock import patch
        with patch('storefront.saved_comparison.for_list', side_effect=ValueError('synthetic local failure')):
            with self.assertRaisesRegex(ValueError, 'synthetic local failure'):
                self.client.get(f'/purchases/{self.purchase.pk}/comparison/?refresh_revision={self.purchase.revision}')
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.text, 'молоко 1 л')


class TestOfferChoiceTests(TestCase):
    def setUp(self):
        self.client = Client()
        post_home(self.client, 'Тверская 13', 'молоко 1 л\nяйца 10 шт\nбананы 1 кг\nтворог 2 уп\nхлеб 1 уп')
        self.purchase = Purchase.objects.get()

    def test_selecting_missing_offer_completes_only_that_store_basket(self):
        page = self.client.get(f'/purchases/{self.purchase.pk}/comparison/')
        self.assertContains(page, 'Подобрано 4 из 5')
        missing = next(row for row in page.context['rows'] if row['label'].startswith('хлеб'))
        self.assertEqual(missing['right']['problem'], 'Не найдено')
        self.assertContains(page, 'Выбрать тестовое предложение')
        response = self.client.post(f'/purchases/{self.purchase.pk}/offers/choose/', {
            'line_id': str(self.purchase.lines.get(position=4).pk), 'store': 'vv',
            'offer_key': 'test-bread', 'revision': str(self.purchase.revision),
        })
        self.assertEqual(response.status_code, 302)
        page = self.client.get(response['Location'])
        self.assertContains(page, 'Подобрано 5 из 5')
        self.assertContains(page, 'Вымышленное тестовое предложение «Хлеб»')
        self.assertContains(page, 'Выбор тестового предложения сохранён')
        self.assertContains(page, f'id="product-{self.purchase.lines.get(position=4).pk}" tabindex="-1"')
        self.assertContains(page, f'id="product-{self.purchase.lines.get(position=4).pk}" tabindex="-1" aria-describedby="store-lenta store-vv comparison-cost-scope"', html=False)
        self.assertContains(page, 'Доставка, сборы и минимум неизвестны')
        self.assertContains(page, 'Только найденные товары')
        self.assertNotContains(page, 'href="https://')
        other = next(row for row in page.context['rows'] if row['label'].startswith('хлеб'))
        self.assertEqual(other['left']['name'], 'Тестовая позиция')
        self.assertEqual(other['right']['name'], 'Вымышленное тестовое предложение «Хлеб»')

    def test_choice_is_purchase_line_store_and_revision_scoped(self):
        line = self.purchase.lines.get(position=4)
        self.client.post(f'/purchases/{self.purchase.pk}/offers/choose/', {
            'line_id': str(line.pk), 'store': 'vv', 'offer_key': 'test-bread', 'revision': self.purchase.revision,
        })
        page = self.client.get(f'/purchases/{self.purchase.pk}/comparison/')
        self.assertContains(page, 'Вымышленное тестовое предложение')
        self.client.post(f'/purchases/{self.purchase.pk}/offers/choose/', {
            'line_id': str(line.pk), 'store': 'lenta', 'offer_key': 'test-bread', 'revision': self.purchase.revision,
        })
        post_home(self.client, 'Тверская 14', 'молоко 1 л\nяйца 10 шт\nбананы 1 кг\nтворог 2 уп\nхлеб 1 уп')
        page = self.client.get(f'/purchases/{self.purchase.pk}/comparison/')
        self.assertContains(page, 'Подобрано 4 из 5')

    def test_substitutes_cover_both_stores_and_keep_prior_line_after_reload(self):
        url = f'/purchases/{self.purchase.pk}/offers/choose/'
        lines = list(self.purchase.lines.all())
        first = {'line_id': str(lines[0].pk), 'store': 'lenta', 'offer_key': 'test-sub-1', 'revision': self.purchase.revision}
        self.assertEqual(self.client.post(url, first).status_code, 302)
        self.purchase.refresh_from_db()
        second = {'line_id': str(lines[2].pk), 'store': 'vv', 'offer_key': 'banana-a', 'revision': self.purchase.revision}
        self.assertEqual(self.client.post(url, second).status_code, 302)
        self.purchase.refresh_from_db()
        page = self.client.get(f'/purchases/{self.purchase.pk}/comparison/')
        self.assertContains(page, 'Молоко · вариант Б')
        self.assertContains(page, 'Бананы «Южные»')
        self.assertEqual(lines[0].offer_choices.get(store='lenta').revision, self.purchase.revision)
        self.assertEqual(lines[2].offer_choices.get(store='vv').revision, self.purchase.revision)
        self.assertContains(page, '245 ₽')
        self.assertContains(page, 'composition-substitute-action')

    def test_piece_substitute_preview_matches_applied_price(self):
        post_home(self.client, 'Тверская 13', 'Яйца 10 шт')
        self.purchase.refresh_from_db()
        line = self.purchase.lines.get()
        page = self.client.get(f'/purchases/{self.purchase.pk}/comparison/')
        row = page.context['rows'][0]
        preview = row['substitute_options'][0]['price']
        self.assertEqual(preview, '180 ₽')

        response = self.client.post(f'/purchases/{self.purchase.pk}/offers/choose/', {
            'line_id': str(line.pk), 'store': 'vv', 'offer_key': 'test-sub-0',
            'revision': str(self.purchase.revision),
        })
        self.assertEqual(response.status_code, 302)
        applied = self.client.get(response['Location']).context['rows'][0]['right']['price']
        self.assertEqual(applied, preview)

    def test_egg_substitute_preview_matches_after_shared_quantity_eleven(self):
        post_home(self.client, 'Тверская 13', 'Яйца 10 шт')
        self.purchase.refresh_from_db()
        line = self.purchase.lines.get()
        quantity_url = f'/purchases/{self.purchase.pk}/lines/{line.pk}/quantity/'
        changed = self.client.post(quantity_url, {
            'store': 'all', 'quantity': '11', 'revision': str(self.purchase.revision),
        }, follow=True)
        self.assertEqual(changed.status_code, 200)
        row = next(row for row in changed.context['rows'] if row['position'] == 0)
        preview = row['substitute_options'][0]['price']
        self.assertEqual(preview, '360 ₽')

        self.purchase.refresh_from_db()
        response = self.client.post(f'/purchases/{self.purchase.pk}/offers/choose/', {
            'line_id': str(line.pk), 'store': 'vv', 'offer_key': 'test-sub-0',
            'revision': str(self.purchase.revision),
        })
        self.assertEqual(response.status_code, 302)
        applied_page = self.client.get(response['Location'])
        applied = next(row for row in applied_page.context['rows'] if row['position'] == 0)['right']['price']
        self.assertEqual(applied, preview)

    def test_substitute_preview_tracks_one_stores_quantity(self):
        line = self.purchase.lines.get(position=0)
        quantity_url = f'/purchases/{self.purchase.pk}/lines/{line.pk}/quantity/'
        changed = self.client.post(quantity_url, {
            'store': 'vv', 'quantity': '3', 'revision': str(self.purchase.revision),
        }, follow=True)
        self.assertEqual(changed.status_code, 200)
        row = next(row for row in changed.context['rows'] if row['position'] == 0)
        preview = row['substitute_options'][0]['price']
        self.assertEqual(preview, '540 ₽')

        self.purchase.refresh_from_db()
        response = self.client.post(f'/purchases/{self.purchase.pk}/offers/choose/', {
            'line_id': str(line.pk), 'store': 'vv', 'offer_key': 'test-sub-0',
            'revision': str(self.purchase.revision),
        })
        self.assertEqual(response.status_code, 302)
        applied_page = self.client.get(response['Location'])
        applied = next(row for row in applied_page.context['rows'] if row['position'] == 0)['right']['price']
        self.assertEqual(applied, preview)

    def test_stale_owner_and_invalid_choice_are_rejected(self):
        line = self.purchase.lines.get(position=4)
        url = f'/purchases/{self.purchase.pk}/offers/choose/'
        data = {'line_id': str(line.pk), 'store': 'vv', 'offer_key': 'test-bread', 'revision': self.purchase.revision}
        post_home(self.client, 'Тверская 14', 'молоко 2 л')
        self.assertEqual(self.client.post(url, data).status_code, 409)
        fresh = post_home(self.client, 'Тверская 14', 'хлеб 1 уп')
        self.purchase.refresh_from_db()
        data['revision'] = self.purchase.revision
        foreign = Client().post(url, data)
        self.assertEqual(foreign.status_code, 404)
        data['line_id'] = str(self.purchase.lines.first().pk)
        data['revision'] = self.purchase.revision
        data['offer_key'] = 'real-product-123'
        self.assertEqual(self.client.post(url, data).status_code, 400)

    def test_two_choices_posted_from_same_revision_only_accept_first(self):
        line = self.purchase.lines.get(position=4)
        url = f'/purchases/{self.purchase.pk}/offers/choose/'
        data = {'line_id': str(line.pk), 'store': 'vv', 'offer_key': 'test-bread', 'revision': self.purchase.revision}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.client.post(url, data).status_code, 409)
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.revision, 2)
        page = self.client.get(f'/purchases/{self.purchase.pk}/comparison/')
        self.assertEqual(page.context['vv']['selected'], 5)

    def test_editing_list_invalidates_saved_offer_choice(self):
        line = self.purchase.lines.get(position=4)
        url = f'/purchases/{self.purchase.pk}/offers/choose/'
        self.client.post(url, {'line_id': str(line.pk), 'store': 'vv', 'offer_key': 'test-bread', 'revision': self.purchase.revision})
        post_home(self.client, 'Тверская 13', 'молоко 1 л\nяйца 10 шт\nбананы 1 кг\nтворог 2 уп\nхлеб 2 уп')
        page = self.client.get(f'/purchases/{self.purchase.pk}/comparison/')
        bread = next(row for row in page.context['rows'] if row['label'].startswith('хлеб'))
        self.assertEqual(page.context['vv']['selected'], 4)
        self.assertEqual(bread['right'].get('name'), None)
        self.assertIsNone(bread.get('alternative'))

    def test_test_offer_is_not_offered_for_other_bread_quantities(self):
        for item in ('хлеб 2 уп', 'хлеб 1 кг', 'хлеб 500 г'):
            post_home(self.client, 'Тверская 13', item)
            purchase = Purchase.objects.get(pk=self.purchase.pk)
            page = self.client.get(f'/purchases/{purchase.pk}/comparison/')
            self.assertEqual(page.context['vv']['selected'], 0)
