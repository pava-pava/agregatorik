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
        self.assertContains(page, "Сохранённые покупки")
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
    def test_incomplete_basket_not_presented_as_cheaper(self):
        c = Client()
        page = c.get("/demo/")
        self.assertContains(page, "Демонстрационные данные")
        self.assertContains(page, "1240 ₽")
        self.assertContains(page, "970 ₽")
        self.assertContains(page, "Только найденные товары")
        self.assertContains(page, "Не найдено")
        self.assertContains(page, "Лента", count=1)
        self.assertContains(page, "ВкусВилл", count=1)
        self.assertContains(page, 'headers="product-3 store-vv"')
        self.assertNotContains(page, "Дешевле")
        self.assertContains(page, "перейти к продавцу нельзя")
        self.assertEqual(Purchase.objects.count(), 0)
