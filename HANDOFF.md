# FinControl Bank — передача проекта

Обновлено: 27.11.2026.

## Очистка зависимостей

Dockerfile и Compose больше не используют тесты и тестовую инициализацию БД. requirements.lock содержит только runtime-зависимости; pytest/httpx отсутствуют в образе. Создание демоданных работает через urllib и HTTP API. README сокращён до запуска и использования. Сборка проверена, /health/ready отвечает ready, существующие счета читаются.

При актуальной проверке 27.11.2026 каталог уже очищен: tests, .venv, .pytest_cache, fincontrol_bank.egg-info, docker и uv.lock на диске отсутствуют. Повторное удаление здесь не выполнялось. Предыдущая запись о заблокированном удалении описывала более раннее состояние. Данные PostgreSQL, локальные ключи и банковский код не менялись.

## Результат

Реализован самостоятельный симулятор банка: FastAPI, PostgreSQL, миграции Alembic, Docker Compose. Интеграция FinControl и инструменты ИИ в проект не входят.

Поддерживаются независимые клиенты с API-ключами, счета RUB/BYN/USD/EUR, закрытие пустых счетов, переводы внутри банка, обмен по расчёту с фиксацией курса на 60 секунд, история и выписки JSON. Денежные команды защищены от повторного исполнения; проводки неизменяемы и сбалансированы по валютам. Административный API управляет клиентами, ключами, курсами и тестовыми пополнениями. Сценарии сбоев и сброс требуют тестового режима.

## Текущее состояние

- Docker Desktop запущен; Compose-проект `fincontrol-bank`, контейнеры API и PostgreSQL работают.
- API: http://127.0.0.1:8000; Swagger: http://127.0.0.1:8000/docs; OpenAPI: http://127.0.0.1:8000/openapi.json.
- Локальные секреты находятся в игнорируемом `.env`, ключи демоклиентов — в игнорируемом `demo-credentials.json`. Значения сюда не копировать.
- Демоданные: два клиента, по четыре счёта, пополнения, платёж и обмен. При проверке RUB-счёт первого клиента имел 7850.00 RUB; это снимок, состояние может измениться.
- PostgreSQL опубликован на 127.0.0.1:55432. Основная БД `bank`, тестовая `bank_test`; независимая проверка использовала `bank_review_test`.

## Проверено координатором

- 26 интеграционных тестов успешно выполнены на отдельной настоящей PostgreSQL-базе.
- Дополнительно агент подтвердил 26 успешных тестов внутри Docker через профиль `test`.
- Миграция с пустой схемы, откат и повторное применение; Alembic не обнаружил расхождений моделей и схемы.
- Живой HTTP API: готовность, счета демоклиента, операции, выписка, совпадение остатка; OpenAPI содержит строковый тип суммы и схему выписки.
- Известное предупреждение тестовой среды: Starlette сообщает об устаревании адаптера TestClient/httpx; тесты проходят.

## Следующий шаг

Использовать README.md и OpenAPI как контракт для будущего сервиса. Полномочия ИИ, подтверждения пользователя и инструменты агента проектировать отдельно по поручению Егора. Без отдельного поручения эти компоненты не реализовывать.

Реализация: агент `/root/bank_implementation`; независимая проверка и координация: `/root`.


## FX rates update (2026-11-29)

- Hard-coded demo RUB coefficients were removed from the FX calculation path.
- Official NBRB `periodicity=0` feed is now the source of truth.
- All rates are normalized to BYN per one currency unit using `Cur_Scale`.
- Cross-rate formula applies source-currency cashless buy spread and destination-currency cashless sell spread.
- Cash and cashless spread fields are stored separately; the current account-to-account exchange uses cashless policy.
- Quotes persist source, rate date, and both applied spreads.
- The API fails closed when official rates cannot be fetched or exceed `FX_MAX_RATE_AGE_DAYS`.
- Existing demo balances and ledger entries are not changed by migration `0002`; old fake FX rate values are invalidated and refreshed from NBRB on the first rates/quote request.
