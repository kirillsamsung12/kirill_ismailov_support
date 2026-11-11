"""Чистые бизнес-правила варианта 2 (Заявки в службу поддержки)."""
from datetime import datetime
from typing import Iterable, Optional

ALLOWED_TRANSITIONS = {
    "new": {"in_progress", "closed"},
    "in_progress": {"closed"},
    "closed": set(),
}


def compute_reaction_minutes(
    ticket_created_at: datetime,
    staff_comment_times: Iterable[datetime],
) -> Optional[float]:
    """Возвращает время реакции в минутах до первого ответа сотрудника поддержки.
    Если ответов сотрудников ещё нет, возвращает None.
    """
    valid = [t for t in staff_comment_times if t >= ticket_created_at]
    if not valid:
        return None
    first_reply = min(valid)
    delta_sec = (first_reply - ticket_created_at).total_seconds()
    return round(delta_sec / 60.0, 1)


def is_sla_violated(
    ticket_created_at: datetime,
    staff_comment_times: Iterable[datetime],
    sla_minutes: int,
    now_time: Optional[datetime] = None,
) -> bool:
    """Проверяет, нарушен ли норматив реакции категории (sla_minutes).
    Если ответ сотрудника есть — сравнивает фактическое время реакции с sla_minutes.
    Если ответа ещё нет и передано текущее время now_time — проверяет, истёк ли норматив.
    """
    reaction = compute_reaction_minutes(ticket_created_at, staff_comment_times)
    if reaction is not None:
        return reaction > float(sla_minutes)
    if now_time is not None and now_time >= ticket_created_at:
        elapsed = (now_time - ticket_created_at).total_seconds() / 60.0
        return elapsed > float(sla_minutes)
    return False


def can_transition_status(current_status: str, new_status: str) -> bool:
    """Проверяет допустимость перехода статуса заявки: new -> in_progress -> closed."""
    return new_status in ALLOWED_TRANSITIONS.get(current_status, set())


def can_add_comment(ticket_status: str, body: str) -> bool:
    """Комментарии нельзя добавлять в закрытую заявку и с пустым текстом."""
    if ticket_status == "closed":
        return False
    return bool(body and body.strip())
