"""Synthetic four-queue smoke test with real Chromium + loopback FastAPI.
F1 keep all writes in a disposable store, including customer-side API actions.
F2 the administrator holds full queue access; the manager must not inherit
   admin-only views (registration review stays admin-only).
F3 verify each click by response and by a subsequent authenticated read.
F4 mobile navigation and the two confirmation filters must agree with the API.
F5 no external delivery or credential-bearing diagnostics.
"""
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time
import traceback

import httpx
from playwright.sync_api import expect, sync_playwright
import uvicorn

ROOT = Path(__file__).resolve().parents[2] / "p0"
DEMO = "/api/v1/customer-service/demo"
INQUIRIES = "/api/v1/customer-service/quote-inquiries"
PROJECT = "合成项目甲"
REPLY = "合成样件已收到，仅供演示"


@contextmanager
def workspace(tmp, *, jobs=False):
    for key in list(os.environ):
        if key.startswith(("P0_", "WEKNORA_", "DEEPSEEK_", "OPENAI_")):
            del os.environ[key]
    os.environ.update(P0_STANDARD_DIR=str(tmp/"standards"), P0_QUOTE_DIR=str(tmp/"quotes"),
                      P0_REPORT_DIR=str(tmp/"reports"))
    os.environ.update(P0_ENV="test", P0_DATA_DIR=str(tmp), P0_STORE="json", P0_AUTH_DISABLED="0",
                      P0_COOKIE_SECURE="0", P0_CS_CRM_PREVIEW_ENABLED="0", P0_WEKNORA_REQUIRED="0")
    for flag in ("CUSTOMER_DEMO", "CUSTOMER_ORDER_DEMO", "CUSTOMER_SERVICE_DESK_DEMO", "CS_QUOTE_FLOW"):
        os.environ[f"P0_{flag}_ENABLED"] = "1"
    for name in ("REGISTRATION", "ORDER", "SERVICE_DESK", "QUOTE_FLOW"):
        os.environ[f"P0_CUSTOMER_{name}_PATH"] = str(tmp / (name + ".json"))
    if jobs:
        os.environ.update(P0_STORE="postgres", P0_DATABASE_URL=f"sqlite:///{tmp}/jobs.db",
                          P0_TASKS_ENABLED="1", P0_STORE_MIRROR="0", P0_OBJECT_STORE="local")
    sys.path.insert(0, str(ROOT))
    from app import auth, main
    for store in (auth.USERS_PATH, main.standard_store.DATA_DIR, main.QUOTE_DIR, main.report_store.REPORT_DIR):
        assert store.is_relative_to(tmp)
    passwords = {}
    for role in ("admin", "business_manager"):
        passwords[role] = "A1!" + secrets.token_urlsafe(22)
        auth.create_user("test-" + role, passwords[role], role=role, projects=[PROJECT])
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(main.app, lifespan="off", access_log=False, log_config=None))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            yield origin, passwords
        finally:
            server.should_exit = True
            thread.join(5)
            assert not thread.is_alive()


def login(browser, origin, passwords, role, view):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.set_default_timeout(8000)
    page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
    page.on("dialog", lambda d: d.accept(REPLY) if d.type == "prompt" else d.accept())
    target = origin + "/?tab=admin&view=" + view
    page.goto(target)
    page.locator("#username").fill("test-" + role)
    page.locator("#password").fill(passwords[role])
    page.locator("#loginForm button[type=submit]").click()
    page.wait_for_url(target)
    expect(page.locator("#adminTabs .active")).to_have_attribute("data-admin-view", view)
    return page


def post(client, path, body, code=201, token=None):
    headers = {"Idempotency-Key": "synthetic-" + secrets.token_hex(12)}
    if token:
        headers["X-Demo-Access-Token"] = token
    res = client.post(path, json=body, headers=headers)
    assert res.status_code == code
    doc = res.json()
    assert not doc.get("external_delivery")
    return doc


def click(page, url, attr, action, field, status):
    print("Checking", attr, action, flush=True)
    button = page.locator(f'[data-{attr}="{action}"]')
    expect(button).to_be_visible()
    with page.expect_response(lambda r: r.request.method == "POST" and r.url == url) as result:
        button.click()
    assert result.value.status == 200
    doc = result.value.json()
    assert doc[field]["status"] == status and not doc.get("idempotent_replay")
    if action == "reply":
        assert doc["external_delivery"] is False
        assert doc[field]["messages"][-1]["text"] == REPLY


def read(page, url, key, status):
    res = page.request.get(url)
    assert res.status == 200
    row, = res.json()[key]
    assert row["status"] == status
    return row


