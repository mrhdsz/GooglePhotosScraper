# GooglePhotosScraper

Open a Google Photos album in a real browser, defeat its lazy loading, build a
manifest of every photo in the album, and download any photos that haven't been
downloaded yet. Designed to be re-run safely: each run only downloads what's new.

## How it works

Google Photos is a heavily JavaScript-driven app with two complications:

1. **Authentication.** Most albums require a signed-in Google account. Google
   blocks scripted password logins, so we sign in **once, interactively**, in a
   real browser window. The session is stored in a persistent browser profile
   directory and reused (headlessly) on every later run.
2. **Lazy loading + virtualized grid.** The album doesn't load all photos up
   front, and as you scroll, off-screen thumbnails are *removed* from the page.
   So we can't just scroll to the bottom and read the page once. Instead we
   scroll in steps and harvest whatever is currently rendered after each step,
   accumulating photo ids until the grid stops growing.

   > Note on "is the data already loaded?": Google Photos does **not** ship the
   > full list of every photo's URL in the initial HTML. The grid is fetched and
   > rendered incrementally as you scroll, which is exactly why this tool drives
   > a browser and scrolls rather than parsing a single static response.

Each grid item links to `/photo/<id>`; that `<id>` is the stable key used in the
manifest. The thumbnail's `googleusercontent.com` URL (with its `=size` suffix
stripped) is the base URL we turn into a full-resolution download by appending
`=d` (or `=dv` for videos).

Photos download in whatever format Google stored them (JPEG, PNG, HEIC, MP4,
...). An extensible post-download pipeline lets you convert/transform files
afterward (a HEIC→JPEG example is included).

## Project layout

```
google_photos_scraper/
  auth.py        # persistent browser session + interactive login
  scraper.py     # open album, scroll, harvest photo ids/URLs
  manifest.py    # JSON manifest: what we've seen / downloaded / processed
  downloader.py  # fetch full-res bytes via the authenticated session
  processors.py  # extensible post-download image pipeline (add your own)
  config.py      # configuration (defaults < YAML file < CLI flags)
  cli.py         # command line interface
main.py          # entry point
```

## Setup

Requires Python 3.9+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Download the browser Playwright drives:
python -m playwright install chromium
```

Optional (only if you enable the HEIC→JPEG processor):

```bash
pip install Pillow pillow-heif
```

## Usage

### 1. Sign in (once)

```bash
python main.py login
```

A browser window opens. Sign in to the Google account that can see your album,
wait for Google Photos to finish loading, then return to the terminal and press
Enter. The session is saved in `./.gp_profile` and reused after this.

### 2. Sync an album (scrape + download new photos)

```bash
python main.py sync "https://photos.google.com/album/AF1QipM2bdCjQBlSNteSCbLNY4rK1-R9ggJetXMQ5ZYv"
```

This scrolls the whole album, writes `downloads/manifest.json`, and downloads any
photos not already downloaded into `downloads/`. Re-run it anytime to fetch only
newly added photos.

### Other commands

```bash
# Scrape/refresh the manifest only, no downloads:
python main.py scrape "<album-url>"

# Download whatever is still pending from an existing manifest:
python main.py download

# Show manifest statistics:
python main.py status
```

After the first sync, the album URL is remembered in the manifest, so you can
omit it: `python main.py sync`.

### Useful flags

| Flag | Purpose |
| --- | --- |
| `--output-dir DIR` | Where to save photos + manifest (default `./downloads`). |
| `--user-data-dir DIR` | Browser profile holding the login (default `./.gp_profile`). |
| `--headed` | Show the browser window (handy for debugging). |
| `--browser-channel chrome` | Use installed Chrome instead of bundled Chromium. |
| `--max-scrolls N` | Cap on scroll steps (default 2000). |
| `--scroll-pause SECONDS` | Pause after each scroll so content can load (default 1.0). |
| `--stable-rounds N` | Stop after N scrolls with no new photos at the bottom (default 5). |
| `--processor NAME` | Enable a post-download processor (repeatable). |
| `--delete-original` | Remove the original after processors produce outputs. |
| `--config FILE` | Load defaults from a YAML file. |

### YAML config (optional)

```yaml
# config.yaml
album_url: "https://photos.google.com/album/AF1Qip..."
output_dir: "./downloads"
scroll_pause: 1.5
processors:
  - heic_to_jpeg
```

```bash
python main.py sync --config config.yaml
```

## The manifest

`downloads/manifest.json` records every photo ever seen and its state:

```json
{
  "album_url": "...",
  "album_id": "AF1Qip...",
  "photo_count": 123,
  "photos": {
    "AF1Qip...": {
      "id": "AF1Qip...",
      "base_url": "https://lh3.googleusercontent.com/...",
      "is_video": false,
      "downloaded": true,
      "filename": "IMG_1234.jpg",
      "size_bytes": 3145728,
      "content_type": "image/jpeg",
      "processed": false,
      "first_seen": "...",
      "downloaded_at": "..."
    }
  }
}
```

A photo counts as *new* if its id is missing from the manifest, or present but
not yet `downloaded`. The manifest is saved after each download, so an
interrupted run resumes cleanly.

## Extending: post-download image processing

Add a step in `google_photos_scraper/processors.py`:

```python
class StripExifProcessor(ImageProcessor):
    name = "strip_exif"

    def applies_to(self, filepath):
        return filepath.lower().endswith((".jpg", ".jpeg"))

    def process(self, entry, filepath, output_dir, logger=print):
        from PIL import Image
        with Image.open(filepath) as img:
            data = list(img.getdata())
            clean = Image.new(img.mode, img.size)
            clean.putdata(data)
            clean.save(filepath)
        return [filepath]

REGISTRY["strip_exif"] = StripExifProcessor
```

Then enable it: `python main.py sync --processor strip_exif`.

The included `heic_to_jpeg` processor shows the pattern for format conversion.

## Notes & limitations

- This automates the normal web UI, so it depends on Google Photos' current page
  structure. If Google changes their markup, the selectors in `scraper.py` may
  need updating.
- Use this only on albums you own or are permitted to access. Respect Google's
  Terms of Service.
- Videos are downloaded with the `=dv` suffix; very large videos may take a
  while (tune `--download-timeout-ms`).
- A small number of items may occasionally be scraped without a usable image URL
  in one pass (their thumbnail hadn't loaded). They stay pending and are picked
  up on the next run; see `missing_base_url` in `status`.
```
