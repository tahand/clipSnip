# PyInstaller spec – build with:  pyinstaller ClipSnip.spec
from PyInstaller.utils.hooks import collect_all

ff_datas, ff_binaries, ff_hidden = collect_all("imageio_ffmpeg")

a = Analysis(
    ["main.py"],
    binaries=ff_binaries,
    datas=ff_datas,
    hiddenimports=ff_hidden + ["PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets"],
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtPdf"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ClipSnip",
    console=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="ClipSnip")
