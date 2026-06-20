#!/usr/bin/env python3
"""Entry point for the Google Photos album scraper.

Usage examples:
    python main.py login
    python main.py sync "https://photos.google.com/album/AF1Qip..."
    python main.py status

See README.md for full documentation.
"""

import sys

from google_photos_scraper.cli import main

if __name__ == "__main__":
    sys.exit(main())
