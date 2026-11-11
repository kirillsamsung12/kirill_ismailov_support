"""Веб-сервис учёта заявок в службу поддержки (Вариант 2, kirill_ismailov)."""
import time
from datetime import datetime, timezone
from fastapi import FastAPI, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
import os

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
engine = create_async_engine(DATABASE_URL, pool_size=10, max_overflow=10)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

app = FastAPI(title="kirill_ismailov Support Desk Service")


@app.middleware("http")
async def timing_middleware(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    response.headers["X-Response-Time-ms"] = f"{elapsed_ms:.1f}"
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
                SELECT t.id, t.author_id, t.category_id, t.status, t.title, t.created_at, t.closed_at
                  FROM tickets t
                 WHERE {clause}
                 ORDER BY t.created_at DESC, t.id DESC
                 LIMIT :limit OFFSET :offset
                """
            ),
            params,
        )
    ).mappings().all()

    items = []
    for r in rows:
        author = (
            await session.execute(
                text("SELECT id, full_name, department FROM users WHERE id = :id"),
                {"id": r["author_id"]},
            )
        ).mappings().first()
        category = (
            await session.execute(
                text("SELECT id, name, sla_minutes FROM categories WHERE id = :id"),
                {"id": r["category_id"]},
            )
        ).mappings().first()
        items.append({**dict(r), "author": dict(author), "category": dict(category)})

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
            text("SELECT * FROM tickets WHERE id = :id"),
            {"id": ticket_id},
        )
    ).mappings().first()
    if not ticket:
        raise HTTPException(status_code=404, detail="Заявка не найдена")

    author = (
        await session.execute(
            text("SELECT id, login, full_name, department FROM users WHERE id = :id"),
            {"id": ticket["author_id"]},
        )
    ).mappings().first()
    category = (
        await session.execute(
            text("SELECT id, code, name, sla_minutes FROM categories WHERE id = :id"),
            {"id": ticket["category_id"]},
        )
    ).mappings().first()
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
        category["sla_minutes"],
        datetime.now(timezone.utc),
    )

    return {
        **dict(ticket),
        "author": dict(author),
        "category": dict(category),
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
    return dict(row)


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
            text("SELECT id, status, created_at, category_id FROM tickets WHERE id = :id"),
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
            text("SELECT id, status FROM tickets WHERE id = :id"),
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
    categories = (
        await session.execute(text("SELECT id, code, name, sla_minutes FROM categories ORDER BY id"))
    ).mappings().all()

    now_utc = datetime.now(timezone.utc)
    report = []
    for cat in categories:
        tickets = (
            await session.execute(
                text(
                    """
                    SELECT t.id, t.status, t.created_at,
                           (SELECT MIN(c.created_at) FROM comments c WHERE c.ticket_id = t.id AND c.is_staff = TRUE) AS first_reply_at
                      FROM tickets t
                     WHERE t.category_id = :cid
                    """
                ),
                {"cid": cat["id"]},
            )
        ).mappings().all()
        total_cnt = len(tickets)
        open_cnt = 0
        violated_cnt = 0
        for t in tickets:
            if t["status"] != "closed":
                open_cnt += 1
            staff_times = [t["first_reply_at"]] if t["first_reply_at"] else []
            if is_sla_violated(t["created_at"], staff_times, cat["sla_minutes"], now_utc):
                violated_cnt += 1
        share = round((violated_cnt * 100.0 / total_cnt), 1) if total_cnt else 0.0
        report.append(
            {
                "category_id": cat["id"],
                "category_name": cat["name"],
                "sla_minutes": cat["sla_minutes"],
                "open_tickets": open_cnt,
                "total_tickets": total_cnt,
                "violated_tickets": violated_cnt,
                "violated_share_pct": share,
            }
        )
    return {"prefix": "kirill_ismailov", "categories": report}
