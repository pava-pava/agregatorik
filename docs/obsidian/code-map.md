---
title: Agregatorik — карта кода
tags:
  - agregatorik
  - architecture
aliases:
  - Карта кода Agregatorik
---

# Карта кода

[[project|Устройство проекта]] · [[refactoring-report|Отчёт о рефакторинге]]

## Django-сайт

HTTP-маршруты собраны в `site/siteconfig/urls.py`. В таблице пути модулей указаны относительно `site/storefront/`.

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
- `agregatorik/x5_pilot.py` распознаёт проверку браузера и отказ в доступе при выборе гостевого адреса. См. [[x5-pilot-wsl|проверки пилота в WSL]].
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
| `agregatorik/chat.py`, `storage.py`, `__main__.py` в `agregatorik/` | Состояние диалога, хранение и точки входа Telegram и консоли |
| `agregatorik/miniapp.py` и `agregatorik/web/` | Сервер и клиент Telegram Mini App |

## Проверки

Запускайте `bash scripts/check.sh` из корня репозитория в WSL. Этот же скрипт запускает `.github/workflows/check.yml` при push и pull request. Скрипт выполняет общий unittest, проверку миграций Django, тесты JavaScript и `git diff --check` для рабочего дерева. Сценарии Django используют имена `test_*.py` и находятся штатной командой `site/.venv-wsl/bin/python site/manage.py test storefront`.

В CI отдельный шаг `Check committed changes` проверяет пробельные ошибки в коммитах. Для pull request он сравнивает ветку с общей базой, для обычного push — предыдущий и новый коммиты. При первом push ветки используется общая база с основной веткой, если она доступна. Для первой истории сравнение идёт с пустым деревом.

Для проверки отдельных сценариев смотрите `site/storefront/tests/test_guest.py` и `test_accounts.py` для покупки и адресной книги, `test_store_search_requests.py` и `test_live_substitutes.py` для живой выдачи, `test_seller_handoff.py` для передачи. Остальные проверки по типу правки перечислены в [[PLAN#Проверка каждой задачи|PLAN]].
