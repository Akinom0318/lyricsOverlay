# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build. Used by build.ps1 and by the release workflow alike, so the
local and CI binaries come out of the same recipe.

One file, no console: the point of the download is that someone can run a single
.exe without installing Python. The costs are a slower first start (the bundle
unpacks to a temp directory each launch) and the occasional antivirus false
positive, both of which come with the territory for packaged Python on Windows.

Qt is large and most of it is unused here — one frameless window, a menu and two
sliders — so the modules below are excluded to keep the download reasonable.
"""

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "PySide6.QtNetwork",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuick3D",
        "PySide6.QtQuickWidgets",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.QtCharts",
        "PySide6.QtDataVisualization",
        "PySide6.QtSql",
        "PySide6.QtTest",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        "PySide6.QtDesigner",
        "PySide6.QtHelp",
        "PySide6.QtOpenGL",
        "PySide6.QtOpenGLWidgets",
        "PySide6.QtSvgWidgets",
        "PySide6.QtPrintSupport",
        "PySide6.QtBluetooth",
        "PySide6.QtSerialPort",
        "PySide6.QtPositioning",
        "PySide6.QtNfc",
        "PySide6.QtWebSockets",
        "PySide6.QtWebChannel",
        # Only Qt modules are excluded. Trimming the standard library as well
        # looked like free savings and was not: dropping `email` broke the build
        # at startup, because urllib3 imports it and therefore so does requests.
        "tkinter",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="lyricsOverlay",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    # No console window: this is a desktop widget, and a stray black terminal
    # behind a transparent overlay would be the first thing anyone reported.
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
