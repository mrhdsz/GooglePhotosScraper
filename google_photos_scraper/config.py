"""Runtime configuration for the scraper.

Configuration can come from (in increasing order of precedence):
  1. Built-in defaults defined here.
  2. An optional YAML config file.
  3. Command line arguments.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, asdict
from typing import List, Optional

try:
    import yaml  # type: ignore
except Exception:  # pragma: no cover - yaml is optional at import time
    yaml = None


DEFAULT_USER_DATA_DIR = os.path.abspath("./.gp_profile")
DEFAULT_OUTPUT_DIR = os.path.abspath("./downloads")


@dataclass
class Config:
    """All knobs that control a run."""

    # Album / IO
    album_url: Optional[str] = None
    # The album id (parsed from the URL). Each album is stored in its own
    # subfolder of output_dir so multiple albums never co-mingle.
    album_id: Optional[str] = None
    # Base directory that holds one subfolder per album.
    output_dir: str = DEFAULT_OUTPUT_DIR
    user_data_dir: str = DEFAULT_USER_DATA_DIR

    # Browser
    headless: bool = True
    # Optional Chrome channel, e.g. "chrome" to use an installed Chrome instead
    # of the bundled Chromium. Leave None to use bundled Chromium.
    browser_channel: Optional[str] = None

    # Scrolling / scraping behaviour
    max_scrolls: int = 2000
    scroll_pause: float = 1.0
    # How many consecutive "no new photos and at bottom" rounds before we stop.
    stable_rounds: int = 5
    nav_timeout_ms: int = 60000

    # Downloading
    download: bool = True
    download_timeout_ms: int = 180000
    # Retry a failed download this many times before giving up for this run.
    download_retries: int = 2

    # Image post-processing pipeline. Names must exist in
    # google_photos_scraper.processors.REGISTRY.
    processors: List[str] = field(default_factory=list)
    # If True, the original file is removed once all processors have produced
    # their outputs. Off by default so nothing is lost unexpectedly.
    delete_original_after_processing: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def album_dir(self) -> str:
        """Directory for this album's photos + manifest.

        Falls back to output_dir when no album id is known yet.
        """
        if self.album_id:
            return os.path.join(self.output_dir, self.album_id)
        return self.output_dir

    @property
    def manifest_path(self) -> str:
        return os.path.join(self.album_dir, "manifest.json")

    @classmethod
    def from_file(cls, path: str) -> "Config":
        if yaml is None:
            raise RuntimeError(
                "PyYAML is required to read config files. Install it with "
                "`pip install PyYAML`."
            )
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return cls.merge(cls(), data)

    @staticmethod
    def merge(base: "Config", overrides: dict) -> "Config":
        """Return a copy of *base* with any non-None override values applied."""
        merged = base.to_dict()
        for key, value in overrides.items():
            if value is None:
                continue
            if key not in merged:
                raise KeyError(f"Unknown config key: {key!r}")
            merged[key] = value
        return Config(**merged)
