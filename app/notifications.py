"""Общая логика расчёта сводки SLA и идемпотентной доставки уведомлений."""
from datetime import datetime, timezone
from typing import Optional
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

SUMMARY_SQL = """
WITH first_replies AS (
    SELECT ticket_id, MIN(created_at) AS first_reply_at
      FROM comments
     WHERE is_staff = TRUE
     GROUP BY ticket_id
)
SELECT cat.id AS category_id,
       cat.name AS category_name,
       cat.sla_minutes,
       COUNT(t.id) FILTER (WHERE t.status <> 'closed') AS open_tickets,
       COUNT(t.id) AS total_tickets,
       COUNT(t.id) FILTER (
           WHERE (
               fr.first_reply_at IS NOT NULL
               AND fr.first_reply_at >= t.created_at
               AND ROUND((EXTRACT(EPOCH FROM (fr.first_reply_at - t.created_at)) / 60.0)::numeric, 1) > cat.sla_minutes
           ) OR (
               (fr.first_reply_at IS NULL OR fr.first_reply_at < t.created_at)
               AND :now_utc >= t.created_at
               AND (EXTRACT(EPOCH FROM (:now_utc - t.created_at)) / 60.0) > cat.sla_minutes
           )
       ) AS violated_tickets
  FROM categories cat
  LEFT JOIN tickets t ON t.category_id = cat.id
  LEFT JOIN first_replies fr ON fr.ticket_id = t.id
 GROUP BY cat.id, cat.name, cat.sla_minutes
 ORDER BY cat.id
"""


async def compute_summary_rows(session: AsyncSession) -> list[dict]:
    now_utc = datetime.now(timezone.utc)
    rows = (await session.execute(text(SUMMARY_SQL), {"now_utc": now_utc})).mappings().all()
    report = []
    for r in rows:
        total_cnt = int(r["total_tickets"])
        violated_cnt = int(r["violated_tickets"])
        share = round((violated_cnt * 100.0 / total_cnt), 1) if total_cnt else 0.0
        report.append(
            {
                "category_id": int(r["category_id"]),
                "category_name": r["category_name"],
                "sla_minutes": int(r["sla_minutes"]),
                "open_tickets": int(r["open_tickets"]),
                "total_tickets": total_cnt,
                "violated_tickets": violated_cnt,
                "violated_share_pct": share,
            }
        )
    return report


async def refresh_summary_cache(session: AsyncSession, last_ticket_id: Optional[int] = None) -> list[dict]:
    """Идемпотентно пересчитывает материализованную таблицу сводки по категориям."""
    rows = await compute_summary_rows(session)
    now_utc = datetime.now(timezone.utc)
    for r in rows:
        await session.execute(
            text(
                """
                INSERT INTO category_summary_cache (
                    category_id, category_name, sla_minutes,
                    open_tickets, total_tickets, violated_tickets, violated_share_pct,
                    last_ticket_id, updated_at
                )
                VALUES (
                    :cid, :cname, :sla, :open_cnt, :total_cnt, :viol_cnt, :share, :ltid, :upd
                )
                ON CONFLICT (category_id) DO UPDATE SET
                    category_name = EXCLUDED.category_name,
                    sla_minutes = EXCLUDED.sla_minutes,
                    open_tickets = EXCLUDED.open_tickets,
                    total_tickets = EXCLUDED.total_tickets,
                    violated_tickets = EXCLUDED.violated_tickets,
                    violated_share_pct = EXCLUDED.violated_share_pct,
                    last_ticket_id = COALESCE(EXCLUDED.last_ticket_id, category_summary_cache.last_ticket_id),
                    updated_at = EXCLUDED.updated_at
                """
            ),
            {
                "cid": r["category_id"],
                "cname": r["category_name"],
                "sla": r["sla_minutes"],
                "open_cnt": r["open_tickets"],
                "total_cnt": r["total_tickets"],
                "viol_cnt": r["violated_tickets"],
                "share": r["violated_share_pct"],
                "ltid": last_ticket_id,
                "upd": now_utc,
            },
        )
    return rows


async def process_ticket_created(
    session: AsyncSession,
    ticket_id: int,
    event_key: str,
    delivery_mode: str = "queue",
) -> bool:
    """Обрабатывает событие создания заявки:
    1) Идемпотентно обновляет сводку по категориям (category_summary_cache).
    2) Идемпотентно формирует и сохраняет уведомление (ticket_notifications) по UNIQUE(event_key).
    Возвращает True, если уведомление вставлено впервые, и False при повторе события.
    """
    summary = await refresh_summary_cache(session, last_ticket_id=ticket_id)
    ticket = (
        await session.execute(
            text(
                """
                SELECT t.id, t.title, t.status, t.category_id, t.created_at,
                       u.login AS author_login, u.full_name AS author_name,
                       c.name AS category_name, c.sla_minutes
                  FROM tickets t
                  JOIN users u ON u.id = t.author_id
                  JOIN categories c ON c.id = t.category_id
                 WHERE t.id = :tid
                """
            ),
            {"tid": ticket_id},
        )
    ).mappings().first()
    if not ticket:
        return False

    cat_stat = next((x for x in summary if x["category_id"] == ticket["category_id"]), None)
    open_in_cat = cat_stat["open_tickets"] if cat_stat else 0
    total_in_cat = cat_stat["total_tickets"] if cat_stat else 0

    recipient = f"support-duty@kirill-ismailov.local (заявитель: {ticket['author_login']})"
    subject = f"[Заявка #{ticket['id']}] {ticket['title']}"
    message = (
        f"Зарегистрирована заявка #{ticket['id']} в категории «{ticket['category_name']}» "
        f"(норматив SLA: {ticket['sla_minutes']} мин). "
        f"Заявитель: {ticket['author_name']}. "
        f"Актуальная сводка категории: открытых {open_in_cat} из {total_in_cat}."
    )

    inserted = (
        await session.execute(
            text(
                """
                INSERT INTO ticket_notifications (
                    ticket_id, event_key, recipient, subject, message, status, delivery_mode
                )
                VALUES (:tid, :ek, :rec, :subj, :msg, 'delivered', :mode)
                ON CONFLICT (event_key) DO NOTHING
                RETURNING id
                """
            ),
            {
                "tid": ticket_id,
                "ek": event_key,
                "rec": recipient,
                "subj": subject,
                "msg": message,
                "mode": delivery_mode,
            },
        )
    ).first()
    await session.commit()
    return inserted is not None
