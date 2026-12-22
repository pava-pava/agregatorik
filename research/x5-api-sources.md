# Пятёрочка и Перекрёсток — источники интеграции каталога

Проверка исходного кода открытых клиентов на 22.12.2026. Сетевые проверки выполняются отдельно. Эти маршруты принадлежат интерфейсам продавцов, публично документированного и гарантированного API для стороннего агрегатора в рассмотренных источниках не обнаружено.

## Пятёрочка

Два независимых клиента используют `https://5d.5ka.ru/api` для каталога. Dreamcatchered ориентирован на физические магазины, shi-kirill поддерживает также доставку. Для поиска по адресу покупателя сначала нужно определить магазин доставки, поскольку ближайший физический магазин может отличаться. [Dreamcatchered, исходник](https://github.com/dreamcatchered/pyaterochka-mcp-tool/blob/main/pyaterochka_store_api.py#L923-L1161), [shi-kirill, маршруты](https://github.com/shi-kirill/pyaterochka-mcp/blob/main/src/pyaterochka_mcp/endpoints.py#L11-L46), [shi-kirill, клиент](https://github.com/shi-kirill/pyaterochka-mcp/blob/main/src/pyaterochka_mcp/client.py#L881-L920).

| Операция | Метод и путь |
|---|---|
| Подсказки адреса | `GET https://5ka.ru/api/maps/suggest/?text=...` |
| Координаты точного дома | `GET https://5ka.ru/api/maps/geocode/?geocode=...` |
| Магазин доставки | `GET /orders/v1/orders/stores/?lat=...&lon=...` |
| Магазины на карте | `GET /cita/v1/stores/map?top_latitude=...&bottom_latitude=...&left_longitude=...&right_longitude=...` |
| Данные магазина | `GET /cita/v1/stores/{sap_code}` |
| Поиск | `GET /catalog/v3/stores/{sap_code}/search?q=...&mode=store&offset=0&limit=20&include_restrict=true` |
| Категории | `GET /catalog/v2/stores/{sap_code}/categories?mode=store&include_restrict=true&include_subcategories=1` (shi-kirill использует v3) |
| Товары категории | `GET /catalog/v2/stores/{sap_code}/categories/{category_id}/products?mode=store&limit=100&offset=0&include_restrict=true` |
| Карточка и состав | `GET /catalog/v2/stores/{sap_code}/products/{plu}?mode=store&include_restrict=true` |

Поиск возвращает `products`, `categories`, `query_type`, `search_query_id`. Последние два можно передать при продолжении поиска. Пример выше использует режим физического магазина; отдельно подтвердить режим доставки и совпадение цен с сайтом для выбранного адреса. Источники: [поиск](https://github.com/dreamcatchered/pyaterochka-mcp-tool/blob/main/pyaterochka_store_api.py#L1083-L1128), [деталь](https://github.com/dreamcatchered/pyaterochka-mcp-tool/blob/main/pyaterochka_store_api.py#L1149-L1184).

Поля товара: `plu`, `name`, `prices.regular`, `prices.discount`, `prices.cpd_promo_price`, `prices.markdown`, `property_clarification`, `uom`, `stock_limit`, `is_available`, `image_links`, `labels`, `promo.rebate.units_to_activate`, `rating`, `ingredients`, `attributes`. Цены встречаются и списком с `placement_type` (regular/promo/loyalty). Не считать льготную цену безусловной: сохранить обычную цену, скидочную и условие отдельными значениями, неизвестное наличие отдельно от отсутствия. В частности, shi-kirill при отсутствующем признаке наличия подставляет `true`, что для агрегатора рискованно. [Dreamcatchered, разбор товара](https://github.com/dreamcatchered/pyaterochka-mcp-tool/blob/main/pyaterochka_store_api.py#L229-L317), [shi-kirill, разбор](https://github.com/shi-kirill/pyaterochka-mcp/blob/main/src/pyaterochka_mcp/client.py#L88-L159).

Гостевой доступ: dreamcatchered использует браузерную сессию либо HTTP-клиент с гостевыми cookies; логин не требуется для заявленных функций просмотра. Клиент отмечает возможные 403 и HTML вместо JSON. shi-kirill разделяет гостевой каталог и приватные маршруты корзины, исключая авторизационные заголовки для каталога. [README](https://github.com/dreamcatchered/pyaterochka-mcp-tool#-cookies-нужны-ли-и-зачем), [код shi-kirill](https://github.com/shi-kirill/pyaterochka-mcp/blob/main/src/pyaterochka_mcp/client.py#L47-L63).

## Перекрёсток

Открытый клиент Open-Inflation использует `https://www.perekrestok.ru/api/customer/1.4.1.0`. При запуске ожидает cookie `session` и заголовок `Auth` гостевой веб-сессии. Один контекст браузера хранит выбранное местоположение. [Менеджер API](https://github.com/Open-Inflation/perekrestok_api/blob/main/perekrestok_api/manager.py).

| Операция | Метод и путь |
|---|---|
| Текущий город | `GET /geo/city/current` |
| Подсказки | `GET /geocoder/suggests?search=...` |
| Адрес по координатам | `GET /geocoder/reverse?lat=...&lng=...` |
| Текущий адрес | `GET /delivery/address` |
| Карта магазинов | `GET /shop/points` либо `GET /shop?orderBy=...&orderDirection=...&page=1&perPage=10&cityId=81&lat=...&lng=...` |
| Карточка магазина | `GET /shop/{shop_id}` |
| Поиск | `GET /catalog/search/all?textQuery=...&entityTypes[]=product` |
| Категории | `POST /catalog/tree` |
| Товары категории / акции | `POST /catalog/product/feed` с `filter`, `page`, `perPage`, `withBestProductReviews` и параметрами сортировки |
| Карточка по PLU | `GET /catalog/product/plu{PLU}` |
| Наличие по магазинам | `GET /catalog/plu{PLU}/shop-availability/count` |
| Буклеты Москвы | `GET /booklet?city=81`, `GET /booklet/{booklet_id}` |

Источники: [геолокация](https://github.com/Open-Inflation/perekrestok_api/blob/main/perekrestok_api/endpoints/geolocation.py), [каталог](https://github.com/Open-Inflation/perekrestok_api/blob/main/perekrestok_api/endpoints/catalog.py), [реклама](https://github.com/Open-Inflation/perekrestok_api/blob/main/perekrestok_api/endpoints/advertising.py).

Для настройки контекста доставки клиент предусматривает `PUT /delivery/mode/courier` с `apartment: null` и `location: {coordinates: [lon,lat], type: "Point"}`, а для самовывоза — `PUT /delivery/mode/pickup/{shop_id}`. Это запись настройки сессии, требующая отдельной изолированной гостевой сессии на адрес. Выбор точки влияет на каталог. [Код](https://github.com/Open-Inflation/perekrestok_api/blob/main/perekrestok_api/endpoints/geolocation.py#L130-L165).

В примере библиотеки подтверждены `content.items[].id`, `title` и `content.city.id/name`; PLU и ID продукта различаются. Поля цен, упаковки, изображений, наличия, скидок и описание требуют проверки по реальному ответу. Официальная карточка показывает граммовку, текущую и прежнюю цены, пищевую ценность, описание; её URL содержит числовой идентификатор. [Quick start](https://github.com/Open-Inflation/perekrestok_api/blob/main/docs/source/quick_start.rst), [пример карточки](https://www.perekrestok.ru/cat/656/p/syrki-uhtyski-18-120g-4061730).

## Карта, акции и передача списка

Обе сети участвуют в X5 Клубе, поэтому условия применения акций могут зависеть от карты и аккаунта. Например, [Новогодний фестиваль Перекрёстка](https://www.perekrestok.ru/promotions/novogodnij-festival-23826) явно привязывает скидки к карте. [Правила X5 Клуба](https://www.perekrestok.ru/documents/loyalty-rules). Не учитывать персональные бонусы в гостевом сравнении стоимости автоматически.

Официальные сайты поддерживают просмотр карточек и оформление доставки. [Оферта Пятёрочки](https://5d.5ka.ru/discovery-core/documents/ts5/sale_offer5ka.pdf), [сайт Перекрёстка](https://www.perekrestok.ru/). Документированного публичного механизма импорта списка по URL или общей корзины между сетями в рассмотренных источниках не найдено. Shi-kirill реализует операции корзины через приватную сессию, это отдельный сценарий с записью данных. [Маршруты корзины и README](https://github.com/shi-kirill/pyaterochka-mcp). Для текущего макета применим просмотр состава и переход по подтвержденным ссылкам на карточки отдельно; доступность, итоговую скидку, доставку и сборы проверяет продавец при выбранном адресе.
