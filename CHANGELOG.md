# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

### Changed
- Much faster photo rendering: each photo is decoded, scaled and captioned once instead of once per output frame
- Faster video clip rendering: each clip is decoded once into its final pieces, and surplus frames (such as 60 fps phone video in a 30 fps slideshow) are dropped before scaling
- Video clips are decoded on the graphics chip on Windows when hardware encoding is in use, with automatic software fallback
- Smaller output files when transitions are used: segments are no longer stored as all keyframes
- Music playlists are joined losslessly before the final mix instead of being encoded twice

### Fixed
- Slideshows with transitions and music lost about one transition length per join from the end
- Sound from video clips was missing during transitions
- GIF and HEIC photos failed to render, including iPhone photos stored as tiles

## [1.0.0] - 2026-06-21

### Added
- Initial public release
- Dark-theme GUI (tkinter)
- Photo and video import with drag-and-drop reorder and Ctrl+X/V cut-paste
- Music playlist with crossfade between songs, end fade-out, and music ducking
- Auto-fit photo duration to music length; beat-sync (BPM snap)
- Transitions: Crossfade, Fade to Black, Cut, Zoom In, Zoom Out, Wipe Left, Wipe Right
- Blurred background fill for portrait photos on landscape canvas
- Resolutions: 1080p, 720p, 4K, Vertical/Reels, Square
- Hardware encoder auto-detection (NVENC, QSV, AMF) with software fallback
- Quality presets: Fast, Balanced, High Quality
- Per-item captions and optional title card image
- Save/load project files (`.ssproj`)
- Live duration estimate in the UI
- HiDPI (high-DPI display) awareness on Windows
- Self-contained Windows build with bundled ffmpeg via PyInstaller
