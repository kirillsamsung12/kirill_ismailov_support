# Сервис учёта заявок в службу поддержки (`kirill_ismailov`)

Принимает обращения пользователей по категориям, ведёт заявки по статусам (`new` → `in_progress` → `closed`), хранит переписку в виде комментариев и рассчитывает фактический срок реакции (время от создания заявки до первого ответа сотрудника поддержки) в сравнении с нормативом SLA категории. Формирует сводку по числу открытых заявок и доле обращений с нарушением норматива реакции по каждой категории. Учебный сервис курсовой работы по дисциплине «Оптимизация клиент-серверных приложений» (Вариант 2, префикс `kirill_ismailov`).

## Требования

- Python 3.12.7;
- PostgreSQL 16;
- Docker 27.x и Docker Compose v2;
- k6 v0.54.0 (для нагрузочного испытания во втором домашнем задании);
- py-spy 0.3.14 (для профилирования под нагрузкой).

## Установка и запуск

    git clone https://github.com/kirillsamsung12/kirill_ismailov_support.git
    cd kirill_ismailov_support
    cp .env.example .env
    docker compose up -d --build
    docker compose exec app python -m app.seed --mode small
    docker compose exec app pytest

Для наполнения базы данных рабочим объёмом (3 000 пользователей, 10 категорий, 60 000 заявок, 180 000 комментариев):

    docker compose exec app python -m app.seed --mode work

## Переменные окружения

| Переменная | Назначение | Пример |
|---|---|---|
| `DATABASE_URL` | строка подключения к базе данных PostgreSQL | `postgresql+asyncpg://app:changeme@db:5432/kirill_ismailov` |
| `SYNC_DATABASE_URL` | строка подключения для генератора данных и `sloi.py` | `postgresql://app:changeme@db:5432/kirill_ismailov` |
| `APP_PORT` | внешний порт HTTP-сервиса | `18080` |
| `DB_PORT` | внешний порт СУБД PostgreSQL | `15432` |
| `APP_PREFIX` | личный префикс стенда и схемы БД | `kirill_ismailov` |

## Проверка работоспособности

Веб-интерфейс сервиса открывается по адресу `http://localhost:18080`. Учётная запись сотрудника поддержки для проверки и снятия замеров — `support_lead` / `changeme`. На главной странице доступен список заявок с фильтрацией и постраничным выводом, переход в карточку заявки и экран сводки `/summary`.

## Тесты и нагрузочные сценарии

Запуск модульных тестов бизнес-правил и операций контракта:

    docker compose exec app pytest

Снятие времени ответа операций (`load/measure.py`) и разложение времени между приложением и СУБД (`load/sloi.py`):

    python3 load/measure.py --base http://localhost:18080 --user support_lead --repeats 20
    docker compose exec app python load/sloi.py --user support_lead

Нагрузочный тест второго этапа курсовой работы размещён в файле [`load/k6_test.js`](load/k6_test.js):

    k6 run -e BASE_URL=http://localhost:18080 -e MODE=mixed -e RATE=10 -e DURATION=30s load/k6_test.js
    k6 run -e BASE_URL=http://localhost:18080 -e MODE=heavy -e RATE=2 -e DURATION=30s load/k6_test.js

## Программный интерфейс

| Метод и путь | Параметры | Ответ | Ошибки |
|---|---|---|---|
| `POST /api/login` | `login`, `password` | `200 OK`, `{"login": "...", "role": "..."}` и кука `support_session` | `401`, `422` |
| `GET /api/tickets` | `page`, `size`, `status`, `category_id`, `q` | `200 OK`, `{"items": [...], "total": N, "page": P, "size": S}` | `401`, `422` |
| `GET /api/tickets/{id}` | `id` (путь) | `200 OK`, карточка заявки, автор, категория, комментарии, `reaction_minutes`, `sla_violated` | `401`, `404` |
| `POST /api/tickets` | `category_id`, `title`, `body` | `201 Created`, созданная заявка со статусом `"new"` | `401`, `404`, `422` |
| `POST /api/tickets/{id}/comments` | `id` (путь), `body` | `201 Created`, комментарий и обновлённый расчёт реакции | `401`, `404`, `409`, `422` |
| `PATCH /api/tickets/{id}/status` | `id` (путь), `status` | `200 OK`, заявка с новым статусом (`in_progress` / `closed`) | `401`, `404`, `409`, `422` |
| `GET /api/summary` | — | `200 OK`, сводка по категориям (`open_count`, `total_count`, `violated_share_pct`) | `401` |
