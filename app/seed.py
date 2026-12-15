"""Генератор тестовых данных для сервиса kirill_ismailov_support (Вариант 2)."""
import argparse
import asyncio
import os
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg

CATEGORIES = [
    ("vpn", "Доступ и VPN", 60),
    ("db_access", "Доступ к базам данных", 120),
    ("workstation", "Рабочее место и ОС", 240),
    ("mail", "Корпоративная почта", 90),
    ("network", "Корпоративная сеть", 60),
    ("printer", "Печать и оргтехника", 360),
    ("erp", "Учётная система ERP", 180),
    ("security", "Информационная безопасность", 45),
    ("software", "Установка ПО", 480),
    ("telephony", "Корпоративная телефония", 180),
]

DEPARTMENTS = [
    "Отдел разработки", "Отдел тестирования", "Отдел сопровождения",
    "Отдел информационной безопасности", "Отдел маркетинга",
    "Бухгалтерия", "Отдел кадров", "Отдел закупок", "Юридический отдел", "Служба поддержки",
]

TITLES = [
    "Не открывается VPN-соединение", "Запрос доступа к базе данных",
    "Ошибка авторизации в почте", "Зависает рабочая станция",
    "Нет доступа к сетевой папке", "Проблема с печатью документов",
    "Ошибка выгрузки отчёта ERP", "Блокировка учётной записи",
    "Установка клиентского ПО", "Не работает IP-телефон",
]


