"""Authentication and browser session management.

Google actively blocks scripted username/password logins, so the most robust
approach is an *interactive* login that we only have to do once. We launch a
persistent browser context backed by a user-data directory. The first time you
run `login`, a real browser window opens and you sign in by hand. Google stores
the resulting cookies/session in the user-data directory, and every subsequent
(headless) run reuses that same logged-in session.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator, Optional, Tuple

from playwright.sync_api import (
    sync_playwright,
    BrowserContext,
    Page,
)

PHOTOS_HOME = "https://photos.google.com/"

# A fairly normal desktop user agent + viewport so Google serves us the regular
# web UI rather than a stripped-down or "unsupported browser" page.
DEFAULT_VIEWPORT = {"width": 1366, "height": 900}


@contextmanager
def browser_context(
    user_data_dir: str,
    headless: bool = True,
    browser_channel: Optional[str] = None,
    nav_timeout_ms: int = 60000,
) -> Iterator[Tuple[BrowserContext, Page]]:
    """Yield a (context, page) pair backed by a persistent profile.

    The profile lives in *user_data_dir* so the login survives between runs.
    """
    launch_kwargs = dict(
        user_data_dir=user_data_dir,
        headless=headless,
        viewport=DEFAULT_VIEWPORT,
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
        ],
    )
    if browser_channel:
        launch_kwargs["channel"] = browser_channel

    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(**launch_kwargs)
        context.set_default_navigation_timeout(nav_timeout_ms)
        context.set_default_timeout(nav_timeout_ms)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            yield context, page
        finally:
            context.close()


def is_logged_in(page: Page) -> bool:
    """Heuristic: we are logged in if photos.google.com does not bounce us to
    the Google accounts sign-in page."""
    url = page.url or ""
    if "accounts.google.com" in url or "ServiceLogin" in url:
        return False
    return "photos.google.com" in url


def interactive_login(
    user_data_dir: str,
    browser_channel: Optional[str] = None,
    nav_timeout_ms: int = 60000,
) -> bool:
    """Open a headed browser so the user can sign in once.

    Returns True if we detect a logged-in session when the user is done.
    """
    print(
        "\nA browser window will open. Sign in to the Google account that can "
        "view your album.\nWhen Google Photos has finished loading and you can "
        "see your library, come back here and press Enter."
    )
    with browser_context(
        user_data_dir=user_data_dir,
        headless=False,
        browser_channel=browser_channel,
        nav_timeout_ms=nav_timeout_ms,
    ) as (context, page):
        try:
            page.goto(PHOTOS_HOME, wait_until="domcontentloaded")
        except Exception:
            # Even if navigation times out, the user can still drive the page.
            pass

        input("\nPress Enter once you are signed in... ")

        try:
            page.goto(PHOTOS_HOME, wait_until="domcontentloaded")
        except Exception:
            pass

        logged_in = is_logged_in(page)
        if logged_in:
            print("Login looks good. Session saved to:", user_data_dir)
        else:
            print(
                "Could not confirm a logged-in session. You can re-run `login` "
                "and try again."
            )
        return logged_in
