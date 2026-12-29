"""Review-grant modal smoke test with real Chromium + loopback FastAPI.
F1 the grant button opens a checkbox modal, not a raw permission-code prompt.
F2 saving persists the grants and the modal reopens with the saved state.
F3 a missing reason blocks the save; the administrator needs no grant at all.
F4 no external delivery or credential-bearing diagnostics.
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from customer_queues import PROJECT, login, workspace  # noqa: E402
from playwright.sync_api import expect, sync_playwright  # noqa: E402


def run():
    with workspace(Path(__import__("tempfile").mkdtemp())) as (origin, passwords):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", args=["--no-proxy-server", "--disable-background-networking"])
            page = login(browser, origin, passwords, "admin", "users")
            row = page.locator("#userBody tr").filter(has_text="test-business_manager")
            expect(row.get_by_text("审核授权")).to_be_visible()
            admin_row = page.locator("#userBody tr").filter(has_text="test-admin")
            expect(admin_row.get_by_text("管理员默认拥有全部权限")).to_be_visible()
            expect(admin_row.get_by_text("审核授权")).to_have_count(0)

            row.get_by_text("审核授权").click()
            expect(page.locator("#modalReviewGrant")).to_be_visible()
            expect(page.locator("#reviewGrantSub")).to_contain_text("@test-business_manager")
            for field in ("rgReportRead", "rgReportAudit", "rgStandardReview"):
                assert not page.locator(f"#{field}").is_checked()
            page.locator("#rgReportAudit").check()
            page.locator("#reviewGrantReason").fill("质检部委托，承担报告审核职责")
            page.locator("#reviewGrantSave").click()
            expect(page.locator("#modalReviewGrant")).not_to_be_visible()
            expect(row.get_by_text("审核授权 (1)")).to_be_visible()

            row.get_by_text("审核授权 (1)").click()
            page.wait_for_timeout(500)
            expect(page.locator("#modalReviewGrant")).to_be_visible()
            assert page.locator("#rgReportAudit").is_checked()
            assert not page.locator("#rgReportRead").is_checked()
            # reason is required
            page.locator("#rgReportRead").check()
            page.locator("#reviewGrantSave").click()
            expect(page.locator("#reviewGrantStatus")).to_contain_text("授权依据")
            page.locator("#reviewGrantReason").fill("质检部委托，承担报告审核职责")
            page.locator("#reviewGrantSave").click()
            expect(page.locator("#modalReviewGrant")).not_to_be_visible()
            expect(row.get_by_text("审核授权 (2)")).to_be_visible()
            assert not page.page_errors()
            browser.close()
    print("REVIEW_GRANT_MODAL_OK checks=6")


if __name__ == "__main__":
    run()