def journey(browser, customer, origin, passwords):
    reg = post(customer, DEMO + "/registrations", dict(company_name="验收企业甲", contact_name="合成联系人", region="演示地区"))
    rid, token = reg["registration"]["registration_id"], reg["access_token"]
    post(customer, f"{DEMO}/registrations/{rid}/submit", {}, 200, token)
    registrations = origin + DEMO + "/admin/registrations"
    admin = login(browser, origin, passwords, "admin", "registrations")
    # The administrator now holds full queue access (see role_policy.ADMIN_ALL_PERMISSIONS).
    assert admin.request.get(origin + DEMO + "/admin/orders").status == 200
    click(admin, f"{registrations}/{rid}/review", "registration-decision", "approved", "registration", "approved")
    read(admin, registrations, "registrations", "approved")
    admin.close()

    manager = login(browser, origin, passwords, "business_manager", "orders")
    assert manager.request.get(registrations).status == 403
    # The inquiry is initiated by a project-authorized manager.
    line = dict(sample_name="合成样品", item_name="外观检查", standard="STD-DEMO", unit="件",
                quantity=2, source_row=1, confidence=1)
    draft = manager.request.post(origin + INQUIRIES, data=dict(project_name=PROJECT, context="合成询价", lines=[line]),
                                 headers={"Idempotency-Key": "synthetic-create-inquiry-001"})
    assert draft.status == 201
    iid = draft.json()["inquiry"]["inquiry_id"]
    submit = manager.request.post(f"{origin}{INQUIRIES}/{iid}/submit", data={},
                                  headers={"Idempotency-Key": "synthetic-submit-inquiry-001"})
    assert submit.status == 200 and submit.json()["inquiry"]["status"] == "needs_human"
    manager.locator('#adminTabs [data-admin-view="quote-inquiries"]').click()
    for action, status in (("claim", "needs_human"), ("resolve", "resolved")):
        click(manager, f"{origin}{INQUIRIES}/admin/{iid}/{action}", "inquiry-action", action, "inquiry", status)
        current = read(manager, origin + INQUIRIES + "/admin/queue", "inquiries", status)
        assert current["inquiry_id"] == iid
        if action == "claim":
            assert current["assigned_to"] == "test-business_manager"

    order = dict(registration_id=rid, template_id="演示委托模板 A", project_name=PROJECT,
                 sample_name="合成样品", quantity="2 件", standard="STD-DEMO")
    oid = post(customer, DEMO + "/orders", order, token=token)["order"]["order_id"]
    orders = origin + DEMO + "/admin/orders"
    manager.locator('#adminTabs [data-admin-view="orders"]').click()
    click(manager, f"{orders}/{oid}/review", "order-decision", "approved", "order", "approved")
    read(manager, orders, "orders", "approved")
    post(customer, f"{DEMO}/orders/{oid}/confirmation?registration_id={rid}", dict(decision="accepted", note="合成确认"), 200, token)
    read(manager, orders, "orders", "customer_confirmed")
    manager.locator("#orderStatusFilter").select_option("customer_confirmed")
    expect(manager.locator("#orderBody")).to_contain_text(oid)
    expect(manager.locator("#orderBody")).to_contain_text("客户已确认")
    manager.locator("#orderStatusFilter").select_option("customer_declined")
    expect(manager.locator("#orderBody")).to_contain_text("当前筛选下没有演示委托")

    message = post(customer, DEMO + "/conversations", dict(registration_id=rid, text="合成委托进度咨询"), token=token)
    assert message["external_delivery"] is False
    cid = message["conversation"]["conversation_id"]
    desk = origin + DEMO + "/admin/conversations"
    manager.set_viewport_size({"width": 390, "height": 844})
    picker = manager.locator("#workspacePicker")
    expect(picker).to_be_visible()
    picker.select_option("conversations")
    expect(picker).to_have_value("conversations")
    for action, status in (("claim", "assigned"), ("reply", "assigned"), ("archive", "archived")):
        click(manager, f"{desk}/{cid}/{action}", "conversation-action", action, "conversation", status)
        read(manager, desk, "conversations", status)
    detail = customer.get(f"{DEMO}/conversations/{cid}", params={"registration_id": rid},
                          headers={"X-Demo-Access-Token": token})
    assert detail.status_code == 200
    assert detail.json()["conversation"]["messages"][-1]["text"] == REPLY
    manager.close()


def run():
    if not __debug__:
        raise RuntimeError("assertions required")
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory() as temp, workspace(Path(temp)) as (origin, passwords):
        with httpx.Client(base_url=origin, trust_env=False) as client, sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", args=["--no-proxy-server", "--disable-background-networking"])
            journey(browser, client, origin, passwords)
            browser.close()
    print("QUEUES_OK queues=4 staff_ui_writes=7 denied=1 widths=1440,390")


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        lines = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]
        sys.exit(f"Queue journey failed: {type(exc).__name__}, lines {lines}")
