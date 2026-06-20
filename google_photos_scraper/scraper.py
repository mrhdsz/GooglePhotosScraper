"""Scrape a Google Photos album page.

Google Photos uses a *virtualized* grid: as you scroll, off-screen thumbnails
are removed from the DOM and new ones are added. That means you cannot simply
scroll to the bottom and then read the DOM -- you would only ever see the last
screenful of photos. Instead we scroll in steps and collect what is currently
rendered after every step, accumulating ids into a set until the grid stops
growing and we have reached the bottom.

Each grid item is an anchor whose href contains `/photo/<id>`. That `<id>` is a
stable identifier we use as the manifest key. The `<img>` inside the anchor has
a `googleusercontent.com` URL; stripping its `=size` suffix gives us a stable
base URL that we later turn into a full-resolution download URL.
"""

from __future__ import annotations

import re
import time
from typing import Callable, Dict, List, Optional

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from .manifest import Manifest


# Matches both owned albums (/album/<id>) and shared albums
# (/share/<id>[?key=...]). The id is the path segment after album/ or share/.
ALBUM_ID_RE = re.compile(r"/(?:album|share)/([^/?#]+)")

# Pull every rendered grid item out of the page in one round-trip.
GRID_EXTRACT_JS = r"""
() => {
  const items = [];
  const seen = new Set();
  document.querySelectorAll('a[href*="/photo/"]').forEach((a) => {
    const href = a.href;
    const m = href.match(/\/photo\/([^/?#]+)/);
    const id = m ? m[1] : null;
    if (!id || seen.has(id)) return;
    seen.add(id);
    const img = a.querySelector('img');
    let src = (img && img.src && img.src.indexOf('http') === 0) ? img.src : null;
    const label =
      a.getAttribute('aria-label') ||
      (img && img.getAttribute('aria-label')) ||
      (img && img.getAttribute('alt')) ||
      '';
    items.push({ id, href, src, label });
  });
  return items;
}
"""

# Find the element that actually scrolls. Google Photos often scrolls an inner
# container rather than the document, so we pick the tallest scrollable element.
FIND_SCROLLER_JS = r"""
() => {
  let best = document.scrollingElement || document.documentElement || document.body;
  let bestH = best ? best.scrollHeight : 0;
  document.querySelectorAll('*').forEach((el) => {
    const s = getComputedStyle(el);
    const scrollable = (s.overflowY === 'auto' || s.overflowY === 'scroll');
    if (scrollable && el.scrollHeight > el.clientHeight + 50) {
      if (el.scrollHeight > bestH) {
        bestH = el.scrollHeight;
        best = el;
      }
    }
  });
  return best;
}
"""

# Scroll the given element down by most of a screen and report position.
SCROLL_STEP_JS = r"""
(el) => {
  const before = el.scrollTop;
  el.scrollBy(0, Math.floor(el.clientHeight * 0.85));
  return {
    before: before,
    after: el.scrollTop,
    max: el.scrollHeight - el.clientHeight,
    clientHeight: el.clientHeight,
    scrollHeight: el.scrollHeight,
  };
}
"""


def extract_album_id(album_url: str) -> Optional[str]:
    match = ALBUM_ID_RE.search(album_url or "")
    return match.group(1) if match else None


class NotLoggedInError(RuntimeError):
    """Raised when the album page redirects us to a Google sign-in page."""


def _looks_like_login(page: Page) -> bool:
    url = page.url or ""
    return "accounts.google.com" in url or "ServiceLogin" in url


def scrape_album(
    page: Page,
    album_url: str,
    manifest: Manifest,
    max_scrolls: int = 2000,
    scroll_pause: float = 1.0,
    stable_rounds: int = 5,
    nav_timeout_ms: int = 60000,
    logger: Callable[[str], None] = print,
) -> Manifest:
    """Open *album_url*, scroll it fully, and update *manifest* in place."""

    logger(f"Opening album: {album_url}")
    page.goto(album_url, wait_until="domcontentloaded", timeout=nav_timeout_ms)

    if _looks_like_login(page):
        raise NotLoggedInError(
            "The album redirected to a Google sign-in page. Run the `login` "
            "command first to create an authenticated session."
        )

    # Wait for the photo grid to appear. If it never does, the album may be
    # empty, private to another account, or the page structure changed.
    try:
        page.wait_for_selector('a[href*="/photo/"]', timeout=nav_timeout_ms)
    except PlaywrightTimeoutError:
        if _looks_like_login(page):
            raise NotLoggedInError(
                "The album redirected to a Google sign-in page. Run the "
                "`login` command first."
            )
        logger(
            "No photo items found on the page. The album may be empty, you may "
            "not have access, or Google changed the page layout."
        )
        return manifest

    scroller = page.evaluate_handle(FIND_SCROLLER_JS)

    stable = 0
    last_count = len(manifest.photos)
    logger("Scrolling to load all photos (this can take a while)...")

    for i in range(max_scrolls):
        items: List[Dict] = page.evaluate(GRID_EXTRACT_JS)
        for item in items:
            manifest.upsert(item)

        metrics = scroller.evaluate(SCROLL_STEP_JS)
        time.sleep(scroll_pause)

        count = len(manifest.photos)
        # `after == before` means scrollBy did not move us: we are at the bottom.
        at_bottom = (
            metrics["after"] <= metrics["before"]
            or metrics["after"] >= metrics["max"] - 5
        )

        if count == last_count and at_bottom:
            stable += 1
        else:
            stable = 0

        if count != last_count:
            logger(f"  ...found {count} photos so far")

        last_count = count

        if stable >= stable_rounds:
            break

    # One final harvest in case the last screenful had new items.
    for item in page.evaluate(GRID_EXTRACT_JS):
        manifest.upsert(item)

    stats = manifest.stats()
    logger(
        f"Scrape complete: {stats['total']} photos in album "
        f"({stats['videos']} videos, {stats['missing_base_url']} without a "
        f"usable image URL yet)."
    )
    return manifest
