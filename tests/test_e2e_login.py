"""End-to-end SAML login driven through a real headless browser.

The pytest/Playwright replacement for bats 070 (fulltest.sh + the hand-built
`webisoget` C tool). It asserts exactly what the old test did, but with a real
browser (real JS, cookies, the SAML auto-POST form and any attribute-release
consent page), and with screenshots/traces captured on failure by
pytest-playwright:

    SP protected page  ->  IdP login (kwhite / password)  ->  attribute release
    ->  back to the SP's protected page, which must show the released mail
    attribute (kwhite@example.edu).

Uses Playwright's bundled Chromium (``playwright install chromium``) so the same
tool works on both amd64 and arm64 runners — Google ships no arm64 Chrome for
Linux.
"""

from __future__ import annotations

import os

import pytest
from playwright.sync_api import TimeoutError as PWTimeout

pytestmark = pytest.mark.e2e

RELEASED_MAIL = "kwhite@example.edu"


# pytest-playwright fixture overrides (session-scoped, matching the plugin) ----
@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    # The IdP and SP use self-signed certs; a stable desktop viewport too.
    return {
        **browser_context_args,
        "ignore_https_errors": True,
        "viewport": {"width": 1280, "height": 1024},
    }


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    args = list(browser_type_launch_args.get("args", []))
    args.append("--disable-dev-shm-usage")
    # Chromium refuses to run as root with the sandbox on (CI containers).
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        args.append("--no-sandbox")
    return {**browser_type_launch_args, "args": args}


def test_saml_login_releases_attributes(page, idp_federation):
    page.set_default_timeout(20000)

    # Hit the SP's protected resource -> it redirects to the IdP login form.
    page.goto(idp_federation["sp_secure_url"], wait_until="domcontentloaded")
    page.wait_for_selector("input[name=j_username]", timeout=40000)
    page.fill("input[name=j_username]", "kwhite")
    page.fill("input[name=j_password]", "password")
    page.click("button[type=submit], input[type=submit]")

    # Advance through an optional attribute-release/consent page and the SAML
    # auto-POST form until the SP's protected page renders the mail attribute.
    for _ in range(6):
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except PWTimeout:
            pass
        if RELEASED_MAIL in page.content():
            break
        if page.locator("input[name=j_password]").count():
            break  # bounced back to the login form -> auth failed
        advanced = False
        for sel in ("button[name=_eventId_proceed]", "button[type=submit]", "input[type=submit]"):
            loc = page.locator(sel)
            if loc.count() and loc.first.is_visible():
                loc.first.click()
                advanced = True
                break
        if not advanced:
            page.wait_for_timeout(1500)

    assert RELEASED_MAIL in page.content(), (
        f"SAML login did not release '{RELEASED_MAIL}' to the SP. "
        f"Final URL: {page.url} — the browser never reached the protected page "
        f"showing the mail attribute."
    )
