import base64
import json

import pytest

import app as demo_api


@pytest.fixture
def client(monkeypatch):
    for name in ("FAULT_OOM_MB_PER_REQUEST", "FAULT_PUSH_ERRORS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WORK_MS", "0")
    demo_api._leaked.clear()
    yield demo_api.app.test_client()
    demo_api._leaked.clear()


def push(client, data: bytes):
    envelope = {
        "message": {"data": base64.b64encode(data).decode(), "messageId": "m-1"},
        "deliveryAttempt": 1,
    }
    return client.post("/pubsub/push", json=envelope)


def test_health(client):
    assert client.get("/").get_json() == {"status": "ok"}


def test_work_holds_no_memory_by_default(client):
    assert client.get("/work").get_json() == {"status": "done", "held_mb": 0}


def test_oom_fault_keeps_memory_across_requests(client, monkeypatch):
    monkeypatch.setenv("FAULT_OOM_MB_PER_REQUEST", "1")
    client.get("/work")
    assert client.get("/work").get_json()["held_mb"] == 2


def test_valid_order_is_acknowledged(client):
    response = push(client, json.dumps({"order_id": "ord-1", "amount": 12.5}).encode())
    assert response.status_code == 204


@pytest.mark.parametrize(
    "data",
    [
        b"order #1, amount: ???",  # not JSON
        json.dumps({"amount": 3}).encode(),  # no order_id
        json.dumps({"order_id": "x", "amount": "lots"}).encode(),  # amount not a number
        json.dumps(["not", "an", "object"]).encode(),
        b"\xff\xfe",  # not UTF-8
    ],
)
def test_malformed_orders_are_rejected(client, data):
    assert push(client, data).status_code == 400


def test_push_errors_fault_rejects_valid_orders(client, monkeypatch):
    monkeypatch.setenv("FAULT_PUSH_ERRORS", "1")
    response = push(client, json.dumps({"order_id": "ord-1", "amount": 1}).encode())
    assert response.status_code == 500


def test_push_without_envelope_is_rejected(client):
    assert client.post("/pubsub/push", data="nope").status_code == 400
