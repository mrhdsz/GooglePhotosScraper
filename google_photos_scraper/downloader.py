"""Download the actual image/video bytes.

We download through the browser context's request API (`context.request`) so the
requests carry the same authenticated cookies as the logged-in session. The
full-resolution original is fetched by appending `=d` (download) to the photo's
base googleusercontent URL -- `=dv` for videos.

The original filename and content type come from the response's
Content-Disposition / Content-Type headers, which is also how we pick a sensible
file extension.
"""

from __future__ import annotations

import os
import re
from typing import Callable, Optional
from urllib.parse import unquote

from playwright.sync_api import BrowserContext

from .manifest import Manifest, PhotoEntry
from .metadata import extract_date_taken
from .processors import ProcessorPipeline


CONTENT_TYPE_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "image/heif": ".heif",
    "image/avif": ".avif",
    "image/tiff": ".tif",
    "image/bmp": ".bmp",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "video/3gpp": ".3gp",
}

# RFC 5987 / 6266 filename extraction (handles both filename and filename*).
_FILENAME_STAR_RE = re.compile(
    r"filename\*\s*=\s*[^']*''([^;]+)", re.IGNORECASE
)
_FILENAME_RE = re.compile(
    r'filename\s*=\s*"?([^";]+)"?', re.IGNORECASE
)


def _filename_from_disposition(disposition: str) -> Optional[str]:
    if not disposition:
        return None
    match = _FILENAME_STAR_RE.search(disposition)
    if match:
        return unquote(match.group(1).strip())
    match = _FILENAME_RE.search(disposition)
    if match:
        return match.group(1).strip()
    return None


def _safe_name(name: str) -> str:
    name = os.path.basename(name)
    name = re.sub(r"[^\w.\-]+", "_", name).strip("._")
    return name or "photo"


def derive_filename(entry: PhotoEntry, headers: dict) -> str:
    """Choose a filename based on response headers, falling back to the id."""
    disposition = headers.get("content-disposition", "")
    name = _filename_from_disposition(disposition)
    if name:
        return _safe_name(name)

    content_type = (headers.get("content-type") or "").split(";")[0].strip().lower()
    ext = CONTENT_TYPE_EXT.get(content_type, ".bin")
    return f"{_safe_name(entry.id)}{ext}"


def _unique_path(output_dir: str, filename: str, photo_id: str) -> str:
    """Return a path that does not collide with an existing different file."""
    candidate = os.path.join(output_dir, filename)
    if not os.path.exists(candidate):
        return candidate
    # Disambiguate using a short slice of the (unique) photo id.
    stem, ext = os.path.splitext(filename)
    suffix = re.sub(r"[^\w]", "", photo_id)[:10]
    return os.path.join(output_dir, f"{stem}_{suffix}{ext}")


def _download_url(entry: PhotoEntry) -> str:
    return entry.base_url + ("=dv" if entry.is_video else "=d")


def _backfill_date_taken(
    manifest: Manifest,
    output_dir: str,
    logger: Callable[[str], None] = print,
) -> int:
    """Populate date_taken for already-downloaded files that are missing it.

    Lets existing manifests (created before date_taken existed) gain the field
    cheaply on the next run, reading from the local files instead of re-fetching.
    """
    backfilled = 0
    for entry in manifest.photos.values():
        if not entry.downloaded or entry.date_taken or not entry.filename:
            continue
        filepath = os.path.join(output_dir, entry.filename)
        if not os.path.exists(filepath):
            continue
        date_taken = extract_date_taken(filepath, entry.content_type)
        if date_taken:
            entry.date_taken = date_taken
            backfilled += 1
    if backfilled:
        manifest.save()
        logger(f"Filled in date_taken for {backfilled} existing file(s).")
    return backfilled


def download_photo(
    context: BrowserContext,
    entry: PhotoEntry,
    output_dir: str,
    timeout_ms: int = 180000,
    retries: int = 2,
    logger: Callable[[str], None] = print,
) -> bool:
    """Download a single photo. Returns True on success."""
    url = _download_url(entry)
    last_error: Optional[str] = None

    for attempt in range(retries + 1):
        try:
            response = context.request.get(url, timeout=timeout_ms)
            if not response.ok:
                last_error = f"HTTP {response.status}"
                continue
            body = response.body()
            headers = {k.lower(): v for k, v in response.headers.items()}

            filename = derive_filename(entry, headers)
            path = _unique_path(output_dir, filename, entry.id)

            with open(path, "wb") as fh:
                fh.write(body)

            entry.downloaded = True
            entry.filename = os.path.basename(path)
            entry.size_bytes = len(body)
            entry.content_type = (
                (headers.get("content-type") or "").split(";")[0].strip() or None
            )
            entry.download_error = None
            from datetime import datetime, timezone

            entry.downloaded_at = datetime.now(timezone.utc).isoformat()
            entry.date_taken = extract_date_taken(path, entry.content_type)
            return True
        except Exception as exc:  # network hiccup, timeout, etc.
            last_error = str(exc)

    entry.download_error = last_error
    logger(f"  ! failed to download {entry.id}: {last_error}")
    return False


def download_pending(
    context: BrowserContext,
    manifest: Manifest,
    output_dir: str,
    pipeline: Optional[ProcessorPipeline] = None,
    timeout_ms: int = 180000,
    retries: int = 2,
    delete_original_after_processing: bool = False,
    logger: Callable[[str], None] = print,
) -> dict:
    """Download every not-yet-downloaded photo that has a usable URL.

    Saves the manifest after each successful download so progress is never lost.
    """
    os.makedirs(output_dir, exist_ok=True)

    _backfill_date_taken(manifest, output_dir, logger)

    pending = manifest.pending_downloads()
    total = len(pending)

    if total == 0:
        logger("Nothing new to download.")
        return {"downloaded": 0, "failed": 0, "total": 0}

    logger(f"Downloading {total} new item(s) to {output_dir} ...")

    # Optional pretty progress bar if tqdm is available.
    try:
        from tqdm import tqdm  # type: ignore

        iterator = tqdm(pending, unit="file")
    except Exception:
        iterator = pending

    downloaded = 0
    failed = 0
    for entry in iterator:
        ok = download_photo(
            context,
            entry,
            output_dir,
            timeout_ms=timeout_ms,
            retries=retries,
            logger=logger,
        )
        if not ok:
            failed += 1
            manifest.save()
            continue

        downloaded += 1

        if pipeline:
            filepath = os.path.join(output_dir, entry.filename)  # type: ignore[arg-type]
            produced = pipeline.run(entry, filepath, output_dir, logger)
            if produced:
                entry.processed = True
                entry.processed_files = [os.path.basename(p) for p in produced]
                from datetime import datetime, timezone

                entry.processed_at = datetime.now(timezone.utc).isoformat()
                if delete_original_after_processing and os.path.exists(filepath):
                    try:
                        os.remove(filepath)
                    except OSError as exc:
                        logger(f"  ! could not delete original {filepath}: {exc}")

        manifest.save()

    manifest.save()
    logger(f"Done. Downloaded {downloaded}, failed {failed}, of {total}.")
    return {"downloaded": downloaded, "failed": failed, "total": total}
