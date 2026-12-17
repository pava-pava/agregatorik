from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from storefront.models import AccountOwner, Purchase, PurchaseOfferChoice


class IssuedAccountTests(TestCase):
    password = "test-django-pass-992"
    login_url = "/account/login/"
    import_url = "/account/import/"

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="issued", password=self.password)
        self.account = AccountOwner.objects.create(
            user=self.user, addresses=[{"address": "Арбат, 15", "label": "Работа"}],
            primary_address="Арбат, 15",
        )
        self.previous = Purchase.objects.create(owner=self.account.owner_id, text="Бананы 1 кг",
                                                address="Арбат, 15", revision=1)

    def signin(self, client, **fields):
        return client.post(self.login_url, {"username": self.user.username, "password": self.password, **fields})

    def guest_purchase(self):
        result = self.client.post("/", {
            "text": "Молоко 930 мл", "address": "Тверская, 13", "intent": "compare",
            "catalog_choice": "0:lenta:catalog-milk-930",
        })
        return Purchase.objects.get(owner=self.client.session["site_owner"]), result["Location"]

    def test_import_moves_current_list_once_and_restores_it_in_a_second_session(self):
        purchase, url = self.guest_purchase()
        old_guest_cookie = self.client.session.session_key
        response = self.signin(self.client, purchase_id=purchase.pk, revision=purchase.revision,
                               text="Молоко 930 мл\nЯйца 10 шт", address=purchase.address)
        self.assertEqual(response.json()["next"], self.import_url)
        self.assertNotEqual(self.client.session.session_key, old_guest_cookie)
        preview = self.client.get(self.import_url)
        self.assertContains(preview, "Яйца 10 шт")
        self.assertContains(preview, "Тверская, 13")
        self.assertEqual(self.client.get(url).status_code, 404)
        purchase.refresh_from_db()
        self.assertNotEqual(purchase.owner, self.account.owner_id)

        self.assertRedirects(self.client.post(self.import_url, {"decision": "add"}), "/")
        self.assertRedirects(self.client.post(self.import_url, {"decision": "add"}), "/")
        purchase.refresh_from_db()
        self.assertEqual(purchase.owner, self.account.owner_id)
        self.assertEqual(Purchase.objects.filter(owner=self.account.owner_id).count(), 2)
        self.assertEqual(PurchaseOfferChoice.objects.get().revision, purchase.revision)
        self.previous.refresh_from_db()
        self.assertEqual(self.previous.text, "Бананы 1 кг")
        self.assertContains(self.client.get("/"), "Арбат, 15")

        other = Client()
        self.assertEqual(self.signin(other).json()["next"], "/")
        self.assertContains(other.get(url), "89 ₽")
        self.client.post("/account/logout/")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertContains(other.get(url), "89 ₽")
        self.assertEqual(self.signin(self.client).status_code, 200)
        self.assertContains(self.client.get(url), "89 ₽")

    def test_skip_and_stale_preview_keep_the_guest_purchase_separate(self):
        purchase, _ = self.guest_purchase()
        guest_owner = purchase.owner
        self.signin(self.client, purchase_id=purchase.pk, revision=purchase.revision)
        Purchase.objects.filter(pk=purchase.pk).update(revision=purchase.revision + 1)
        self.assertEqual(self.client.post(self.import_url, {"decision": "add"}).status_code, 409)
        self.assertRedirects(self.client.post(self.import_url, {"decision": "skip"}), "/")
        purchase.refresh_from_db()
        self.assertEqual(purchase.owner, guest_owner)
        self.assertEqual(self.client.get("/").context["form_text"], "Бананы 1 кг")
        self.assertEqual(self.client.get(f"/purchases/{purchase.pk}/comparison/").status_code, 404)

    def test_unsaved_guest_list_requires_consent_and_wrong_password_does_not_change_session(self):
        self.client.get("/")
        initial = self.client.session.session_key
        fields = {"purchase_id": "", "text": "Яблоки 1 кг", "address": "Тверская, 13"}
        response = self.client.post(self.login_url, {"username": self.user.username, "password": "no", **fields})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.session.session_key, initial)
        self.assertEqual(Purchase.objects.count(), 1)
        self.assertEqual(self.signin(self.client, **fields).json()["next"], self.import_url)
        self.assertContains(self.client.get(self.import_url), "Яблоки 1 кг")
        self.client.post(self.import_url, {"decision": "add"})
        self.assertTrue(Purchase.objects.filter(owner=self.account.owner_id, text="Яблоки 1 кг").exists())

    def test_login_and_transfer_are_post_and_csrf_protected(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.get(self.login_url).status_code, 405)
        self.assertEqual(self.signin(client).status_code, 403)
        self.assertEqual(client.post(self.import_url, {"decision": "add"}).status_code, 403)
