"""Playwright reproduction script for the checkout promo code defect."""

from __future__ import annotations

from playwright.sync_api import Page, expect


def repro_checkout(page: Page, target_url: str) -> None:
    """Apply SAVE20 at checkout and assert the total updates from $100.00 to $80.00."""
    page.goto(target_url, wait_until="domcontentloaded")
    page.locator("#promo-code").fill("SAVE20")
    with page.expect_response(lambda res: "/api/apply-promo" in res.url):
        page.get_by_role("button", name="Apply Promo").click()
    expect(page.locator("#promo-status")).not_to_be_empty(timeout=2000)
    expect(page.locator("#total")).to_have_text("$80.00", timeout=2000)
