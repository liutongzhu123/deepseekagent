"""Cross-queue acceptance using synthetic records, actual employee sessions and local stores.

F1: registration and order reviews must not be interchangeable.
F2: a duplicate request must not create a second order.
F3: manager handoff must respect project scope and must not invent a price.
F4: only the intended customer and business role can operate a conversation.
"""
import secrets

from fastapi.testclient import TestClient

from app import admin_config, auth, main


DEMO = "/api/v1/customer-service/demo"
INQUIRIES = "/api/v1/customer-service/quote-inquiries"


def post(client, path, body, operation, *, token=None, expected=200):
    headers = {"Idempotency-Key": "synthetic-journey-" + operation}
    if token:
        headers["X-Demo-Access-Token"] = token
    response = client.post(path, json=body, headers=headers)
    assert response.status_code == expected, (path, response.status_code)
    return response.json()


def employee(username, role, project):
    password = "A1!" + secrets.token_urlsafe(20)
    auth.create_user(username, password, role=role, projects=[project])
    client = TestClient(main.app)
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200
    return client


def test_synthetic_customer_workspace_journey(monkeypatch, tmp_path):
    monkeypatch.setenv("P0_ENV", "test")
    monkeypatch.setenv("P0_STORE", "json")
    monkeypatch.setenv("P0_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("P0_SESSION_SECRET", raising=False)
    monkeypatch.setattr(main, "AUTH_DISABLED", False)
    monkeypatch.setattr(auth, "_SECRET", None)
    monkeypatch.setattr(auth, "PBKDF2_ITERATIONS", 1000)
    for key in ("AUTH_DIR", "AUDIT_DIR", "USERS_PATH", "SECRET_PATH", "AUDIT_PATH", "INITIAL_PASSWORD_PATH"):
        monkeypatch.setattr(auth, key, tmp_path / key.lower())
    monkeypatch.setattr(admin_config, "CONFIG_PATH", tmp_path / "rules.json")
    monkeypatch.setattr(admin_config, "_CACHE", {"key": None, "config": None, "warning": ""})
    for flag in ("CUSTOMER_DEMO", "CUSTOMER_ORDER_DEMO", "CUSTOMER_SERVICE_DESK_DEMO", "CS_QUOTE_FLOW"):
        monkeypatch.setenv(f"P0_{flag}_ENABLED", "1")
    for store in ("REGISTRATION", "ORDER", "SERVICE_DESK", "QUOTE_FLOW"):
        monkeypatch.setenv(f"P0_CUSTOMER_{store}_PATH", str(tmp_path / (store + ".json")))
    monkeypatch.setenv("P0_CS_CRM_PREVIEW_ENABLED", "0")
    project = "合成项目甲"
    admin = employee("journey-admin", "admin", project)
    manager = employee("journey-manager", "business_manager", project)
    other = employee("journey-other", "business_manager", "合成项目乙")
    customer = TestClient(main.app)
    flags = manager.get("/api/v1/auth/me").json()["workspace_queues"]
    assert len(flags) == 4 and all(flags.values())

    created = post(customer, DEMO + "/registrations", {
        "company_name": "合成验收企业甲", "contact_name": "演示联系人", "region": "演示地区",
    }, "registration", expected=201)
    rid = created["registration"]["registration_id"]
    token = created["access_token"]
    submitted = post(customer, f"{DEMO}/registrations/{rid}/submit", {}, "submit", token=token)
    assert submitted["registration"]["status"] == "submitted"
    registrations = DEMO + "/admin/registrations"
    assert manager.get(registrations).status_code == 403
    row, = admin.get(registrations).json()["registrations"]
    assert row["registration_id"] == rid
    order = {"registration_id": rid, "template_id": "演示委托模板 A", "project_name": project,
             "sample_name": "合成样品", "quantity": "2 件", "standard": "STD-DEMO"}
    post(customer, DEMO + "/orders", order, "premature", token=token, expected=409)
    approval = {
        "decision": "approved", "reason": "合成资料已核对", "registration_revision": row["revision"],
        "rule_config_revision": row["rule_review"]["config_revision"],
    }
    post(manager, f"{registrations}/{rid}/review", approval, "forbidden-registration", expected=403)
    approved = post(admin, f"{registrations}/{rid}/review", approval, "approve")
    assert approved["registration"]["status"] == "approved"

    inquiry = post(manager, INQUIRIES, {
        "project_name": project, "context": "合成客户询价",
        "lines": [{"sample_name": "合成样品", "item_name": "外观检查", "standard": "STD-DEMO",
                   "unit": "件", "quantity": 2, "source_row": 1, "confidence": 1}],
    }, "inquiry", expected=201)["inquiry"]
    iid = inquiry["inquiry_id"]
    pending = post(manager, f"{INQUIRIES}/{iid}/submit", {}, "submit-inquiry")["inquiry"]
    assert pending["status"] == "needs_human" and pending["preview"] is None
    queue = INQUIRIES + "/admin/queue"
    # The administrator role now reaches every queue; project scope still binds the managers.
    assert [item["inquiry_id"] for item in admin.get(queue).json()["inquiries"]] == [iid]
    assert other.get(queue).json()["inquiries"] == []
    assert manager.get(queue).json()["inquiries"][0]["inquiry_id"] == iid
    base = f"{INQUIRIES}/admin/{iid}"
    post(other, base + "/claim", {"reason": "跨项目接单"}, "forbidden-claim", expected=404)
    post(manager, base + "/claim", {"reason": "经理人工复核"}, "claim-inquiry")
    closed = post(manager, base + "/resolve", {"reason": "仅确认演示流程"}, "resolve-inquiry")
    assert closed["inquiry"]["status"] == "resolved"

    submitted = post(customer, DEMO + "/orders", order, "order", token=token, expected=201)
    oid = submitted["order"]["order_id"]
    replay = post(customer, DEMO + "/orders", order, "order", token=token, expected=201)
    assert replay["idempotent_replay"] and replay["order"]["order_id"] == oid
    orders = DEMO + "/admin/orders"
    row, = admin.get(orders).json()["orders"]
    assert manager.get(orders).json()["orders"][0]["order_id"] == oid
    review = {
        "decision": "approved", "reason": "合成委托复核", "expected_revision": row["revision"],
    }
    reviewed = post(admin, f"{orders}/{oid}/review", review, "order-approval")
    assert reviewed["order"]["status"] == "approved"
    response = post(customer, f"{DEMO}/orders/{oid}/confirmation?registration_id={rid}",
                    {"decision": "accepted", "note": "合成确认"}, "confirm", token=token)
    assert response["order"]["status"] == "customer_confirmed"
    assert response["demo"] is True and response["order"]["template_snapshot"]["demo_only"] is True

    conversations = DEMO + "/conversations"
    message = {"registration_id": rid, "text": "合成委托进度咨询"}
    created = post(customer, conversations, message, "conversation", token=token, expected=201)
    assert created["external_delivery"] is False
    cid = created["conversation"]["conversation_id"]
    second = post(customer, DEMO + "/registrations", {
        "company_name": "合成验收企业乙", "contact_name": "合成客户乙", "region": "演示地区",
    }, "second-owner", expected=201)
    other_id = second["registration"]["registration_id"]
    post(customer, f"{DEMO}/registrations/{other_id}/submit", {}, "submit-second", token=second["access_token"])
    forbidden = customer.get(f"{conversations}/{cid}", params={"registration_id": other_id},
                             headers={"X-Demo-Access-Token": second["access_token"]})
    assert forbidden.status_code == 404
    desk = DEMO + "/admin/conversations"
    assert admin.get(desk).json()["conversations"][0]["conversation_id"] == cid
    assert manager.get(desk).json()["conversations"][0]["conversation_id"] == cid
    claimed = post(manager, f"{desk}/{cid}/claim", {"reason": "演示接单"}, "desk-claim")
    assert claimed["conversation"]["status"] == "assigned"
    done = post(manager, f"{desk}/{cid}/archive", {"reason": "演示归档"}, "desk-close")
    assert done["conversation"]["status"] == "archived"
