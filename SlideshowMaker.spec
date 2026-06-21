# -*- mode: python ; coding: utf-8 -*-
#
# One-folder (onedir) build that bundles ffmpeg.exe + ffprobe.exe so the app
# is self-contained and needs no system ffmpeg install. The binaries are read
# from vendor/ffmpeg/ (copied there locally; not committed). At runtime
# find_and_patch_ffmpeg_path() prepends the bundle dir to PATH.

a = Analysis(
    ['slideshow_maker.py'],
    pathex=[],
    binaries=[
        ('vendor/ffmpeg/ffmpeg.exe', '.'),
        ('vendor/ffmpeg/ffprobe.exe', '.'),
    ],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,          # onedir: binaries/datas are gathered by COLLECT
    name='SlideshowMaker',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=['ffmpeg.exe', 'ffprobe.exe'],   # don't UPX the huge ffmpeg binaries
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=['ffmpeg.exe', 'ffprobe.exe'],
    name='SlideshowMaker',
)
