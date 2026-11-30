# PyInstaller spec: one windowed app for Windows (baresnap.exe) and macOS (baresnap.app).
# Build from the repository root:  pyinstaller packaging/baresnap.spec
import re
import sys

root = SPECPATH + "/.."
with open(root + "/src/baresnap/__init__.py", encoding="utf-8") as fh:
    VERSION = re.search(r'__version__ = "([^"]+)"', fh.read()).group(1)

a = Analysis(
    [root + "/packaging/launch.py"],
    pathex=[root + "/src"],
    datas=[(root + "/src/baresnap/ui", "baresnap/ui")],
    hiddenimports=["baresnap.api", "baresnap.app",
                   "PIL.JpegImagePlugin", "PIL.MpoImagePlugin", "PIL.PngImagePlugin",
                   "PIL.WebPImagePlugin", "PIL.TiffImagePlugin"],
    excludes=["tkinter", "unittest", "pydoc", "PIL.ImageTk", "PIL.ImageQt"],
)
pyz = PYZ(a.pure)
icon = root + ("/packaging/baresnap.icns" if sys.platform == "darwin" else "/packaging/baresnap.ico")

if sys.platform == "darwin":
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="baresnap", console=False, icon=icon)
    coll = COLLECT(exe, a.binaries, a.datas, name="baresnap")
    app = BUNDLE(
        coll,
        name="baresnap.app",
        icon=icon,
        bundle_identifier="io.github.realaoss.baresnap",
        info_plist={
            "CFBundleShortVersionString": VERSION,
            "NSHighResolutionCapable": True,
            "LSApplicationCategoryType": "public.app-category.photography",
        },
    )
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="baresnap", console=False, icon=icon,
              upx=False, version=None)
