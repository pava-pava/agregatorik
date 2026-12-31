"""Offline Playwright check of the Auchan pilot against a reconstructed UI.

Run explicitly with python3 -m tests.auchan_browser in a Playwright environment.
All browser requests are intercepted. No seller sessions or real links.
"""

import json
from unittest import TestCase, main
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

from agregatorik.stores import StoreError
from agregatorik.auchan import AuchanClient
from agregatorik.auchan_address import AuchanDelivery
from agregatorik.model import parse
from agregatorik.service import Market
from tests.test_auchan import BANANAS, EGGS, MILK, page
from tests.test_auchan_address import ADDRESS, OTHER


ROWS = [MILK, EGGS, BANANAS]
LINK = "https://www.auchan.ru/cart/?sample=offline"


def product(row):
    return f"""<meta charset=utf-8><a href="/cart/">Корзина</a><h1>{row['name']}</h1>
    <button onclick="localStorage.setItem('{row['code']}',1);this.remove()">В корзину</button>"""


def cart():
    return """<meta charset=utf-8><button onclick="copy.hidden=false">Поделиться</button>
    <button id="copy" hidden onclick="share()">
    Скопировать ссылку</button>
    <button onclick="fetch('/forbidden')">Перейти к оформлению</button>
    <script>
    async function share() {
        const counts = Object.fromEntries(Object.entries(localStorage).map(([k,v])=>[k, Number(v)]))
        await fetch('/sample', {method:'POST', body:JSON.stringify(counts)})
        await navigator.clipboard.writeText(location.href+'?sample=offline')
    }
    const rows = DATA;
    for (const item of rows) {
        if (!localStorage.getItem(item.code)) continue;
        const row = document.createElement('div')
        row.innerHTML = '<a href="/product/'+item.code+'/">'+item.name+'</a><div><button>−</button><span></span><button>+</button></div>'
        document.body.append(row)
        const update = () => {
            const count = localStorage.getItem(item.code)
            row.querySelector('span').textContent = item.basketStep === 1 ? count+' шт' : count*400+' г'
        }
        row.querySelector('button:last-child').onclick = () => {
            localStorage.setItem(item.code, Number(localStorage.getItem(item.code))+1)
            update()
        }
        update()
    }
    </script>""".replace("DATA", json.dumps(ROWS))


def preview(counts):
    rows = ""
    for item in reversed(ROWS):
        qty = counts[item["code"]]
        text = f"шт • {qty} шт" if item["basketStep"] == 1 else f"кг • {qty * 400} г"
        rows += f'<div><a href="/product/{item["code"]}/">{item["name"]}</a><p>{item["price"]["value"]} ₽ / {text}</p></div>'
    return f"""<meta charset=utf-8><div><h2>С вами поделились товарами</h2>
    {rows}<p>3 товара</p><button onclick="fetch('/forbidden')">Добавить товары</button></div>"""


FORM = """<meta charset=utf-8><header></header>
        <button onclick="document.querySelector('section').hidden=false">Выберите адрес</button>
        <section id="form" hidden>
          <button>Доставка</button><input placeholder="Введите улицу и дом">
          <button>Москва, Тверская улица, 130</button>
          <button onclick="use(this)">Москва, Тверская улица, 13</button>
          <button onclick="use(this)">Москва, проспект Вернадского, 86</button>
          <button id="save" disabled onclick="store()">Сохранить</button>
        </section><script>
          let selected
          function use(btn) { selected = btn.innerText; save.disabled = false }
          function store() {
            localStorage.setItem('address', selected)
            document.querySelector('header').innerText = 'Доставка: ' + selected
            document.querySelector('section').hidden = true
          }
        </script>"""


