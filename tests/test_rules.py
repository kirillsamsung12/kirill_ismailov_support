"""Модульные тесты бизнес-правил варианта 2 (Заявки в службу поддержки)."""
from datetime import datetime, timedelta, timezone
from app.rules import (
    compute_reaction_minutes,
    is_sla_violated,
    can_transition_status,
    can_add_comment,
)

BASE_TIME = datetime(2026, 10, 1, 9, 0, 0, tzinfo=timezone.utc)


def test_reaction_minutes_uses_first_staff_reply():
    replies = [BASE_TIME + timedelta(minutes=45), BASE_TIME + timedelta(minutes=18)]
    assert compute_reaction_minutes(BASE_TIME, replies) == 18.0


def test_reaction_minutes_is_none_without_staff_reply():
    assert compute_reaction_minutes(BASE_TIME, []) is None


def test_sla_is_not_violated_when_reply_within_norm():
    replies = [BASE_TIME + timedelta(minutes=25)]
    assert is_sla_violated(BASE_TIME, replies, sla_minutes=30) is False


def test_sla_is_violated_when_reply_exceeds_norm():
    replies = [BASE_TIME + timedelta(minutes=42)]
    assert is_sla_violated(BASE_TIME, replies, sla_minutes=30) is True


def test_status_transitions_follow_lifecycle():
    assert can_transition_status("new", "in_progress") is True
    assert can_transition_status("in_progress", "closed") is True
    assert can_transition_status("closed", "in_progress") is False


def test_comment_rejected_on_closed_ticket():
    assert can_add_comment("closed", "Уточнение по заявке") is False
    assert can_add_comment("in_progress", "Ответ инженера поддержки") is True
