# Video Slideshow Maker

[![CI](https://github.com/owenaslin/slideshowmaker/actions/workflows/ci.yml/badge.svg)](https://github.com/owenaslin/slideshowmaker/actions/workflows/ci.yml)

A desktop GUI for building MP4 video slideshows from your photos and videos, with music, transitions, captions, and more. No subscription, no watermark — runs entirely on your machine.

> **Windows users:** grab a pre-built installer from the [Releases](https://github.com/owenaslin/slideshowmaker/releases) page — no Python or ffmpeg install required.

---

## Features

**Media**
- Mix photos (JPG, PNG, GIF, BMP, WEBP, TIFF, HEIC/HEIF) and videos (MP4, MOV, AVI, MKV, etc.)
- Drag-and-drop reorder, or Cut (Ctrl+X) / Paste (Ctrl+V)
- Per-item captions
- Optional title card image at the start
- Blurred-background fill for portrait photos on a landscape canvas

**Music**
- Multiple audio tracks (MP3, WAV, AAC, M4A, OGG, FLAC, WMA)
- Crossfade between songs and end fade-out
- Music ducking under video clips
- Auto-fit photo duration to music length, or snap to BPM

**Transitions**
- Crossfade, Dip to Black, or None (Cut)
- Adjustable transition duration

**Output**
- Resolutions: 1080p, 720p, 4K, Vertical/Reels (1080×1920), Square (1080×1080)
- Auto-detect hardware encoding (NVIDIA, Intel, AMD) with software fallback
- Quality presets: Fast, Balanced, High Quality
- Save and reload projects (`.ssproj`)

---

## Download (Windows)

Download `SlideshowMaker-<version>-Setup.exe` from the [latest release](https://github.com/owenaslin/slideshowmaker/releases/latest) and run it. It installs for your user account only, so it doesn't need admin rights, and adds desktop and Start menu shortcuts. ffmpeg is bundled — nothing else to install.

The installer isn't code-signed, so Windows may show a warning before it runs.

---

## Run from Source

**Requirements**
- Python 3.9 or later (standard library only — no `pip install` needed for the app itself)
- [ffmpeg](https://ffmpeg.org/download.html) available on `PATH`
  - Windows: `winget install ffmpeg`
  - macOS: `brew install ffmpeg`
  - Linux: `sudo apt install ffmpeg`

```bash
git clone https://github.com/owenaslin/slideshowmaker.git
cd slideshowmaker
python -m slideshowmaker
# or: python slideshow_maker.py
```

---

## Build a Standalone Executable (Windows)

Produces a self-contained folder in `dist/SlideshowMaker/` with ffmpeg bundled.

```bash
pip install pyinstaller

# Copy ffmpeg.exe and ffprobe.exe into vendor/ffmpeg/
mkdir vendor\ffmpeg
# (download from https://ffmpeg.org/download.html and copy the two .exe files here)

pyinstaller SlideshowMaker.spec
```

---

## Project Structure

```
slideshowmaker/
  app.py          — main window and UI layout
  media.py        — media list: add, remove, reorder, cut/paste
  mediaview.py    — grid and list views, selection, drag-reorder
  music.py        — music playlist and BPM estimator
  preview.py      — thumbnail previews
  rendering.py    — ffmpeg encode pipeline
  color.py        — color matching and HDR conversion
  ffmpeg_utils.py — encoder detection and probing
  ffmpeg_setup.py — startup ffmpeg check, optional download (Windows)
  settings.py     — timing controls and output picker
  project.py      — save/load .ssproj project files
  constants.py    — file types, resolutions, config
  theme.py        — dark-theme colour tokens
  widgets.py      — reusable UI components
  helpers.py      — small shared pure functions
tests/
  test_timing.py       — clip timing, fit-to-music and playlist length
  test_ffmpeg_utils.py — encoder arguments and probe caching
  test_media.py        — list reordering, removal and invalid-file marks
  test_photo_pipeline.py — photo, clip and transition pieces, and full renders
  test_thumbnails.py   — thumbnails show the whole photo, tiled HEIC included
  test_render_length.py — finished videos match their timeline's length
  test_cancel.py       — cancelling stops cleanly before the output file
  test_imports.py      — non-GUI modules import without tkinter
```

## Development

The tests need only the standard library: no tkinter or display. The
photo-pipeline and render-length tests also need ffmpeg and are skipped without it.

```bash
python -m unittest discover -s tests
pip install -e ".[dev]" && ruff check .
```

---

## License

[MIT](LICENSE) © Owen Aslin
