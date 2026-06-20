"""The album manifest.

The manifest is a JSON document that records every photo we have ever seen in
the album, along with its download/processing state. It is the source of truth
for "what is new" between runs: a photo is considered *new* if its id is not in
the manifest, or it is in the manifest but has not been downloaded yet.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Dict, List, Optional


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class PhotoEntry:
    """One photo (or video) in the album."""

    id: str
    href: Optional[str] = None
    # The stable googleusercontent base URL (everything before the "=size"
    # suffix). Download URLs are built from this.
    base_url: Optional[str] = None
    thumb_src: Optional[str] = None
    is_video: bool = False
    label: str = ""

    # When the photo/video was originally taken, as an ISO 8601 string
    # (e.g. "2023-05-05T15:45:00"). Populated from the file's EXIF metadata
    # after download; None if no capture date could be determined.
    date_taken: Optional[str] = None

    # Download state
    downloaded: bool = False
    filename: Optional[str] = None
    size_bytes: Optional[int] = None
    content_type: Optional[str] = None
    download_error: Optional[str] = None

    # Processing state
    processed: bool = False
    processed_files: List[str] = field(default_factory=list)

    # Bookkeeping timestamps
    first_seen: str = field(default_factory=_now)
    last_seen: str = field(default_factory=_now)
    downloaded_at: Optional[str] = None
    processed_at: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "PhotoEntry":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})


class Manifest:
    """Load/save and mutate the album manifest."""

    def __init__(
        self,
        path: str,
        album_url: Optional[str] = None,
        album_id: Optional[str] = None,
    ):
        self.path = path
        self.album_url = album_url
        self.album_id = album_id
        self.updated_at: Optional[str] = None
        self.photos: Dict[str, PhotoEntry] = {}

    # -- persistence ----------------------------------------------------------
    @classmethod
    def load(
        cls,
        path: str,
        album_url: Optional[str] = None,
        album_id: Optional[str] = None,
    ) -> "Manifest":
        manifest = cls(path=path, album_url=album_url, album_id=album_id)
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            manifest.album_url = data.get("album_url") or album_url
            manifest.album_id = data.get("album_id") or album_id
            manifest.updated_at = data.get("updated_at")
            for pid, entry in (data.get("photos") or {}).items():
                manifest.photos[pid] = PhotoEntry.from_dict(entry)
        return manifest

    def save(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        self.updated_at = _now()
        payload = {
            "album_url": self.album_url,
            "album_id": self.album_id,
            "updated_at": self.updated_at,
            "photo_count": len(self.photos),
            "photos": {pid: e.to_dict() for pid, e in self.photos.items()},
        }
        # Atomic write so an interrupted run never corrupts the manifest.
        directory = os.path.dirname(os.path.abspath(self.path))
        fd, tmp_path = tempfile.mkstemp(dir=directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, ensure_ascii=False)
            os.replace(tmp_path, self.path)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    # -- mutation -------------------------------------------------------------
    def upsert(self, scraped: dict) -> PhotoEntry:
        """Insert or update an entry from a scraped grid item.

        *scraped* is a dict with keys: id, href, src (optional), label.
        Returns the (possibly newly created) PhotoEntry.
        """
        pid = scraped["id"]
        entry = self.photos.get(pid)
        if entry is None:
            entry = PhotoEntry(id=pid)
            self.photos[pid] = entry

        entry.last_seen = _now()
        if scraped.get("href"):
            entry.href = scraped["href"]
        label = scraped.get("label") or ""
        if label:
            entry.label = label
            if "video" in label.lower():
                entry.is_video = True

        src = scraped.get("src")
        if src and src.startswith("http"):
            entry.thumb_src = src
            entry.base_url = src.split("=")[0]
        return entry

    # -- queries --------------------------------------------------------------
    def pending_downloads(self) -> List[PhotoEntry]:
        return [
            e
            for e in self.photos.values()
            if not e.downloaded and e.base_url
        ]

    def missing_base_url(self) -> List[PhotoEntry]:
        return [e for e in self.photos.values() if not e.base_url]

    def stats(self) -> dict:
        total = len(self.photos)
        downloaded = sum(1 for e in self.photos.values() if e.downloaded)
        videos = sum(1 for e in self.photos.values() if e.is_video)
        no_url = sum(1 for e in self.photos.values() if not e.base_url)
        with_date = sum(1 for e in self.photos.values() if e.date_taken)
        return {
            "total": total,
            "downloaded": downloaded,
            "pending": total - downloaded,
            "videos": videos,
            "missing_base_url": no_url,
            "with_date_taken": with_date,
        }