class GuestBrowser(TestCase):
    def test_delivery_is_bound_to_a_persisted_guest_address(self):
        wrong = False
        product = """<meta charset=utf-8><header></header><script>
            const address = localStorage.getItem('address')
            const merchant = address.includes('Тверская') ? 703 : 711
            document.querySelector('header').innerText = "Доставка: " + address
            fetch('/v1/catalog/product-detail?code=banany_ves&merchantId=' + merchant)
        </script>"""

        def intercept(route):
            url = urlsplit(route.request.url)
            if url.path == "/":
                return route.fulfill(content_type="text/html", body=FORM)
            if url.path == "/product/banany_ves/":
                return route.fulfill(content_type="text/html", body=product)
            if url.path == "/v1/catalog/product-detail":
                mid = int(parse_qs(url.query)["merchantId"][0])
                return route.fulfill(json={"code": "banany_ves", "stock": {
                    "storeId": 3 if wrong else mid,
                    "shops": [{"id": {703: 30, 711: 60}[mid], "applied": True}]}})
            route.abort()

        with sync_playwright() as pw, pw.chromium.launch(channel="chromium") as browser:
            create = browser.new_context

            def guest(**options):
                context = create(**options)
                context.route("**/*", intercept)
                return context

            market = Market(auchan_pilot_client=AuchanDelivery(browser))
            with patch.object(browser, "new_context", side_effect=guest), patch.object(
                    AuchanClient, "search", return_value=[]) as search:
                for place, merchant, shop in ((ADDRESS, 703, 30), (OTHER, 711, 60)):
                    basket = market.search_store("auchan", parse("молоко"), address=place)
                    self.assertFalse(basket.errors, basket.errors)
                    self.assertEqual(market.resolved_stores["auchan"], (shop, place))
                    client = market.adapters["auchan"].client
                    self.assertEqual((client.merchant_id, client.delivery_address), (merchant, place))
                    self.assertFalse(browser.contexts)
                wrong = True
                failed = market.search_store("auchan", parse("молоко"), address=ADDRESS)
                self.assertIn("продавца", failed.errors[0])
                wrong = False
                product = product.replace("Доставка: ", "Доставка недоступна: ")
                failed = market.search_store("auchan", parse("молоко"), address=ADDRESS)
                self.assertIn("не подтвердил адрес", failed.errors[0])
                self.assertNotIn("auchan", market.resolved_stores)
                self.assertEqual(search.call_count, 2)
                self.assertFalse(browser.contexts)

    def test_share_and_verify_in_fresh_contexts(self):
        client = AuchanClient(merchant_id=3, store_id=18)
        market = Market(auchan_pilot_client=client)
        with patch.object(client, "_read", return_value=page(*ROWS)):
            basket = market.search_store("Ашан", parse("молоко 2 уп; яйца С1 30 шт; бананы 1 кг"))

        def details(code):
            row = next(item for item in ROWS if item["code"] == code)
            return {**row, "title": row["name"]}

        counts, unexpected, contexts = {}, [], []
        shop = 18
        recipient_shop = 18
        blocked = False

        def intercept(route):
            url = urlsplit(route.request.url)
            if url.path == "/":
                return route.fulfill(content_type="text/html", body=FORM)
            if url.path == "/sample":
                counts.update(route.request.post_data_json)
                return route.fulfill(json={})
            if url.path == "/v1/cart":
                current = recipient_shop if url.query.endswith("preview=1") else shop
                if current is None:
                    return route.fulfill(json={})
                return route.fulfill(json={"merchantId": 3, "storeId": current})
            if url.path == "/v1/catalog/product-detail":
                code = parse_qs(url.query)["code"][0]
                return route.fulfill(json={"code": code, "stock": {"storeId": 3, "shops": [
                    {"applied": True, "id": shop},
                ]}})
            endpoint = "/v1/cart?merchantId=3"
            if url.path == "/cart/" and url.query:
                endpoint += "&preview=1"
                html = preview(counts)
            elif url.path == "/cart/":
                html = cart()
            elif url.path.startswith("/product/"):
                if blocked:
                    return route.fulfill(status=403, body="Forbidden")
                code = url.path.split("/")[2]
                endpoint = f"/v1/catalog/product-detail?merchantId=3&code={code}"
                html = product(next(row for row in ROWS if row["code"] == code))
            else:
                unexpected.append(url.path)
                return route.abort()
            html += """<header></header><script type="module">
                document.querySelector('header').innerText = 'Доставка: ' + localStorage.getItem('address')
                document.body.hidden = true
                await (await fetch('ENDPOINT')).json()
                document.body.hidden = false
            </script>""".replace("ENDPOINT", endpoint)
            route.fulfill(content_type="text/html; charset=utf-8", body=html)

        with sync_playwright() as pw, pw.chromium.launch(channel="chromium") as browser:
            create = browser.new_context

            def guest(**options):
                context = create(**options)
                context.route("**/*", intercept)
                contexts.append(context)
                return context

            with patch.object(browser, "new_context", side_effect=guest), patch.object(client, "details", details):
                self.assertEqual(market.share(basket, auchan_browser=browser), LINK)
                self.assertEqual(counts, {MILK["code"]: 2, EGGS["code"]: 3, BANANAS["code"]: 3})
                self.assertEqual(len(contexts), 2)
                self.assertFalse(browser.contexts)
                client.delivery_address = ADDRESS
                self.assertEqual(market.share(basket, auchan_browser=browser), LINK)
                self.assertEqual(len(contexts), 4)
                client.delivery_address = None
                for bad in (preview({**counts, EGGS["code"]: 2}),
                            preview(counts).replace(MILK["code"], "wrong-sku"),
                            preview(counts).replace('href=', 'data-disabled='),
                            preview(counts).replace('119.99', '1.00'),
                            preview(counts).replace("3 товара", "4 товара")):
                    with patch(__name__ + ".preview", return_value=bad):
                        with self.assertRaises(StoreError):
                            market.share(basket, auchan_browser=browser)
                    self.assertFalse(browser.contexts)
                for recipient_shop in (20, None):
                    with self.assertRaisesRegex(StoreError, "магазин"):
                        market.share(basket, auchan_browser=browser)
                shop = 20
                with self.assertRaisesRegex(StoreError, "магазин"):
                    market.share(basket, auchan_browser=browser)
                blocked = True
                with self.assertRaisesRegex(StoreError, "HTTP 403"):
                    market.share(basket, auchan_browser=browser)
                self.assertFalse(browser.contexts)
                self.assertFalse(unexpected)


if __name__ == "__main__":
    main()
