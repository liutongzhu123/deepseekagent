"""R26 regression against a disposable workbench with real Chromium.
F1 No audit before a named review grant. Never use a production account or store.
F2 A stale result or lost evidence must not count as the uploaded document's verdict.
F3 A local UI update alone does not prove that the review survived reload.
F4 Downloaded Excel must preserve original evidence, location and review.
F5 Page exceptions and missing browser checks must fail CI without logging credentials.
"""
import io
import logging
from pathlib import Path
import sys
import tempfile
import traceback

from docx import Document
from openpyxl import load_workbook
from playwright.sync_api import expect, sync_playwright

from customer_queues import PROJECT, login, workspace


def sample(text):
    stream = io.BytesIO()
    doc = Document()
    doc.add_paragraph("合成试验记录")
    for line in text.splitlines():
        doc.add_paragraph(line)
    doc.save(stream)
    return stream.getvalue()


def journey(browser, origin, passwords):
    from app import auth

    endpoint = origin + "/api/v1/reports/"
    excess = "质量损失率应不超过 2%，实测 3.5%，判定合格。"
    page = login(browser, origin, passwords, "admin", "registrations")
    page.locator('.nav-item[data-tab="report"]').click()
    expect(page.locator("#reportRoleNotice")).to_be_visible()
    expect(page.locator("#reportUploadCard")).to_be_hidden()
    file = {"name": "denied.docx", "mimeType": "application/octet-stream", "buffer": sample(excess)}
    assert page.request.post(endpoint + "audit", multipart={"file": file}).status == 403
    assert not page.page_errors()
    page.close()
    auth.set_review_permissions("test-admin", ["report:read", "report:audit"],
                                granted_by="fixture", reason="Synthetic report check")
    page = login(browser, origin, passwords, "admin", "registrations")
    page.locator('.nav-item[data-tab="report"]').click()
    page.locator("#reportProject").fill(PROJECT)
    # F6 Cross-paragraph evidence and explicitly selected conditions must survive upload.
    cases = [("fail", excess), ("pass", "厚度≤1cm，实测10mm，判定合格。"),
             ("warn", "压力≤10 MPa，实测95 bar，判定符合。"),
             ("fail", "位移要求≤2mm。\n实测3mm。\n该项判定合格。"),
             ("pass", "常温限值≤2mm，高温限值≤5mm，高温实测3mm，判定合格。")]
    for i, (state, text) in enumerate(cases):
        upload = dict(file, name=f"synthetic-{i}-{state}.docx", buffer=sample(text))
        page.locator("#reportFile").set_input_files(upload)
        with page.expect_response(endpoint + "audit") as audit:
            page.locator("#auditBtn").click()
        assert audit.value.status == 200
        rid = audit.value.json()["report_id"]
        expect(page.locator(f'[data-report-export="{rid}"]')).to_be_visible()
        card = page.locator(f'.finding.{state}').filter(has=page.locator('[data-review-rule="R26"]'))
        for line in text.splitlines():
            expect(card).to_contain_text(line)
        expect(card).to_contain_text("第2–4段" if "\n" in text else "第2段")
        if text == excess:
            selected = rid
            with page.expect_response(endpoint + rid + "/reviews") as review:
                card.locator('[data-review-status="accepted"]').click()
            assert review.value.status == 200
            expect(card).to_contain_text("已采纳")

    page.reload()
    page.locator(f'#reportHistory [data-report-id="{selected}"]').click()
    saved = page.locator('.finding.fail').filter(has=page.locator('[data-review-rule="R26"]'))
    expect(saved).to_contain_text(excess)
    expect(saved).to_contain_text("已采纳")
    with page.expect_download() as download:
        page.locator(f'[data-report-export="{selected}"]').click()
    book = load_workbook(io.BytesIO(download.value.path().read_bytes()), read_only=True)
    row, = [r for r in book["问题清单"].values if r[1] == "R26"]
    assert row[3] == "失败" and "第2段" in row[5] and excess in row[7] and row[9] == "采纳"
    book.close()
    # F7 An extracted tail remains a partial review, including after a history reload.
    from app import semantic_audit
    from unittest.mock import patch

    calls = []
    def local_reply(url, payload, headers, timeout):
        submitted = payload["messages"][1]["content"].split("报告文本：\n")[-1]
        calls.append(excess in submitted and len(submitted) <= 160)
        return {"choices": [{"message": {"content": '{"findings":[]}'}, "finish_reason": "stop"}]}

    cfg = semantic_audit.SemanticConfig(enabled=True, base_url=origin + "/v1", api_key="fixture", max_chars=160)
    with patch.object(semantic_audit, "load_config", return_value=cfg), patch.object(semantic_audit, "_post_json", local_reply):
        page.locator("#reportFile").set_input_files(dict(file, name="tail.docx", buffer=sample("说明段落\n"*80 + excess)))
        with page.expect_response(endpoint + "audit") as audit:
            page.locator("#auditBtn").click()
        assert audit.value.status == 200 and calls == [True]
        rid = audit.value.json()["report_id"]
    strip = page.locator("#reportResult .stage2-strip")
    expect(strip).to_contain_text("已摘录送审")
    page.reload()
    page.locator(f'#reportHistory [data-report-id="{rid}"]').click()
    expect(strip).to_contain_text("语义部分覆盖")
    expect(strip).to_contain_text("请复核其余内容")
    assert not page.page_errors()
    page.close()


