# Купер · каталог одной торговой точки

31 декабря 2026 года. [Адаптер Python](../agregatorik/kuper.py) ищет товары в двух выгрузках Fulfillment одного продавца. Цены и остатки относятся к моменту выгрузки. Сайт, бот и демо этот пилот не используют. Доставка, сборы и минимум неизвестны.

## Как повторить

Проверка без сети на синтетических данных из [тестов](../tests/test_kuper.py) запускается из корня командой `python3 -W error -m unittest -q tests.test_kuper`.

Для своей проверки нужны согласованные с Купером JSON-файлы [товаров продавца](https://docs.kuper.ru/api-products/fulfillment/content/products) и [цен и остатков точки](https://docs.kuper.ru/api-products/fulfillment/content/stocks-prices). Задайте в окружении пути `KUPER_PRODUCTS` и `KUPER_PRICES`, код продавца `KUPER_RETAILER` и UUID точки `KUPER_STORE_ID`. Сверьте дату файлов, продавца и магазин. Храните файлы вне репозитория.

```bash
python3 - <<'PY'
import json
import os
from decimal import Decimal
from pathlib import Path
from agregatorik.kuper import KuperClient
from agregatorik.model import parse
from agregatorik.service import Market

def read(key):
    with Path(os.environ[key]).open(encoding="utf-8") as file:
        return json.load(file, parse_float=Decimal)

client = KuperClient(retailer=os.environ["KUPER_RETAILER"], store_id=os.environ["KUPER_STORE_ID"],
                     products=read("KUPER_PRODUCTS"), prices=read("KUPER_PRICES"))
market = Market(kuper_pilot_client=client)
needs = parse("молоко 3,2% 2 уп; яйца С1 30 шт; бананы 1 кг")
basket = market.search_store("Купер", needs)
for i, need in enumerate(needs):
    item = basket.at(i)
    print(need.label(), item.describe() if item else basket.errors.get(i, "нет подходящего товара"))
print(basket.summary())
PY
```

Без адреса пример работает локально. Для проверки конкретного дома передайте партнёрский токен приложения как `client_token` в конструктор и `address="Москва, Тверская, 13"` в `search_store`. Улица и дом могут уйти геокодеру проекта. Купер получит координаты и код продавца. При каждой проверке [список магазинов доставки](https://docs.kuper.ru/api-products/fulfillment/storefront/stores) должен содержать выбранный UUID с тем же `retailer.slug` и способом доставки `by_courier` или `on_demand` в `shipping_methods`. Если проверка не удалась, строки получат ошибку. Адресная проверка не обновляет цены. Для другой точки или свежей выгрузки создайте новый клиент.

## Правила расчёта

- [Связываем](https://docs.kuper.ru/api-products/fulfillment/content/uploading) строки по артикулу продавца `id`, проверяем совпадение `productId` Купера. В пилоте поддерживаются положительные целые артикулы до 18 цифр и их десятичная запись без ведущих нулей. Нулевой `productId` означает отсутствие карточки. Товар без строки в файле точки в выдачу не попадает. Нулевой остаток означает отсутствие, неизвестный блокирует полный расчёт.
- Для штучных товаров считаем упаковки по названию. Для весовых передавайте `kg_steps_g={43: 400}` только если для артикула продавца 43 подтверждены цена за килограмм, остаток в килограммах и шаг 400 г. Это пример из тестов. При запросе 1 кг получится 1,2 кг. Без подтверждения шаг не подбираем. Фасованные, групповые товары, опции, комбо и специальные условия продажи требуют отдельной проверки.
- Берём обычную цену `pricePerUnit.value` в копейках RUB. Скидки не применяем. Повторная проверка через `market.adapters["kuper"].detail_offer(need, item.pid, client.store_id)` читает ту же выгрузку.

## Что удалось проверить по сети

- В чистом Chromium открылись [Client apps](https://docs.kuper.ru/api-products/sbermarket/description), описание товаров и [OpenAPI Fulfillment](https://docs.kuper.ru/api-products/fulfillment/swagger). Client apps находится в разработке. Гостевой запрос к витрине «Верного» вернул HTTP 403. Для ссылок на файлы примеров хост nextcloud.sbmt.io не разрешился через DNS.
- Запрос без токена к `GET https://api.kuper.ru/api/integrations/v1/stores` с координатами 55.824678, 37.499489 из OpenAPI, продавцом metro и доставкой вернул HTTP 403. Для полной проверки нужны партнёрский доступ, актуальные выгрузки, подтверждение единиц веса и два адреса с разной доступностью точки.
- В справочнике есть `POST /api/fulfillment/v1/external-carts` и поле `external_cart_url`. Доступ Agregatorik, поведение ссылки и сохранность личной корзины не проверены. Передача выключена. Запросов на создание корзины, заказа или оплату не было.
