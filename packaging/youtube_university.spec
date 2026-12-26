# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for YouTube University (one-folder Windows build).

Build with:  python packaging/build_installer.py
or directly: python -m PyInstaller --noconfirm --clean packaging/youtube_university.spec
"""

import os

from PyInstaller.utils.hooks import collect_all

PROJECT_ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 - SPECPATH is set by PyInstaller
PACKAGING = os.path.join(PROJECT_ROOT, "packaging")

ASSETS = os.path.join(PACKAGING, "assets")

datas = [
    (os.path.join(PROJECT_ROOT, "docs", "GOOGLE_SETUP.md"), "docs"),
    (os.path.join(PROJECT_ROOT, "README.md"), "."),
    (os.path.join(PROJECT_ROOT, "client_secret.json.example"), "."),
    # Branding assets: window icon + header logo (config.resource_path("assets", ...))
    (os.path.join(ASSETS, "app.ico"), "assets"),
    (os.path.join(ASSETS, "logo.png"), "assets"),
    (os.path.join(ASSETS, "logo-64.png"), "assets"),
]
binaries = []
hiddenimports = [
    "youtube_university",
    "youtube_university.gui",
    "youtube_university.cli",
    "youtube_university.app_updates",
]

# These packages load modules/data dynamically, so collect them explicitly.
for package in (
    "selenium",
    "googleapiclient",
    "google_auth_oauthlib",
    "google.auth",
    "google.oauth2",
    "bs4",
    "requests",
    "certifi",
    "PIL",  # Library tab cover thumbnails (PIL.Image, PIL.ImageTk)
):
    try:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
        datas += pkg_datas
        binaries += pkg_binaries
        hiddenimports += pkg_hidden
    except Exception as exc:  # pragma: no cover - build-time diagnostics only
        print(f"collect_all({package!r}) failed: {exc}")

a = Analysis(
    [os.path.join(PROJECT_ROOT, "app.py")],
    pathex=[PROJECT_ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tests", "pytest", "numpy", "pandas", "matplotlib", "IPython", "notebook"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="YouTubeUniversity",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(PACKAGING, "assets", "app.ico"),
    version=os.path.join(PACKAGING, "version_info.txt"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="YouTubeUniversity",
)