# F1 Retry the same upload after dropping the accepted response.
# F2 Restore the queued job after reload. Discard a mismatched owner.
# F3 Resume after failed poll, cancel and retry before starting a real worker.
# F4 A late completion leaves the history selection intact until explicit navigation.
def jobs_journey(browser, origin, passwords):
    from app import auth, task_worker
    from app.store import tasks

    auth.set_review_permissions("test-admin", ["report:read", "report:audit"],
                                granted_by="fixture", reason="Synthetic job check")
    page = login(browser, origin, passwords, "admin", "registrations")
    page.locator('.nav-item[data-tab="report"]').click()
    page.locator("#reportProject").fill(PROJECT)
    audit = origin + "/api/v1/reports/audit"
    file = {"name": "first.docx", "mimeType": "application/octet-stream",
            "buffer": sample("位移要求≤2mm，实测3mm，判定合格。")}
    button = page.locator("#reportJobAction")
    submit = page.locator("#auditBtn")
    page.locator("#reportFile").set_input_files(file)
    def drop(route):
        assert route.fetch().status == 202
        route.abort()
    page.route(audit, drop, times=1)
    submit.click()
    expect(page.locator("#reportStatus")).to_contain_text("未确认提交结果")
    with page.expect_response(audit) as accepted:
        submit.click()
    assert accepted.value.status == 202 and len(tasks.list_recent()) == 1
    tid = accepted.value.json()["task_id"]
    path = origin + "/api/v1/tasks/" + tid
    expect(button).to_have_text("取消任务")
    expect(submit).to_be_disabled()
    page.reload()
    expect(page.locator("#reportJobName")).to_have_text("first.docx")
    page.route(path, lambda route: route.abort(), times=1)
    expect(button).to_have_text("恢复进度")
    expect(submit).to_be_disabled()
    button.click()
    expect(button).to_have_text("取消任务")
    button.click()
    expect(button).to_have_text("重试审核")
    assert tasks.get(tid)["status"] == "cancelled"
    # F4 Recover after closing the tab without retaining a local resume marker.
    page.reload()
    expect(page.locator("#reportJob")).to_be_hidden()
    page.locator("#myAuditJobs summary").click()
    jobs = page.locator("#auditJobList")
    scope = page.locator("#auditJobFilter")
    scope.select_option("retry")
    expect(jobs).to_contain_text("first.docx")
    jobs.get_by_text("重试审核").click()
    expect(button).to_have_text("取消任务")
    page.evaluate("sessionStorage.removeItem('report-job:test-admin')")
    page.reload()
    expect(page.locator("#reportJob")).to_be_hidden()
    page.locator("#myAuditJobs summary").click()
    scope.select_option("active")
    jobs.get_by_text("跟踪进度").click()
    expect(button).to_have_text("取消任务")
    worker = task_worker.TaskWorker()
    worker._run(tasks.claim_next("fixture"))
    rid = tasks.get(tid)["result"]["report_id"]
    expect(page.locator(f'[data-report-export="{rid}"]')).to_be_visible()
    expect(page.locator("#reportJobPercent")).to_have_text("100%")
    scope.select_option("done")
    expect(jobs).to_contain_text("已生成结果")
    with page.expect_response(origin + "/api/v1/reports/" + rid):
        jobs.get_by_text("查看结果").click()
    page.route(origin + "/api/v1/reports/tasks/recent", lambda route: route.fulfill(status=403, json={}), times=1)
    page.locator("#auditJobRefresh").click()
    expect(page.locator("#auditJobNotice")).to_have_text("无权查看任务")
    expect(jobs).to_be_empty()
    page.locator("#myAuditJobs summary").click()
    print("REPORT_HISTORY_OK retry=1 resume=1 result=1 revoke=1")
    page.locator("#reportProject").fill(PROJECT)
    page.locator("#reportFile").set_input_files(dict(file, name="second.docx"))
    with page.expect_response(audit) as second:
        submit.click()
    tid2 = second.value.json()["task_id"]
    assert tid != tid2
    expect(button).to_have_text("取消任务")
    with page.expect_response(origin + "/api/v1/reports/" + rid):
        page.locator(f'#reportHistory [data-report-id="{rid}"]').click()
    rid2 = tasks.get(tid2)["payload"]["report_id"]
    opened = []
    page.on("request", lambda r: opened.append(r.url) if r.url == origin + "/api/v1/reports/" + rid2 else None)
    worker._run(tasks.claim_next("fixture"))
    expect(button).to_have_text("查看结果")
    expect(page.locator(f'[data-report-export="{rid}"]')).to_be_visible()
    assert not opened
    button.click()
    expect(page.locator(f'[data-report-export="{rid2}"]')).to_be_visible()
    page.route(path, lambda route: route.fulfill(json=dict(tasks.public(tasks.get(tid)), created_by="other")))
    page.evaluate("id => sessionStorage.setItem('report-job:test-admin', id)", tid)
    page.reload()
    expect(page.locator("#reportStatus")).to_contain_text("任务不可用")
    expect(page.locator("#reportJob")).to_be_hidden()
    assert not page.page_errors()
    page.close()


def run():
    if not __debug__:
        raise RuntimeError("assertions required")
    logging.disable(logging.CRITICAL)
    jobs = "--jobs" in sys.argv
    with tempfile.TemporaryDirectory() as tmp, workspace(Path(tmp), jobs=jobs) as (origin, passwords):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", args=["--no-proxy-server", "--disable-background-networking"])
            (jobs_journey if jobs else journey)(browser, origin, passwords)
            browser.close()
    print("REPORT_JOBS_OK uploads=2 replay=1 reload=1 resume=1 cancel_retry=1 isolation=2" if jobs else
          "REPORT_LIMITS_OK denied=1 uploads=5 review_reload=1 excel=1")


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        lines = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]
        sys.exit(f"Report journey failed: {type(exc).__name__}, lines {lines}")
