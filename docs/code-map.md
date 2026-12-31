# Карта кода

[Запуск в WSL](../README.md#сайт-локально) · [Состояние и блокеры](../HANDOFF.md) · [Очередь и проверки](../PLAN.md) · [Публикация](operations.md#публикация-макета)

[Руководство по сайту](site-guide.md) описывает сценарии, шаблоны и статику. [Контракты](site-contracts.md) фиксируют правила владения и хранения данных. Сайт использует отдельную SQLite-базу. Владелец покупки определяется по гостевой сессии или аккаунту.

## Django-сайт

[Маршруты](../site/siteconfig/urls.py) ведут в [site/storefront/](../site/storefront/). Пути в таблице указаны относительно этого каталога.

| Сценарий | HTTP и представление | Правила и состояние |
|---|---|---|
| Главная и сохранение покупки | `home_views.py`, `home_presentation.py`, `purchase_editing.py` | `services/ownership.py`, `services/purchases.py` |
| Конфликты и адресная книга | `purchase_conflicts.py`, `purchase_address_drafts.py`, `purchase_editor_forms.py` | `PurchaseConflict` в `models.py`, адреса и кэш черновиков в `services/address_book.py` |
| Сохранённое и демонстрационное сравнение | `comparison_views.py`, `saved_comparison.py`, `demo_views.py`, `comparison_presentation.py` | `catalog.py`, `demo.py`, `demo_comparison.py` и модули подготовки контекста ниже |
| Живой поиск, выбор, аналоги и фото | `live_comparison_views.py`, `offer_presentation.py` | `services/live_purchase_search.py`, `services/store_searches.py`, `services/basket_snapshot.py`, `services/store_offer_choices.py` |
| Количество и тарифы | `quantity_views.py`, `fee_views.py` | `services/purchase_quantities.py`, `services/quantities.py`, `services/fees.py` |
| Передача состава | `handoff_views.py` | `services/handoff.py` проверяет актуальность, сверяет состав, подтверждает передачу и сохраняет ссылку |
| Вход и перенос гостевой покупки | `account_views.py` | `services/ownership.py`, `services/purchases.py` |
| Подсказки адреса и каталоги | `search_views.py` | `services/live_search.py` и `agregatorik/stores.py` |
| Проверка доступности | `health_views.py` | Маршрут `/healthz` |

### Контекст сравнения

- `comparison_presentation.py` собирает итоговый контекст для шаблона.
- `comparison_rows.py` готовит строки и варианты замен. `basket_presentation.py` собирает состав и обзоры корзин.
- `comparison_totals.py` считает итоги по сетям и сумму по общим позициям. `comparison_fee_presentation.py` готовит тарифы, кешбэк и подписи тарифов для демо.
- `comparison_feedback.py` определяет фокус, ошибки редактирования и сообщения после изменения количества.

### Снимки живой выдачи

- `services/store_searches.py` открывает и завершает поиск, читает состояние и проверяет актуальность записи.
- `services/basket_snapshot.py` кодирует и восстанавливает снимок корзины.
- `services/live_purchase_search.py` получает выдачу сети, включая закрытый пилот Пятёрочки, координирует выбор, поиск аналогов и загрузку фото. `offer_presentation.py` готовит карточки и подписывает токены аналогов.
- [Гостевой пилот Пятёрочки](../agregatorik/x5_pilot.py) распознаёт проверку браузера и отказ в доступе при выборе адреса. См. [команды запуска](operations.md#локальные-команды-пилота-пятёрочки) и [результаты проверок в Windows и WSL](../research/site-search-checks.md#закрытый-гостевой-пилот-пятёрочки).
- `services/store_offer_choices.py` применяет выбор, добавляет товар и восстанавливает исходное предложение. `services/purchase_quantities.py` обновляет количество и сохраняет затронутые снимки через общую проверку актуальности.

### Поиск и адрес для Ленты

Лента получает координаты подтверждённого московского адреса. ВкусВилл без входа использует общий каталог, адресное наличие неизвестно. Точный адрес проверяется через Photon (OpenStreetMap), список домов для выбранной улицы загружается через Overpass VK Maps и кэшируется на сутки в `.local/street-houses.sqlite`. Для списка домов передаются название улицы и область поиска. Квартира, домофон и другие дополнительные данные отклоняются до обращения к геокодеру. Точки входа — `search_views.py` и `agregatorik/stores.py`.

## Сохранение и актуальность

- Обновление покупки по ревизии, синхронизация строк и запись выбора выполняются в одной транзакции. При конфликте редактор сохраняет отдельный черновик. На главной количество выбранного товара меняется шагом упаковки, если фасовка известна. При сохранении списка учитывается актуальный живой артикул из базы.
- Для действий с адресной книгой переданный ID проверяется до записи. Числовой ID покупки используется и в ключе кэша, и в адресе перенаправления, в том числе при вводе с ведущими нулями. Черновик при перенаправлении связан с владельцем, покупкой и отдельным идентификатором вкладки. При устаревшей ревизии восстановление создаёт конфликт покупки.
- Поиск по сети получает тикет. Запись результата и замены сверяется с владельцем, ревизией и состоянием запроса. Для поиска аналогов актуальность проверяется также после сетевого вызова. Снимок для выбора товара и передачи состава действителен 15 минут.
- После изменения корзины требуется заново сверить сборы и подтвердить передачу. Перед подтверждением сервис проверяет актуальность выдачи и состава. Сервис защищает от повторной отправки, сохранённая ссылка привязана к сессии.

## Python-ядро

| Файл | Назначение |
|---|---|
| `agregatorik/model.py` | Разбор списка, потребности и предложения, корзина, расчёты в копейках |
| `agregatorik/service.py` | Операции `Market`, поиск, сравнение и работа с продавцами |
| `agregatorik/stores.py` | Клиенты магазинов, транспорт MCP и форматы данных |
| [agregatorik/magnit.py](../agregatorik/magnit.py) | Гостевые категории и карточки одной точки Магнита через `Market(magnit_pilot_client=...)`, [запуск и ограничения](../research/magnit-catalog-2027-01-01.md#как-повторить) |
| [agregatorik/kuper.py](../agregatorik/kuper.py) | Выгрузки Fulfillment одной точки через `Market(kuper_pilot_client=...)`, [запуск и проверка адреса](../research/kuper-catalog-2026-12-31.md#как-повторить) |
| [agregatorik/auchan_address.py](../agregatorik/auchan_address.py) | [Магазин доставки и ближайший каталог Ашана](../research/auchan-catalog-2026-12-31.md#выбор-магазина-по-адресу) через `AuchanDelivery` и `nearest_catalog` |
| [agregatorik/auchan_share.py](../agregatorik/auchan_share.py) | [Локальная передача Ашана](../research/auchan-catalog-2026-12-31.md#гостевая-передача-по-ссылке) через `Market.share(basket, auchan_browser=browser)`, проверка предпросмотра в отдельном гостевом сеансе |
| [agregatorik/auchan.py](../agregatorik/auchan.py) | Гостевой каталог заданной точки Ашана через `Market(auchan_pilot_client=...)`, [пример запуска](../research/auchan-catalog-2026-12-31.md#как-повторить) |
| [agregatorik/lavka.py](../agregatorik/lavka.py) | Гостевой поиск и карточки Яндекс Лавки по координатам дома через `Market(lavka_pilot_client=...)`, [запуск и ограничения](../research/lavka-catalog-2026-12-31.md#как-повторить) |
| `agregatorik/chat.py`, `storage.py`, `__main__.py` в `agregatorik/` | Состояние диалога, хранение и точки входа Telegram и консоли |
| `agregatorik/miniapp.py` и `agregatorik/web/` | Сервер и клиент Telegram Mini App |

## Проверки

Из корня в WSL запусти `bash scripts/check.sh`. [Скрипт](../scripts/check.sh) проверяет ядро, миграции, Django, JavaScript и рабочий дифф. [GitHub Actions](../.github/workflows/check.yml) дополнительно проверяет пробельные ошибки в коммитах push и pull request.

- [Тесты ядра и JavaScript](../tests/).
- [Тесты Django](../site/storefront/tests/) — `site/.venv-wsl/bin/python site/manage.py test storefront`. Покупки и адреса проверяют `test_guest.py` и `test_accounts.py`, выдачу и замены — `test_store_search_requests.py` и `test_live_substitutes.py`, передачу — `test_seller_handoff.py`.
- [Проверки по типу правки](../PLAN.md#проверка-каждой-задачи) и [архив ручных проверок поиска](../research/site-search-checks.md).
