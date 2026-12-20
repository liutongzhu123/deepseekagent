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
    assert not page.page_errors()
    page.close()


def run():
    if not __debug__:
        raise RuntimeError("assertions required")
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory() as tmp, workspace(Path(tmp)) as (origin, passwords):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", args=["--no-proxy-server", "--disable-background-networking"])
            journey(browser, origin, passwords)
            browser.close()
    print("REPORT_LIMITS_OK denied=1 uploads=5 review_reload=1 excel=1")


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        lines = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]
        sys.exit(f"Report journey failed: {type(exc).__name__}, lines {lines}")
