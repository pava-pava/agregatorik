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
| Сохранённое и демонстрационное сравнение | `comparison_views.py`, `saved_comparison.py`, `demo_views.py`, `comparison_presentation.py` | Модули подготовки строк, корзин, итогов, тарифов и обратной связи |
| Живой поиск, выбор, аналоги и фото | `live_comparison_views.py`, `offer_presentation.py` | `services/live_purchase_search.py`, `services/store_searches.py`, `services/basket_snapshot.py`, `services/store_offer_choices.py` |
| Количество и тарифы | `quantity_views.py`, `fee_views.py` | `services/purchase_quantities.py`, `services/quantities.py`, `services/fees.py` |
| Передача состава | `handoff_views.py` | `services/handoff.py` проверяет актуальность, сверяет состав, подтверждает передачу и сохраняет ссылку |
| Вход и перенос гостевой покупки | `account_views.py` | `services/ownership.py`, `services/purchases.py` |
| Проверка доступности | `health_views.py` | Маршрут `/healthz` |

## Сохранение и актуальность

- Обновление покупки по ревизии, синхронизация строк и запись выбора выполняются в одной транзакции. При конфликте редактор сохраняет отдельный черновик.
- Для действий с адресной книгой переданный ID проверяется до записи. Черновик при перенаправлении связан с владельцем, покупкой и отдельным идентификатором вкладки. При устаревшей ревизии восстановление создаёт конфликт покупки.
- Поиск по сети получает тикет. Запись результата и замены сверяется с владельцем, ревизией и состоянием запроса. Для поиска аналогов актуальность проверяется также после сетевого вызова.
- Перед подтверждением передачи действуют проверки актуальности выдачи и состава. Сервис защищает от повторной отправки, сохранённая ссылка привязана к сессии.

## Python-ядро

| Файл | Назначение |
|---|---|
| `agregatorik/model.py` | Разбор списка, потребности и предложения, корзина, расчёты в копейках |
| `agregatorik/service.py` | Операции `Market`, поиск, сравнение и работа с продавцами |
| `agregatorik/stores.py` | Клиенты магазинов, транспорт MCP и форматы данных |
| `agregatorik/chat.py`, `storage.py`, `__main__.py` в `agregatorik/` | Состояние диалога, хранение и точки входа Telegram и консоли |
| `agregatorik/miniapp.py` и `agregatorik/web/` | Сервер и клиент Telegram Mini App |

## Проверки

Запускайте `bash scripts/check.sh` из корня репозитория в WSL. Скрипт выполняет общий unittest, проверку миграций Django, тесты сценариев `case_*.py`, тесты JavaScript и `git diff --check`.

Для проверки отдельных сценариев смотрите `site/storefront/tests/case_guest.py` и `case_accounts.py` для покупки и адресной книги, `case_store_search_requests.py` и `case_live_substitutes.py` для живой выдачи, `case_seller_handoff.py` для передачи. Остальные проверки по типу правки перечислены в [[PLAN#Проверка каждой задачи|PLAN]].
