"""Extract the "date taken" (capture date) from a downloaded media file.

Strategy, in order of preference:
  1. Pillow, if installed -- supports JPEG, PNG, TIFF, WEBP, and (with the
     optional `pillow-heif` package) HEIC/HEIF.
  2. A small zero-dependency EXIF reader for JPEG files, so the common case
     works even without Pillow installed.

The returned value is an ISO 8601 string (e.g. "2023-05-05T15:45:00") or None
if no capture date could be determined (e.g. videos, screenshots without EXIF).

This module is intentionally self-contained and easy to extend: add another
`_via_*` helper and call it from `extract_date_taken`.
"""

from __future__ import annotations

import struct
from datetime import datetime
from typing import Optional

# EXIF / TIFF tag ids
_TAG_DATETIME = 0x0132            # DateTime (file change) - base IFD
_TAG_EXIF_IFD_POINTER = 0x8769    # pointer to the Exif sub-IFD
_TAG_DATETIME_ORIGINAL = 0x9003   # DateTimeOriginal (capture) - Exif sub-IFD
_TAG_DATETIME_DIGITIZED = 0x9004  # DateTimeDigitized - Exif sub-IFD

# How much of a JPEG to read when scanning for EXIF. An APP1 segment is at most
# ~64KB and sits near the start of the file, so this is plenty.
_JPEG_HEAD_BYTES = 256 * 1024


def _parse_exif_datetime(value: str) -> Optional[str]:
    """Normalise an EXIF datetime string to ISO 8601."""
    if not value:
        return None
    value = value.replace("\x00", "").strip()
    if not value or value.startswith("0000"):
        return None
    for fmt in (
        "%Y:%m:%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y:%m:%d",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(value, fmt).isoformat()
        except ValueError:
            continue
    return None


def _via_pillow(filepath: str) -> Optional[str]:
    try:
        from PIL import Image  # type: ignore
    except Exception:
        return None

    # Enable HEIC/HEIF support if pillow-heif is available.
    try:  # pragma: no cover - optional dependency
        import pillow_heif  # type: ignore

        pillow_heif.register_heif_opener()
    except Exception:
        pass

    try:
        with Image.open(filepath) as img:
            exif = img.getexif()
    except Exception:
        return None

    if not exif:
        return None

    # DateTimeOriginal / Digitized live in the Exif sub-IFD.
    try:
        sub_ifd = exif.get_ifd(_TAG_EXIF_IFD_POINTER)
    except Exception:
        sub_ifd = {}

    for tag in (_TAG_DATETIME_ORIGINAL, _TAG_DATETIME_DIGITIZED):
        val = sub_ifd.get(tag) if sub_ifd else None
        if val:
            iso = _parse_exif_datetime(str(val))
            if iso:
                return iso

    val = exif.get(_TAG_DATETIME)
    if val:
        return _parse_exif_datetime(str(val))

    return None


def _read_tiff_datetime(tiff: bytes) -> Optional[str]:
    """Parse a raw TIFF/EXIF block and return the capture date (ISO 8601)."""
    if len(tiff) < 8:
        return None

    byte_order = tiff[:2]
    if byte_order == b"II":
        endian = "<"
    elif byte_order == b"MM":
        endian = ">"
    else:
        return None

    (magic,) = struct.unpack(endian + "H", tiff[2:4])
    if magic != 42:
        return None
    (ifd0_offset,) = struct.unpack(endian + "I", tiff[4:8])

    def read_ifd(offset: int) -> dict:
        entries: dict = {}
        if offset <= 0 or offset + 2 > len(tiff):
            return entries
        (count,) = struct.unpack(endian + "H", tiff[offset : offset + 2])
        ptr = offset + 2
        for _ in range(count):
            if ptr + 12 > len(tiff):
                break
            tag, typ, cnt = struct.unpack(endian + "HHI", tiff[ptr : ptr + 8])
            value_field = tiff[ptr + 8 : ptr + 12]
            entries[tag] = (typ, cnt, value_field)
            ptr += 12
        return entries

    def ascii_value(entry) -> Optional[str]:
        typ, cnt, value_field = entry
        if typ != 2 or cnt == 0:  # type 2 == ASCII
            return None
        if cnt <= 4:
            raw = value_field[:cnt]
        else:
            (offset,) = struct.unpack(endian + "I", value_field)
            raw = tiff[offset : offset + cnt]
        return raw.split(b"\x00", 1)[0].decode("ascii", "ignore")

    ifd0 = read_ifd(ifd0_offset)

    if _TAG_EXIF_IFD_POINTER in ifd0:
        (_, _, value_field) = ifd0[_TAG_EXIF_IFD_POINTER]
        (sub_offset,) = struct.unpack(endian + "I", value_field)
        sub_ifd = read_ifd(sub_offset)
        for tag in (_TAG_DATETIME_ORIGINAL, _TAG_DATETIME_DIGITIZED):
            if tag in sub_ifd:
                iso = _parse_exif_datetime(ascii_value(sub_ifd[tag]) or "")
                if iso:
                    return iso

    if _TAG_DATETIME in ifd0:
        iso = _parse_exif_datetime(ascii_value(ifd0[_TAG_DATETIME]) or "")
        if iso:
            return iso

    return None


def _jpeg_exif_block(data: bytes) -> Optional[bytes]:
    """Return the raw EXIF/TIFF bytes from a JPEG's APP1 segment, if present."""
    if data[:2] != b"\xff\xd8":
        return None
    i = 2
    n = len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        # Standalone markers without a length payload.
        if marker == 0xD8 or marker == 0xD9 or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xDA:  # Start of Scan: image data begins, no more metadata.
            break
        (seg_len,) = struct.unpack(">H", data[i + 2 : i + 4])
        seg_start = i + 4
        seg_end = i + 2 + seg_len
        if marker == 0xE1:  # APP1
            segment = data[seg_start:seg_end]
            if segment[:6] == b"Exif\x00\x00":
                return segment[6:]
        i = seg_end
    return None


def _via_jpeg_bytes(filepath: str) -> Optional[str]:
    try:
        with open(filepath, "rb") as fh:
            head = fh.read(_JPEG_HEAD_BYTES)
    except OSError:
        return None
    tiff = _jpeg_exif_block(head)
    if not tiff:
        return None
    return _read_tiff_datetime(tiff)


def extract_date_taken(
    filepath: str,
    content_type: Optional[str] = None,
) -> Optional[str]:
    """Return the capture date (ISO 8601) for *filepath*, or None.

    Tries Pillow first (broad format support), then a built-in JPEG EXIF
    reader so JPEGs work without any extra dependencies.
    """
    iso = _via_pillow(filepath)
    if iso:
        return iso
    return _via_jpeg_bytes(filepath)
