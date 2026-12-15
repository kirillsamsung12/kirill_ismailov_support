"""Веб-сервис учёта заявок в службу поддержки (Вариант 2, kirill_ismailov) — Итоговая версия (SQL + RabbitMQ)."""
import html
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from .notifications import compute_summary_rows, process_ticket_created
from .queue import QueuePublisher, QUEUE_NAME
from .rules import (
    compute_reaction_minutes,
    is_sla_violated,
    can_transition_status,
    can_add_comment,
)

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+asyncpg://app:changeme@db:5432/kirill_ismailov",
)
NOTIFICATION_MODE = os.environ.get("NOTIFICATION_MODE", "queue").lower()
INSTANCE_NAME = os.environ.get("INSTANCE_NAME", "kirill_ismailov_app")

engine = create_async_engine(DATABASE_URL, pool_size=10, max_overflow=10)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
publisher = QueuePublisher()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if NOTIFICATION_MODE == "queue":
        try:
            await publisher.ensure_connected()
        except Exception:
            pass
    yield
    await publisher.close()


app = FastAPI(title="kirill_ismailov Support Desk Service", lifespan=lifespan)


@app.middleware("http")
async def timing_middleware(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    response.headers["X-Response-Time-ms"] = f"{elapsed_ms:.1f}"
    response.headers["X-Instance-Name"] = INSTANCE_NAME
    return response


async def get_session():
    async with SessionLocal() as session:
        yield session


async def require_user(request: Request, session: AsyncSession) -> dict:
    login = request.cookies.get("support_session")
    if not login:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    row = (
        await session.execute(
            text("SELECT id, login, full_name, role, department FROM users WHERE login = :l"),
            {"l": login},
        )
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=401, detail="Сессия недействительна")
    return dict(row)


class LoginInput(BaseModel):
    login: str
    password: str


class TicketCreateInput(BaseModel):
    category_id: int
    title: str
    body: str


class CommentCreateInput(BaseModel):
    body: str


class StatusPatchInput(BaseModel):
    status: str


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "prefix": "kirill_ismailov",
        "instance": INSTANCE_NAME,
        "notification_mode": NOTIFICATION_MODE,
        "queue": QUEUE_NAME,
    }


@app.post("/api/login")
async def api_login(payload: LoginInput, response: Response, session: AsyncSession = Depends(get_session)):
    row = (
        await session.execute(
            text("SELECT id, login, full_name, role FROM users WHERE login = :l AND password = :p"),
            {"l": payload.login, "p": payload.password},
        )
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=401, detail="Неверный логин или пароль")
    response.set_cookie("support_session", row["login"], httponly=True)
    return dict(row)


@app.get("/api/tickets")
async def api_tickets_list(
    request: Request,
    page: int = 1,
    size: int = 25,
    status: str = "",
    category_id: int = 0,
    q: str = "",
    session: AsyncSession = Depends(get_session),
):
    await require_user(request, session)
    if page < 1 or size < 1 or size > 200:
        raise HTTPException(status_code=422, detail="Некорректные параметры страницы")

    where, params = ["1=1"], {}
    if status:
        where.append("t.status = :status")
        params["status"] = status
    if category_id:
        where.append("t.category_id = :category_id")
        params["category_id"] = category_id
    if q:
        where.append("t.title ILIKE :q")
        params["q"] = f"%{q}%"
    clause = " AND ".join(where)

    total = (
        await session.execute(text(f"SELECT count(*) FROM tickets t WHERE {clause}"), params)
    ).scalar_one()

    params["limit"] = size
    params["offset"] = (page - 1) * size
    rows = (
        await session.execute(
            text(
                f"""
                SELECT t.id, t.author_id, t.category_id, t.status, t.title, t.created_at, t.closed_at,
                       u.full_name AS author_full_name, u.department AS author_department,
                       c.name AS category_name, c.sla_minutes AS category_sla_minutes
                  FROM tickets t
                  JOIN users u ON u.id = t.author_id
                  JOIN categories c ON c.id = t.category_id
                 WHERE {clause}
                 ORDER BY t.created_at DESC, t.id DESC
                 LIMIT :limit OFFSET :offset
                """
            ),
            params,
        )
    ).mappings().all()

    items = [
        {
            "id": r["id"],
            "author_id": r["author_id"],
            "category_id": r["category_id"],
            "status": r["status"],
            "title": r["title"],
            "created_at": r["created_at"],
            "closed_at": r["closed_at"],
            "author": {
                "id": r["author_id"],
                "full_name": r["author_full_name"],
                "department": r["author_department"],
            },
            "category": {
                "id": r["category_id"],
                "name": r["category_name"],
                "sla_minutes": r["category_sla_minutes"],
            },
        }
        for r in rows
    ]
    return {"items": items, "total": total, "page": page, "size": size}


