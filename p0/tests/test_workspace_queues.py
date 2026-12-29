"""F1 flags match endpoint guards; F2 production stays off; F3 unexpected errors propagate."""
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import main


@pytest.mark.parametrize("production,register,order,desk,quote,available", [
    (False, "0", "0", "0", "0", set()),
    (False, "1", "0", "0", "0", {"registrations"}),
    (False, "0", "1", "1", "1", {"quote-inquiries"}),
    (False, "yes", "on", "0", "on", {"registrations", "orders"}),
    (False, "true", "0", "on", "yes", {"registrations", "conversations", "quote-inquiries"}),
    (False, "1", "1", "1", "1", {"registrations", "orders", "conversations", "quote-inquiries"}),
    (True, "1", "1", "1", "1", set()),
])
def test_queue_availability(monkeypatch, production, register, order, desk, quote, available):
    monkeypatch.setattr(main, "AUTH_DISABLED", True)
    monkeypatch.setenv("P0_ENV", "production" if production else "test")
    monkeypatch.setenv("P0_CUSTOMER_DEMO_ENABLED", register)
    monkeypatch.setenv("P0_CUSTOMER_ORDER_DEMO_ENABLED", order)
    monkeypatch.setenv("P0_CUSTOMER_SERVICE_DESK_DEMO_ENABLED", desk)
    monkeypatch.setenv("P0_CS_QUOTE_FLOW_ENABLED", quote)
    data = TestClient(main.app).get("/api/v1/auth/me").json()
    assert data["workspace_queues"] == {
        key: key in available for key in ("registrations", "orders", "conversations", "quote-inquiries")
    }
    # The administrator role holds every permission. Queue visibility follows
    # the opt-in flags only, so production stays closed even for that role.
    assert "customer-service:order:review" in data["user"]["permissions"]


def test_queue_status_never_swallows_unexpected_errors(monkeypatch):
    def failed():
        raise HTTPException(status_code=503, detail="test")
    monkeypatch.setattr(main, "_require_quote_flow", failed)
    with pytest.raises(HTTPException) as error:
        main._workspace_queues()
    assert error.value.status_code == 503


def test_queue_status_requires_login(monkeypatch):
    monkeypatch.setattr(main, "AUTH_DISABLED", False)
    assert TestClient(main.app).get("/api/v1/auth/me").status_code == 401
