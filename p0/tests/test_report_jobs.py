"""F1 单份任务抢在附件入库前被领取，重复请求反复创建。
F2 非创建者、项目移除或审核授权撤销后能看到报告任务或重试。
F3 模型超时无限重试、错重试或覆盖规则结果。
F4 过期执行、错配附件或重启重复落报告。
F6 取消时任务已完成、旧执行器在新报告落库后覆盖原件。
F5 未请求后台或队列关闭时破坏同步接口。
"""
import io
import os

import pytest
from docx import Document
from fastapi.testclient import TestClient

from app import auth, main, report_store, semantic_audit, task_worker
from app.store import config, db, tasks


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("P0_STORE", "postgres")
    monkeypatch.setenv("P0_DATABASE_URL", os.getenv("P0_TEST_DATABASE_URL") or f"sqlite:///{tmp_path}/jobs.db")
    for name in ("DATA_DIR", "REPORT_DIR", "OBJECT_DIR"):
        monkeypatch.setenv("P0_" + name, str(tmp_path / name))
    monkeypatch.setenv("P0_TASKS_ENABLED", "1")
    config.reset_caches()
    db.reset_schema()
    user = dict(username="staff", role="technical", active=True, projects=["甲"],
                _approved_review_permissions=["report:audit", "report:read"])
    monkeypatch.setattr(auth, "find_user", lambda name: user if name == "staff" else None)
    monkeypatch.setattr(main, "_require_user", lambda request: user)
    doc = Document()
    doc.add_paragraph("拉力要求≥50N，实测30N，判定合格。")
    data = io.BytesIO()
    doc.save(data)
    client = TestClient(main.app)

    def submit(content=data.getvalue(), background="true"):
        return client.post("/api/v1/reports/audit", files={"file": ("a.docx", content)},
                           data={"project": "甲", "background": background}, headers={"Idempotency-Key": "review-001"})

    yield client, submit, user
    client.close()
    config.reset_caches()


def test_f1_f2_access_replay(env):
    client, submit, user = env
    response = submit()
    assert response.status_code == 202
    task = response.json()["task_id"]
    assert submit().json()["task_id"] == task and submit(b"other").status_code == 409
    assert len(tasks.list_recent()) == 1 and tasks.get(task)["payload"]["file_id"]
    path = "/api/v1/tasks/" + task
    assert client.get(path).status_code == 200
    original = dict(user)
    for change in [dict(username="peer", role="admin"), dict(projects=["乙"]), dict(_approved_review_permissions=[])]:
        user.update({**original, **change})
        assert client.get(path).status_code == client.post(path + "/retry").status_code == 404
        assert not client.get("/api/v1/tasks").json()["tasks"]
    task_worker.TaskWorker()._run(tasks.claim_next("worker"))
    assert tasks.get(task)["status"] == "failed"


@pytest.mark.parametrize("failure,calls", [(TimeoutError, 2), (ConnectionError, 1)])
def test_f3_f4_retry_and_recovery(env, monkeypatch, failure, calls):
    client, submit, user = env
    seen = []
    cfg = semantic_audit.SemanticConfig(enabled=True, base_url="http://127.0.0.1:1234/v1", api_key="synthetic")
    monkeypatch.setattr(semantic_audit, "load_config", lambda: cfg)

    def post(*args):
        seen.append(args[-1])
        raise failure("synthetic")

    monkeypatch.setattr(semantic_audit, "_post_json", post)
    tid = submit().json()["task_id"]
    task_worker.TaskWorker()._run(tasks.claim_next("worker"))
    row = tasks.get(tid)
    assert row["status"] == "succeeded" and len(seen) == calls
    rid = row["result"]["report_id"]
    record = report_store.load(rid)
    states = {r["rule_id"]: r["status"] for r in record["result"]["findings"]}
    assert states["R26"] == "fail" and states["SEM"] == "warn"
    assert client.post(f"/api/v1/tasks/{tid}/retry").status_code == 409


def test_f5_sync(env, monkeypatch):
    _, submit, _ = env
    assert submit(background="false").json()["report_id"]
    monkeypatch.setenv("P0_TASKS_ENABLED", "0")
    assert submit().json()["report_id"]

def test_f6_late_save_and_cancel(env, monkeypatch):
    from app.store import reports
    _, submit, _ = env
    tid = submit().json()["task_id"]
    queued = tasks.get(tid)
    old = tasks.claim_next("old")
    tasks.requeue(tid)
    task_worker.TaskWorker()._run(tasks.claim_next("new"))
    rid = tasks.get(tid)["result"]["report_id"]
    with pytest.raises(task_worker.TaskCancelled):
        reports.create({"id": rid}, {}, b"stale", claim=old)
    assert report_store.read_source(rid).startswith(b"PK")
    get = tasks.get
    reads = [queued]
    monkeypatch.setattr(tasks, "get", lambda key: reads.pop() if reads else get(key))
    assert tasks.cancel(tid)["status"] == "succeeded"


def test_f1_f2_personal_jobs_scope(env):
    client, submit, user = env
    path = "/api/v1/reports/tasks/recent"
    tid = submit().json()["task_id"]
    tasks.create("report_audit", {}, created_by="peer", project="甲")
    tasks.create("report_audit", {}, created_by="staff", project="乙")
    tasks.create("report_batch", {}, created_by="staff", project="甲")
    for _ in range(51):
        tasks.create("standard_parse", {}, created_by="staff", project="甲")
    assert [r["id"] for r in client.get(path).json()["tasks"]] == [tid]
    tasks.cancel(tid)
    row, = client.get(path).json()["tasks"]
    assert row["status"] == "cancelled" and "payload" not in row
    user["role"] = "admin"
    assert all(t["created_by"] == "staff" for t in client.get(path).json()["tasks"])
    user["role"] = "technical"
    for scope in ["report:read", "report:audit"]:
        user["_approved_review_permissions"] = [scope]
        assert client.get(path).status_code == 403
