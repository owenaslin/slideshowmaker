# Changelog

All notable changes to this project will be documented in this file.

## [1.1.0] - 2026-12-30

### Changed
- Much faster photo rendering: each photo is decoded, scaled and captioned once instead of once per output frame
- Faster video clip rendering: each clip is decoded once into its final pieces, and surplus frames (such as 60 fps phone video in a 30 fps slideshow) are dropped before scaling
- Video clips are decoded on the graphics chip on Windows when hardware encoding is in use, with automatic software fallback
- More photos and transitions are processed at once, especially with Intel graphics
- Smaller output files when transitions are used: segments are no longer stored as all keyframes
- Music playlists are joined losslessly before the final mix instead of being encoded twice

### Fixed
- Slideshows with music and transitions no longer lose their ending, and videos'
  own sound no longer drops out during transitions
- Long slideshows are now exactly as long as their timeline. Each join added about
  0.02 s, so with a few hundred photos the music faded out seconds before the end
- The app now starts on Python 3.9, as documented; it previously crashed on import
- Invalid files are marked in the media list as soon as validation finds them, and
  the mark clears if the file is readable when re-added
- Removing a file also discards its caption and invalid mark
- Cancelling while clips or songs are being joined stops at once, without touching
  the output file, and a new render can't start until the old one has stopped
- Checkboxes scale with the display's DPI
- On macOS and Linux, a missing ffmpeg shows install instructions instead of
  offering a Windows download
- Photos and videos now show the right colors when mixed; one or the other was
  slightly off, because they use different color standards
- HDR video, such as most iPhone clips, is converted to standard colors instead of
  looking washed out
- If the graphics chip fails partway through, that piece is redone in software
  instead of the whole render failing
- Captions keep the same relative size at every resolution; they were half-size at 4K
- Large photos on slow or cloud-synced drives are less likely to be marked invalid
- GIF and HEIC photos now render, including iPhone photos stored as tiles, which
  also get thumbnails

## [1.0.0] - 2026-06-21

### Added
- Initial public release
- Dark-theme GUI (tkinter)
- Photo and video import with drag-and-drop reorder and Ctrl+X/V cut-paste
- Music playlist with crossfade between songs, end fade-out, and music ducking
- Auto-fit photo duration to music length; beat-sync (BPM snap)
- Transitions: Crossfade, Dip to Black, or None (Cut)
- Blurred background fill for portrait photos on landscape canvas
- Resolutions: 1080p, 720p, 4K, Vertical/Reels, Square
- Hardware encoder auto-detection (NVENC, QSV, AMF) with software fallback
- Quality presets: Fast, Balanced, High Quality
- Per-item captions and optional title card image
- Save/load project files (`.ssproj`)
- Live duration estimate in the UI
- HiDPI (high-DPI display) awareness on Windows
- Self-contained Windows build with bundled ffmpeg via PyInstaller
