"""Extensible image post-processing pipeline.

Photos come down in whatever format Google stored them (JPEG, PNG, HEIC, MP4,
...). This module gives you a clean place to transform files *after* they are
downloaded -- for example converting HEIC to JPEG, generating thumbnails, or
stripping EXIF.

To add your own step:
  1. Subclass `ImageProcessor` and implement `process()`.
  2. Register it in `REGISTRY` under a short name.
  3. Enable it via config/CLI: `--processor my_step`.

By default the pipeline is empty, so nothing is altered.
"""

from __future__ import annotations

import os
from typing import Callable, Dict, List, Type

# A processor receives the manifest PhotoEntry (as a dataclass) and the path to
# the just-downloaded file. It returns a list of paths it produced (which may be
# empty if it did not apply to this file).


class ImageProcessor:
    """Base class for a single post-download transformation."""

    name: str = "base"

    def applies_to(self, filepath: str) -> bool:
        """Override to cheaply skip files this processor does not handle."""
        return True

    def process(
        self,
        entry,  # manifest.PhotoEntry
        filepath: str,
        output_dir: str,
        logger: Callable[[str], None] = print,
    ) -> List[str]:
        raise NotImplementedError


class HeicToJpegProcessor(ImageProcessor):
    """Convert .heic/.heif files to .jpg.

    Requires the optional dependencies `Pillow` and `pillow-heif`:
        pip install Pillow pillow-heif
    """

    name = "heic_to_jpeg"

    def applies_to(self, filepath: str) -> bool:
        return filepath.lower().endswith((".heic", ".heif"))

    def process(self, entry, filepath, output_dir, logger=print) -> List[str]:
        if not self.applies_to(filepath):
            return []
        try:
            import pillow_heif  # type: ignore
            from PIL import Image  # type: ignore
        except Exception as exc:  # pragma: no cover - optional dependency
            logger(
                f"[{self.name}] skipped: install Pillow and pillow-heif to "
                f"enable HEIC conversion ({exc})."
            )
            return []

        pillow_heif.register_heif_opener()
        out_path = os.path.splitext(filepath)[0] + ".jpg"
        with Image.open(filepath) as img:
            img.convert("RGB").save(out_path, "JPEG", quality=95)
        logger(f"[{self.name}] {os.path.basename(filepath)} -> "
               f"{os.path.basename(out_path)}")
        return [out_path]


# name -> processor class
REGISTRY: Dict[str, Type[ImageProcessor]] = {
    HeicToJpegProcessor.name: HeicToJpegProcessor,
}


class ProcessorPipeline:
    """Runs a list of processors over each downloaded file."""

    def __init__(self, processors: List[ImageProcessor] | None = None):
        self.processors = processors or []

    def __bool__(self) -> bool:
        return bool(self.processors)

    def run(
        self,
        entry,
        filepath: str,
        output_dir: str,
        logger: Callable[[str], None] = print,
    ) -> List[str]:
        produced: List[str] = []
        for processor in self.processors:
            try:
                if not processor.applies_to(filepath):
                    continue
                produced.extend(
                    processor.process(entry, filepath, output_dir, logger) or []
                )
            except Exception as exc:  # keep going; one bad file shouldn't stop all
                logger(f"[{processor.name}] error on {filepath}: {exc}")
        return produced


def build_pipeline(names: List[str]) -> ProcessorPipeline:
    """Build a pipeline from registered processor names."""
    processors: List[ImageProcessor] = []
    for name in names:
        cls = REGISTRY.get(name)
        if cls is None:
            raise KeyError(
                f"Unknown processor {name!r}. Available: "
                f"{', '.join(sorted(REGISTRY)) or '(none)'}"
            )
        processors.append(cls())
    return ProcessorPipeline(processors)