@app.get("/api/tickets/{ticket_id}")
async def api_ticket_detail(
    ticket_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    await require_user(request, session)
    ticket = (
        await session.execute(
            text(
                """
                SELECT t.*,
                       u.login AS author_login, u.full_name AS author_full_name, u.department AS author_department,
                       c.code AS category_code, c.name AS category_name, c.sla_minutes AS category_sla_minutes
                  FROM tickets t
                  JOIN users u ON u.id = t.author_id
                  JOIN categories c ON c.id = t.category_id
                 WHERE t.id = :id
                """
            ),
            {"id": ticket_id},
        )
    ).mappings().first()
    if not ticket:
        raise HTTPException(status_code=404, detail="Заявка не найдена")

    comments = (
        await session.execute(
            text(
                """
                SELECT c.id, c.author_id, u.full_name AS author_name, c.is_staff, c.body, c.created_at
                  FROM comments c
                  JOIN users u ON u.id = c.author_id
                 WHERE c.ticket_id = :tid
                 ORDER BY c.created_at ASC, c.id ASC
                """
            ),
            {"tid": ticket_id},
        )
    ).mappings().all()

    staff_times = [c["created_at"] for c in comments if c["is_staff"]]
    reaction_min = compute_reaction_minutes(ticket["created_at"], staff_times)
    violated = is_sla_violated(
        ticket["created_at"],
        staff_times,
        ticket["category_sla_minutes"],
        datetime.now(timezone.utc),
    )

    return {
        "id": ticket["id"],
        "author_id": ticket["author_id"],
        "category_id": ticket["category_id"],
        "status": ticket["status"],
        "title": ticket["title"],
        "body": ticket["body"],
        "created_at": ticket["created_at"],
        "closed_at": ticket["closed_at"],
        "author": {
            "id": ticket["author_id"],
            "login": ticket["author_login"],
            "full_name": ticket["author_full_name"],
            "department": ticket["author_department"],
        },
        "category": {
            "id": ticket["category_id"],
            "code": ticket["category_code"],
            "name": ticket["category_name"],
            "sla_minutes": ticket["category_sla_minutes"],
        },
        "comments": [dict(c) for c in comments],
        "reaction_minutes": reaction_min,
        "sla_violated": violated,
    }


@app.post("/api/tickets", status_code=201)
async def api_ticket_create(
    payload: TicketCreateInput,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = await require_user(request, session)
    if not payload.title.strip() or not payload.body.strip():
        raise HTTPException(status_code=422, detail="Заголовок и описание обязательны")
    cat = (
        await session.execute(
            text("SELECT id, name, sla_minutes FROM categories WHERE id = :id"),
            {"id": payload.category_id},
        )
    ).mappings().first()
    if not cat:
        raise HTTPException(status_code=404, detail="Категория не найдена")

    row = (
        await session.execute(
            text(
                """
                INSERT INTO tickets (author_id, category_id, status, title, body)
                VALUES (:uid, :cid, 'new', :title, :body)
                RETURNING id, author_id, category_id, status, title, body, created_at
                """
            ),
            {
                "uid": user["id"],
                "cid": payload.category_id,
                "title": payload.title.strip(),
                "body": payload.body.strip(),
            },
        )
    ).mappings().first()
    await session.commit()

    ticket_id = int(row["id"])
    event_key = f"ticket_created:{ticket_id}"
    if NOTIFICATION_MODE == "queue":
        await publisher.publish(
            {
                "event_key": event_key,
                "event_type": "ticket.created",
                "ticket_id": ticket_id,
                "category_id": payload.category_id,
                "prefix": "kirill_ismailov",
            }
        )
        notif_state = "queued"
    else:
        await process_ticket_created(
            session,
            ticket_id=ticket_id,
            event_key=event_key,
            delivery_mode="sync",
        )
        notif_state = "delivered"

    res = dict(row)
    res["event_key"] = event_key
    res["notification_status"] = notif_state
    return res


@app.get("/api/tickets/{ticket_id}/notifications")
async def api_ticket_notifications(
    ticket_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    await require_user(request, session)
    rows = (
        await session.execute(
            text(
                """
                SELECT id, ticket_id, event_key, recipient, subject, message, status, delivery_mode, created_at
                  FROM ticket_notifications
                 WHERE ticket_id = :tid
                 ORDER BY id ASC
                """
            ),
            {"tid": ticket_id},
        )
    ).mappings().all()
    return {
        "prefix": "kirill_ismailov",
        "ticket_id": ticket_id,
        "count": len(rows),
        "notifications": [dict(r) for r in rows],
    }


@app.post("/api/tickets/{ticket_id}/comments", status_code=201)
async def api_comment_create(
    ticket_id: int,
    payload: CommentCreateInput,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = await require_user(request, session)
    ticket = (
        await session.execute(
            text("SELECT id, status, created_at, category_id FROM tickets WHERE id = :id FOR UPDATE"),
            {"id": ticket_id},
        )
    ).mappings().first()
    if not ticket:
        raise HTTPException(status_code=404, detail="Заявка не найдена")
    if not can_add_comment(ticket["status"], payload.body):
        if ticket["status"] == "closed":
            raise HTTPException(status_code=409, detail="Нельзя комментировать закрытую заявку")
        raise HTTPException(status_code=422, detail="Текст комментария пуст")

    is_staff = user["role"] in ("support", "admin")
    row = (
        await session.execute(
            text(
                """
                INSERT INTO comments (ticket_id, author_id, is_staff, body)
                VALUES (:tid, :uid, :staff, :body)
                RETURNING id, ticket_id, author_id, is_staff, body, created_at
                """
            ),
            {"tid": ticket_id, "uid": user["id"], "staff": is_staff, "body": payload.body.strip()},
        )
    ).mappings().first()
    await session.commit()
    return dict(row)


@app.patch("/api/tickets/{ticket_id}/status")
async def api_ticket_status(
    ticket_id: int,
    payload: StatusPatchInput,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    await require_user(request, session)
    ticket = (
        await session.execute(
            text("SELECT id, status FROM tickets WHERE id = :id FOR UPDATE"),
            {"id": ticket_id},
        )
    ).mappings().first()
    if not ticket:
        raise HTTPException(status_code=404, detail="Заявка не найдена")
    if not can_transition_status(ticket["status"], payload.status):
        raise HTTPException(status_code=409, detail="Недопустимый переход статуса")

    closed_at = datetime.now(timezone.utc) if payload.status == "closed" else None
    row = (
        await session.execute(
            text(
                """
                UPDATE tickets
                   SET status = :st, closed_at = COALESCE(:closed_at, closed_at)
                 WHERE id = :id
                RETURNING id, status, closed_at
                """
            ),
            {"st": payload.status, "closed_at": closed_at, "id": ticket_id},
        )
    ).mappings().first()
    await session.commit()
    return dict(row)


@app.get("/api/summary")
async def api_summary(request: Request, session: AsyncSession = Depends(get_session)):
    await require_user(request, session)
    report = await compute_summary_rows(session)
    return {"prefix": "kirill_ismailov", "categories": report}


@app.get("/api/summary/cached")
async def api_summary_cached(request: Request, session: AsyncSession = Depends(get_session)):
    await require_user(request, session)
    rows = (
        await session.execute(
            text(
                """
                SELECT category_id, category_name, sla_minutes, open_tickets,
                       total_tickets, violated_tickets, violated_share_pct,
                       last_ticket_id, updated_at
                  FROM category_summary_cache
                 ORDER BY category_id
                """
            )
        )
    ).mappings().all()
    return {"prefix": "kirill_ismailov", "categories": [dict(r) for r in rows]}


# ---------- Веб-интерфейс службы поддержки (для наглядной проверки в браузере) ----------

BASE_CSS = """
body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif;
       background: #f5f7fa; color: #1b2430; margin: 0; padding: 0; }
header { background: #1e293b; color: #ffffff; padding: 14px 28px; display: flex; justify-content: space-between; align-items: center; }
header h1 { margin: 0; font-size: 18px; font-weight: 600; }
header nav a { color: #cbd5e1; text-decoration: none; margin-left: 18px; font-size: 14px; }
header nav a:hover { color: #ffffff; }
main { max-width: 1020px; margin: 24px auto; padding: 0 20px 40px; }
.card { background: #ffffff; border: 1px solid #d8dee6; border-radius: 6px; padding: 20px 24px; margin-bottom: 18px; }
.card h2 { margin: 0 0 12px; font-size: 17px; color: #0f172a; border-bottom: 1px solid #e2e8f0; padding-bottom: 8px; }
.meta-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px 20px; font-size: 14px; margin-bottom: 12px; }
.meta-label { color: #64748b; font-size: 12px; text-transform: uppercase; letter-spacing: 0.03em; }
.meta-val { font-weight: 600; margin-top: 2px; }
.badge { display: inline-block; padding: 2px 9px; border-radius: 12px; font-size: 12px; font-weight: 600; }
.badge-new { background: #dbeafe; color: #1d4ed8; }
.badge-ok { background: #dcfce7; color: #15803d; }
.badge-info { background: #f1f5f9; color: #334155; border: 1px solid #cbd5e1; }
table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
th, td { border: 1px solid #d8dee6; padding: 8px 10px; text-align: left; }
th { background: #f1f5f9; font-weight: 600; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12.5px; }
.note-box { background: #f8fafc; border-left: 4px solid #0284c7; padding: 10px 14px; font-size: 13.5px; margin-top: 10px; }
"""


@app.get("/", response_class=HTMLResponse)
async def ui_index(request: Request, session: AsyncSession = Depends(get_session)):
    rows = (
        await session.execute(
            text(
                """
                SELECT t.id, t.title, t.status, t.created_at,
                       u.full_name AS author_name, c.name AS category_name
                  FROM tickets t
                  JOIN users u ON u.id = t.author_id
                  JOIN categories c ON c.id = t.category_id
                 ORDER BY t.id DESC
                 LIMIT 20
                """
            )
        )
    ).mappings().all()
    trs = []
    for r in rows:
        trs.append(
            f"<tr><td><a href='/ui/tickets/{r['id']}'>#{r['id']}</a></td>"
            f"<td>{html.escape(r['title'])}</td>"
            f"<td>{html.escape(r['category_name'])}</td>"
            f"<td>{html.escape(r['author_name'])}</td>"
            f"<td><span class='badge badge-new'>{html.escape(r['status'])}</span></td></tr>"
        )
    page = f"""<!doctype html><html lang='ru'><head><meta charset='utf-8'>
    <title>kirill_ismailov — Служба поддержки</title><style>{BASE_CSS}</style></head>
    <body>
    <header><h1>Служба поддержки — стенд kirill_ismailov (Вариант 2)</h1>
    <nav><a href='/'>Заявки</a><a href='/ui/summary'>Сводка SLA</a></nav></header>
    <main><div class='card'><h2>Последние обращения</h2>
    <table><thead><tr><th>№</th><th>Тема</th><th>Категория</th><th>Автор</th><th>Статус</th></tr></thead>
    <tbody>{''.join(trs)}</tbody></table></div></main></body></html>"""
    return HTMLResponse(page)


@app.get("/ui/tickets/{ticket_id}", response_class=HTMLResponse)
async def ui_ticket_detail(ticket_id: int, request: Request, session: AsyncSession = Depends(get_session)):
    ticket = (
        await session.execute(
            text(
                """
                SELECT t.id, t.title, t.body, t.status, t.created_at, t.category_id,
                       u.login AS author_login, u.full_name AS author_name, u.department,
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
        raise HTTPException(status_code=404, detail="Заявка не найдена")

    notifs = (
        await session.execute(
            text(
                """
                SELECT id, event_key, recipient, subject, message, status, delivery_mode, created_at
                  FROM ticket_notifications
                 WHERE ticket_id = :tid
                 ORDER BY id ASC
                """
            ),
            {"tid": ticket_id},
        )
    ).mappings().all()

    cache_row = (
        await session.execute(
            text(
                """
                SELECT category_name, open_tickets, total_tickets, violated_tickets,
                       violated_share_pct, last_ticket_id, updated_at
                  FROM category_summary_cache
                 WHERE category_id = :cid
                """
            ),
            {"cid": ticket["category_id"]},
        )
    ).mappings().first()

    notif_rows_html = []
    for n in notifs:
        ts = n["created_at"].strftime("%Y-%m-%d %H:%M:%S UTC")
        notif_rows_html.append(
            f"<tr><td>#{n['id']}</td>"
            f"<td class='mono'>{html.escape(n['event_key'])}</td>"
            f"<td>{html.escape(n['recipient'])}</td>"
            f"<td>{html.escape(n['message'])}</td>"
            f"<td><span class='badge badge-ok'>{html.escape(n['status'])} ({html.escape(n['delivery_mode'])})</span></td>"
            f"<td class='mono'>{ts}</td></tr>"
        )
    if not notif_rows_html:
        notif_rows_html.append("<tr><td colspan='6'>Уведомление ещё не доставлено фоновым обработчиком.</td></tr>")

    summary_html = ""
    if cache_row:
        upd = cache_row["updated_at"].strftime("%Y-%m-%d %H:%M:%S UTC")
        summary_html = (
            f"<div class='card'><h2>Обновлённая сводка категории (таблица category_summary_cache)</h2>"
            f"<table><thead><tr><th>Категория</th><th>Открыто</th><th>Всего заявок</th>"
            f"<th>Нарушений SLA</th><th>Доля SLA, %</th><th>Последняя обработанная заявка</th><th>Обновлено</th></tr></thead>"
            f"<tbody><tr><td>{html.escape(cache_row['category_name'])}</td>"
            f"<td>{cache_row['open_tickets']}</td><td>{cache_row['total_tickets']}</td>"
            f"<td>{cache_row['violated_tickets']}</td><td>{cache_row['violated_share_pct']} %</td>"
            f"<td class='mono'>#{cache_row['last_ticket_id']}</td><td class='mono'>{upd}</td></tr></tbody></table></div>"
        )

    created_ts = ticket["created_at"].strftime("%Y-%m-%d %H:%M:%S UTC")
    page = f"""<!doctype html><html lang='ru'><head><meta charset='utf-8'>
    <title>Заявка #{ticket['id']} — kirill_ismailov</title><style>{BASE_CSS}</style></head>
    <body>
    <header><h1>Служба поддержки — стенд kirill_ismailov (Вариант 2)</h1>
    <nav><a href='/'>Заявки</a><a href='/ui/summary'>Сводка SLA</a></nav></header>
    <main>
      <div class='card'>
        <h2>Карточка заявки #{ticket['id']}: {html.escape(ticket['title'])}</h2>
        <div class='meta-grid'>
          <div><div class='meta-label'>Номер заявки</div><div class='meta-val mono'>#{ticket['id']}</div></div>
          <div><div class='meta-label'>Статус</div><div class='meta-val'><span class='badge badge-new'>{html.escape(ticket['status'])}</span></div></div>
          <div><div class='meta-label'>Категория и норматив SLA</div><div class='meta-val'>{html.escape(ticket['category_name'])} ({ticket['sla_minutes']} мин)</div></div>
          <div><div class='meta-label'>Заявитель</div><div class='meta-val'>{html.escape(ticket['author_name'])} ({html.escape(ticket['author_login'])})</div></div>
          <div><div class='meta-label'>Подразделение</div><div class='meta-val'>{html.escape(ticket['department'])}</div></div>
          <div><div class='meta-label'>Создана</div><div class='meta-val mono'>{created_ts}</div></div>
        </div>
        <div class='note-box'><strong>Описание обращения:</strong> {html.escape(ticket['body'])}</div>
      </div>

      <div class='card'>
        <h2>Уведомления по заявке #{ticket['id']} (очередь RabbitMQ: <span class='mono'>{html.escape(QUEUE_NAME)}</span>)</h2>
        <p style='margin:0 0 10px;font-size:14px;'>
          Количество записей уведомлений по заявке #{ticket['id']}:
          <span class='badge badge-ok'>{len(notifs)} шт.</span>
          <span class='badge badge-info'>Ключ идемпотентности: ticket_created:{ticket['id']} (UNIQUE)</span>
        </p>
        <table>
          <thead><tr><th>ID</th><th>Ключ события</th><th>Получатель</th><th>Текст уведомления</th><th>Статус</th><th>Время обработки</th></tr></thead>
          <tbody>{''.join(notif_rows_html)}</tbody>
        </table>
      </div>
      {summary_html}
    </main></body></html>"""
    return HTMLResponse(page)


@app.get("/ui/summary", response_class=HTMLResponse)
async def ui_summary(request: Request, session: AsyncSession = Depends(get_session)):
    rows = (
        await session.execute(
            text(
                """
                SELECT category_id, category_name, sla_minutes, open_tickets,
                       total_tickets, violated_tickets, violated_share_pct,
                       last_ticket_id, updated_at
                  FROM category_summary_cache
                 ORDER BY category_id
                """
            )
        )
    ).mappings().all()
    trs = []
    for r in rows:
        upd = r["updated_at"].strftime("%Y-%m-%d %H:%M:%S UTC")
        trs.append(
            f"<tr><td>{r['category_id']}</td><td>{html.escape(r['category_name'])}</td>"
            f"<td>{r['sla_minutes']} мин</td><td>{r['open_tickets']}</td><td>{r['total_tickets']}</td>"
            f"<td>{r['violated_tickets']}</td><td>{r['violated_share_pct']} %</td><td class='mono'>{upd}</td></tr>"
        )
    page = f"""<!doctype html><html lang='ru'><head><meta charset='utf-8'>
    <title>Сводка SLA — kirill_ismailov</title><style>{BASE_CSS}</style></head>
    <body>
    <header><h1>Служба поддержки — стенд kirill_ismailov (Вариант 2)</h1>
    <nav><a href='/'>Заявки</a><a href='/ui/summary'>Сводка SLA</a></nav></header>
    <main><div class='card'><h2>Сводка по категориям и соблюдению SLA</h2>
    <table><thead><tr><th>ID</th><th>Категория</th><th>SLA</th><th>Открыто</th><th>Всего</th><th>Нарушений</th><th>Доля, %</th><th>Обновлено</th></tr></thead>
    <tbody>{''.join(trs)}</tbody></table></div></main></body></html>"""
    return HTMLResponse(page)
