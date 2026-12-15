CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    login VARCHAR(64) NOT NULL UNIQUE,
    password VARCHAR(64) NOT NULL,
    full_name VARCHAR(128) NOT NULL,
    role VARCHAR(32) NOT NULL DEFAULT 'requester',
    department VARCHAR(96) NOT NULL
);

CREATE TABLE IF NOT EXISTS categories (
    id SERIAL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE,
    name VARCHAR(96) NOT NULL,
    sla_minutes INTEGER NOT NULL CHECK (sla_minutes > 0)
);

CREATE TABLE IF NOT EXISTS tickets (
    id SERIAL PRIMARY KEY,
    author_id INTEGER NOT NULL REFERENCES users(id),
    category_id INTEGER NOT NULL REFERENCES categories(id),
    status VARCHAR(24) NOT NULL DEFAULT 'new',
    title VARCHAR(200) NOT NULL,
    body TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at TIMESTAMPTZ NULL
);

CREATE TABLE IF NOT EXISTS comments (
    id SERIAL PRIMARY KEY,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id),
    author_id INTEGER NOT NULL REFERENCES users(id),
    is_staff BOOLEAN NOT NULL DEFAULT FALSE,
    body TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Таблицы шага 3.2 (Вариант 2: очередь сообщений, уведомления и фоновая сводка)
CREATE TABLE IF NOT EXISTS ticket_notifications (
    id SERIAL PRIMARY KEY,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    event_key VARCHAR(128) NOT NULL UNIQUE,
    recipient VARCHAR(160) NOT NULL,
    subject VARCHAR(256) NOT NULL,
    message TEXT NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'delivered',
    delivery_mode VARCHAR(16) NOT NULL DEFAULT 'queue',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS category_summary_cache (
    category_id INTEGER PRIMARY KEY REFERENCES categories(id) ON DELETE CASCADE,
    category_name VARCHAR(96) NOT NULL,
    sla_minutes INTEGER NOT NULL,
    open_tickets INTEGER NOT NULL DEFAULT 0,
    total_tickets INTEGER NOT NULL DEFAULT 0,
    violated_tickets INTEGER NOT NULL DEFAULT 0,
    violated_share_pct DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    last_ticket_id INTEGER NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Индексы, добавленные на шаге 2 (работа с БД)
CREATE INDEX IF NOT EXISTS idx_comments_ticket_staff
    ON comments (ticket_id, created_at)
    WHERE is_staff = TRUE;

CREATE INDEX IF NOT EXISTS idx_comments_ticket_created
    ON comments (ticket_id, created_at, id);

CREATE INDEX IF NOT EXISTS idx_tickets_category_status
    ON tickets (category_id, status);

CREATE INDEX IF NOT EXISTS idx_tickets_created_desc
    ON tickets (created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_notifications_ticket_id
    ON ticket_notifications (ticket_id, created_at DESC);