def dsn_from_env() -> str:
    url = os.environ.get("SYNC_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        return "postgresql://app:changeme@db:5432/kirill_ismailov"
    return url.replace("postgresql+asyncpg://", "postgresql://")


async def seed(mode: str) -> None:
    rng = random.Random(42)
    if mode == "small":
        n_users, n_tickets, n_comments = 100, 300, 900
    else:
        n_users, n_tickets, n_comments = 500, 3000, 9000

    conn = await asyncpg.connect(dsn_from_env())
    try:
        schema_sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
        await conn.execute(schema_sql)
        await conn.execute("TRUNCATE comments, tickets, categories, users RESTART IDENTITY CASCADE")
        # Truncate optional DZ3 tables if present
        for tbl in ("ticket_notifications", "category_summary_cache"):
            has_tbl = await conn.fetchval(f"SELECT to_regclass('public.{tbl}') IS NOT NULL")
            if has_tbl:
                await conn.execute(f"TRUNCATE {tbl} RESTART IDENTITY CASCADE")

        # 1. Categories
        await conn.copy_records_to_table(
            "categories",
            columns=["code", "name", "sla_minutes"],
            records=CATEGORIES,
        )

        # 2. Users (support_lead + staff + requesters)
        users_rec = [
            ("support_lead", "changeme", "Исмаилов Кирилл (Служба поддержки)", "support", "Служба поддержки"),
            ("admin", "changeme", "Администратор системы", "admin", "Служба поддержки"),
            ("user_demo", "changeme", "Соколов Алексей", "requester", "Отдел маркетинга"),
        ]
        for i in range(4, n_users + 1):
            role = "support" if i <= max(20, n_users // 50) else "requester"
            dept = "Служба поддержки" if role == "support" else DEPARTMENTS[i % len(DEPARTMENTS)]
            users_rec.append((f"user_{i}", "changeme", f"Сотрудник №{i}", role, dept))

        await conn.copy_records_to_table(
            "users",
            columns=["login", "password", "full_name", "role", "department"],
            records=users_rec,
        )

        # 3. Tickets
        now = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)
        staff_ids = [1, 2] + list(range(4, max(20, n_users // 50) + 1))
        tickets_rec = []
        created_list = []
        status_list = []
        cat_sla = {idx + 1: sla for idx, (_, _, sla) in enumerate(CATEGORIES)}

        for tid in range(1, n_tickets + 1):
            uid = rng.randint(3, n_users)
            cid = rng.randint(1, len(CATEGORIES))
            age_min = rng.randint(60, 60 * 24 * 90)
            created_at = now - timedelta(minutes=age_min)
            r = rng.random()
            if r < 0.22:
                st = "new"
                closed_at = None
            elif r < 0.45:
                st = "in_progress"
                closed_at = None
            else:
                st = "closed"
                closed_at = created_at + timedelta(minutes=rng.randint(30, min(age_min, 2400)))
            title = f"{TITLES[(tid - 1) % len(TITLES)]} #{tid}"
            body = f"Подробное описание обращения #{tid} в категории {cid}."
            tickets_rec.append((uid, cid, st, title, body, created_at, closed_at))
            created_list.append((created_at, cid))
            status_list.append(st)

        await conn.copy_records_to_table(
            "tickets",
            columns=["author_id", "category_id", "status", "title", "body", "created_at", "closed_at"],
            records=tickets_rec,
        )

        # 4. Comments (~3 per ticket: mix of requester & staff replies, some violating SLA)
        comments_rec = []
        per_ticket = n_comments // n_tickets
        for tid in range(1, n_tickets + 1):
            c_at, cid = created_list[tid - 1]
            sla = cat_sla[cid]
            st = status_list[tid - 1]
            # First comment from requester
            comments_rec.append((tid, rng.randint(3, n_users), False, "Уточнение деталей заявки", c_at + timedelta(minutes=5)))
            # Staff reply for most non-new tickets (about 25% exceed SLA)
            if st != "new" or rng.random() < 0.35:
                delay = rng.randint(sla + 10, sla + 300) if rng.random() < 0.28 else rng.randint(5, max(6, sla - 5))
                comments_rec.append((tid, rng.choice(staff_ids), True, "Принято в работу инженером поддержки", c_at + timedelta(minutes=delay)))
            else:
                comments_rec.append((tid, rng.randint(3, n_users), False, "Ожидаю ответа специалиста", c_at + timedelta(minutes=20)))
            if per_ticket >= 3:
                comments_rec.append((tid, rng.choice(staff_ids), True, "Обновление статуса по обращению", c_at + timedelta(minutes=sla + 60)))

        await conn.copy_records_to_table(
            "comments",
            columns=["ticket_id", "author_id", "is_staff", "body", "created_at"],
            records=comments_rec,
        )
        await conn.execute("ANALYZE users, categories, tickets, comments")
        has_cache = await conn.fetchval("SELECT to_regclass('public.category_summary_cache') IS NOT NULL")
        if has_cache:
            await conn.execute(
                """
                WITH first_replies AS (
                    SELECT ticket_id, MIN(created_at) AS first_reply_at
                      FROM comments
                     WHERE is_staff = TRUE
                     GROUP BY ticket_id
                )
                INSERT INTO category_summary_cache (
                    category_id, category_name, sla_minutes,
                    open_tickets, total_tickets, violated_tickets, violated_share_pct, updated_at
                )
                SELECT cat.id,
                       cat.name,
                       cat.sla_minutes,
                       COUNT(t.id) FILTER (WHERE t.status <> 'closed'),
                       COUNT(t.id),
                       COUNT(t.id) FILTER (
                           WHERE (
                               fr.first_reply_at IS NOT NULL
                               AND fr.first_reply_at >= t.created_at
                               AND ROUND((EXTRACT(EPOCH FROM (fr.first_reply_at - t.created_at)) / 60.0)::numeric, 1) > cat.sla_minutes
                           ) OR (
                               (fr.first_reply_at IS NULL OR fr.first_reply_at < t.created_at)
                               AND now() >= t.created_at
                               AND (EXTRACT(EPOCH FROM (now() - t.created_at)) / 60.0) > cat.sla_minutes
                           )
                       ),
                       CASE WHEN COUNT(t.id) > 0 THEN
                           ROUND(
                               (COUNT(t.id) FILTER (
                                   WHERE (
                                       fr.first_reply_at IS NOT NULL
                                       AND fr.first_reply_at >= t.created_at
                                       AND ROUND((EXTRACT(EPOCH FROM (fr.first_reply_at - t.created_at)) / 60.0)::numeric, 1) > cat.sla_minutes
                                   ) OR (
                                       (fr.first_reply_at IS NULL OR fr.first_reply_at < t.created_at)
                                       AND now() >= t.created_at
                                       AND (EXTRACT(EPOCH FROM (now() - t.created_at)) / 60.0) > cat.sla_minutes
                                   )
                               ) * 100.0 / COUNT(t.id))::numeric, 1
                           )::double precision
                       ELSE 0.0 END,
                       now()
                  FROM categories cat
                  LEFT JOIN tickets t ON t.category_id = cat.id
                  LEFT JOIN first_replies fr ON fr.ticket_id = t.id
                 GROUP BY cat.id, cat.name, cat.sla_minutes
                 ORDER BY cat.id
                """
            )
            await conn.execute("ANALYZE category_summary_cache")
        print(f"Seeded mode={mode}: users={n_users}, categories={len(CATEGORIES)}, tickets={n_tickets}, comments={len(comments_rec)}")
    finally:
        await conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["small", "work"], default="work")
    args = parser.parse_args()
    asyncio.run(seed(args.mode))
