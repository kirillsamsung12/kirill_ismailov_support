"""Тесты операций программного интерфейса контракта (включая очередь уведомлений)."""
import time


def test_list_requires_authorization(client):
    response = client.get("/api/tickets")
    assert response.status_code == 401


def test_list_returns_requested_page_and_fields(auth_client):
    response = auth_client.get("/api/tickets?page=1&size=25")
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 25
    assert "total" in body and body["page"] == 1
    assert "author" in body["items"][0] and "category" in body["items"][0]


def test_ticket_detail_returns_404_for_unknown_id(auth_client):
    response = auth_client.get("/api/tickets/9999999")
    assert response.status_code == 404


def test_create_ticket_and_reject_invalid_status_transition(auth_client):
    created = auth_client.post(
        "/api/tickets",
        json={"category_id": 1, "title": "Не открывается VPN", "body": "Ошибка подключения 809"},
    )
    assert created.status_code == 201
    tid = created.json()["id"]

    closed = auth_client.patch(f"/api/tickets/{tid}/status", json={"status": "closed"})
    assert closed.status_code == 200

    reopen = auth_client.patch(f"/api/tickets/{tid}/status", json={"status": "in_progress"})
    assert reopen.status_code == 409


def test_summary_returns_all_categories_with_sla_share(auth_client):
    response = auth_client.get("/api/summary")
    assert response.status_code == 200
    data = response.json()
    assert data["prefix"] == "kirill_ismailov"
    assert len(data["categories"]) >= 5
    assert "violated_share_pct" in data["categories"][0]


def test_ticket_creation_delivers_single_notification_via_queue(auth_client):
    created = auth_client.post(
        "/api/tickets",
        json={
            "category_id": 2,
            "title": "Проверка уведомления через очередь",
            "body": "Тестовое обращение для проверки фонового обработчика",
        },
    )
    assert created.status_code == 201
    payload = created.json()
    tid = payload["id"]
    assert payload["event_key"] == f"ticket_created:{tid}"

    # Ждём доставки уведомления фоновым обработчиком (или сразу в режиме sync)
    notif_data = None
    for _ in range(30):
        resp = auth_client.get(f"/api/tickets/{tid}/notifications")
        assert resp.status_code == 200
        notif_data = resp.json()
        if notif_data["count"] >= 1:
            break
        time.sleep(0.1)

    assert notif_data is not None and notif_data["count"] == 1
    assert notif_data["notifications"][0]["event_key"] == f"ticket_created:{tid}"
    assert notif_data["notifications"][0]["status"] == "delivered"
