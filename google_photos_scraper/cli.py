"""Command line interface.

Subcommands:
  login     Open a browser to sign in once (session is saved for later runs).
  sync      Scrape the album, update the manifest, and download new photos.
  scrape    Scrape the album and update the manifest only (no downloads).
  download  Download pending items from an existing manifest (no scraping).
  status    Print manifest statistics.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Optional

from . import __version__
from .auth import browser_context, interactive_login
from .config import Config
from .downloader import download_pending
from .manifest import Manifest
from .processors import REGISTRY, build_pipeline
from .scraper import NotLoggedInError, extract_album_id, scrape_album


def _log(msg: str) -> None:
    print(msg, flush=True)


def _build_config(args: argparse.Namespace) -> Config:
    config = Config()
    if getattr(args, "config", None):
        config = Config.from_file(args.config)

    overrides = {}
    for key in (
        "album_url",
        "output_dir",
        "user_data_dir",
        "browser_channel",
        "max_scrolls",
        "scroll_pause",
        "stable_rounds",
        "download_timeout_ms",
        "download_retries",
    ):
        value = getattr(args, key, None)
        if value is not None:
            overrides[key] = value

    if getattr(args, "headed", False):
        overrides["headless"] = False
    if getattr(args, "processor", None):
        overrides["processors"] = args.processor
    if getattr(args, "delete_original", False):
        overrides["delete_original_after_processing"] = True

    return Config.merge(config, overrides)


def _resolve_album_url(config: Config, manifest_path: str) -> Optional[str]:
    """Fall back to the album URL stored in an existing manifest."""
    if config.album_url:
        return config.album_url
    if os.path.exists(manifest_path):
        return Manifest.load(manifest_path).album_url
    return None


def cmd_login(args: argparse.Namespace) -> int:
    config = _build_config(args)
    ok = interactive_login(
        user_data_dir=config.user_data_dir,
        browser_channel=config.browser_channel,
        nav_timeout_ms=config.nav_timeout_ms,
    )
    return 0 if ok else 1


def cmd_scrape(args: argparse.Namespace, do_download: bool) -> int:
    config = _build_config(args)
    album_url = _resolve_album_url(config, config.manifest_path)
    if not album_url:
        _log("Error: no album URL provided. Pass it as the first argument or "
             "use --album-url.")
        return 2

    album_id = extract_album_id(album_url)
    os.makedirs(config.output_dir, exist_ok=True)
    manifest = Manifest.load(
        config.manifest_path, album_url=album_url, album_id=album_id
    )
    manifest.album_url = album_url
    manifest.album_id = album_id

    pipeline = build_pipeline(config.processors) if config.processors else None

    with browser_context(
        user_data_dir=config.user_data_dir,
        headless=config.headless,
        browser_channel=config.browser_channel,
        nav_timeout_ms=config.nav_timeout_ms,
    ) as (context, page):
        try:
            scrape_album(
                page=page,
                album_url=album_url,
                manifest=manifest,
                max_scrolls=config.max_scrolls,
                scroll_pause=config.scroll_pause,
                stable_rounds=config.stable_rounds,
                nav_timeout_ms=config.nav_timeout_ms,
                logger=_log,
            )
        except NotLoggedInError as exc:
            _log(f"Error: {exc}")
            return 1

        manifest.save()
        _log(f"Manifest saved to {config.manifest_path}")

        if do_download:
            download_pending(
                context=context,
                manifest=manifest,
                output_dir=config.output_dir,
                pipeline=pipeline,
                timeout_ms=config.download_timeout_ms,
                retries=config.download_retries,
                delete_original_after_processing=(
                    config.delete_original_after_processing
                ),
                logger=_log,
            )

    _print_stats(manifest)
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    config = _build_config(args)
    if not os.path.exists(config.manifest_path):
        _log(f"Error: no manifest found at {config.manifest_path}. Run `sync` "
             "or `scrape` first.")
        return 2

    manifest = Manifest.load(config.manifest_path)
    pipeline = build_pipeline(config.processors) if config.processors else None

    with browser_context(
        user_data_dir=config.user_data_dir,
        headless=config.headless,
        browser_channel=config.browser_channel,
        nav_timeout_ms=config.nav_timeout_ms,
    ) as (context, _page):
        download_pending(
            context=context,
            manifest=manifest,
            output_dir=config.output_dir,
            pipeline=pipeline,
            timeout_ms=config.download_timeout_ms,
            retries=config.download_retries,
            delete_original_after_processing=(
                config.delete_original_after_processing
            ),
            logger=_log,
        )

    _print_stats(manifest)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    config = _build_config(args)
    if not os.path.exists(config.manifest_path):
        _log(f"No manifest found at {config.manifest_path}.")
        return 2
    manifest = Manifest.load(config.manifest_path)
    _log(f"Album: {manifest.album_url}")
    _log(f"Updated: {manifest.updated_at}")
    _print_stats(manifest)
    return 0


def _print_stats(manifest: Manifest) -> None:
    stats = manifest.stats()
    _log(
        "Manifest stats: "
        f"{stats['total']} total | {stats['downloaded']} downloaded | "
        f"{stats['pending']} pending | {stats['videos']} videos | "
        f"{stats['missing_base_url']} without image URL"
    )


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--output-dir", dest="output_dir",
        help="Where to save photos and the manifest (default ./downloads).",
    )
    parser.add_argument(
        "--user-data-dir", dest="user_data_dir",
        help="Browser profile directory holding the login session "
             "(default ./.gp_profile).",
    )
    parser.add_argument(
        "--browser-channel", dest="browser_channel",
        help="Use an installed browser channel (e.g. 'chrome') instead of "
             "bundled Chromium.",
    )
    parser.add_argument(
        "--headed", action="store_true",
        help="Show the browser window (useful for debugging).",
    )
    parser.add_argument(
        "--config", help="Path to an optional YAML config file.",
    )


def _add_scrape_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "album_url", nargs="?",
        help="Google Photos album URL. Optional if a manifest already exists.",
    )
    parser.add_argument("--album-url", dest="album_url", help=argparse.SUPPRESS)
    parser.add_argument("--max-scrolls", dest="max_scrolls", type=int)
    parser.add_argument("--scroll-pause", dest="scroll_pause", type=float)
    parser.add_argument("--stable-rounds", dest="stable_rounds", type=int)


def _add_download_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--processor", action="append",
        help=f"Enable a post-download processor (repeatable). Available: "
             f"{', '.join(sorted(REGISTRY)) or '(none)'}.",
    )
    parser.add_argument(
        "--delete-original", action="store_true",
        help="Delete the original file after processors produce outputs.",
    )
    parser.add_argument("--download-timeout-ms", dest="download_timeout_ms", type=int)
    parser.add_argument("--download-retries", dest="download_retries", type=int)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="google-photos-scraper",
        description="Scrape a Google Photos album and download new photos.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser("login", help="Sign in once and save the session.")
    _add_common_args(p_login)
    p_login.set_defaults(func=cmd_login)

    p_sync = sub.add_parser(
        "sync", help="Scrape the album and download new photos (the usual run)."
    )
    _add_common_args(p_sync)
    _add_scrape_args(p_sync)
    _add_download_args(p_sync)
    p_sync.set_defaults(func=lambda a: cmd_scrape(a, do_download=True))

    p_scrape = sub.add_parser(
        "scrape", help="Scrape the album and update the manifest only."
    )
    _add_common_args(p_scrape)
    _add_scrape_args(p_scrape)
    p_scrape.set_defaults(func=lambda a: cmd_scrape(a, do_download=False))

    p_download = sub.add_parser(
        "download", help="Download pending items from an existing manifest."
    )
    _add_common_args(p_download)
    _add_download_args(p_download)
    p_download.set_defaults(func=cmd_download)

    p_status = sub.add_parser("status", help="Show manifest statistics.")
    _add_common_args(p_status)
    p_status.set_defaults(func=cmd_status)

    return parser


def main(argv: Optional[list] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        _log("\nInterrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
