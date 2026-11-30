# PyInstaller spec: one windowed app for Windows (baresnap.exe) and macOS (baresnap.app).
# Build from the repository root:  pyinstaller packaging/baresnap.spec
import os
import re
import sys

root = SPECPATH + "/.."
with open(root + "/src/baresnap/__init__.py", encoding="utf-8") as fh:
    VERSION = re.search(r'__version__ = "([^"]+)"', fh.read()).group(1)

a = Analysis(
    [root + "/packaging/launch.py"],
    pathex=[root + "/src"],
    datas=[(root + "/src/baresnap/ui", "baresnap/ui"),
           (root + "/packaging/THIRD-PARTY-NOTICES.txt", "."),
           (root + "/packaging/licenses", "licenses")],
    hiddenimports=["baresnap.api", "baresnap.app",
                   "PIL.JpegImagePlugin", "PIL.MpoImagePlugin", "PIL.PngImagePlugin",
                   "PIL.WebPImagePlugin", "PIL.TiffImagePlugin",
                   "pi_heif", "_pi_heif"],
    # pillow-heif (GPL wheels: its libheif links the x265 encoder) must never be bundled.
    excludes=["tkinter", "unittest", "pydoc", "PIL.ImageTk", "PIL.ImageQt", "pillow_heif", "_pillow_heif"],
)

# -- licence guard ------------------------------------------------------------
# HEIC is decoded by pi-heif: libheif and libde265 (LGPL-3.0), each kept as its
# own shared library, plus the MinGW runtime on Windows. No GPL code may ship:
# anything from x265 or pillow-heif is dropped, and the build stops if the
# HEIC libraries are missing or if a GPL file would still be included.
GPL = ("x265", "pillow_heif", "_pillow_heif")
dropped = [b for b in a.binaries if any(m in b[0].lower() for m in GPL)]
a.binaries = [b for b in a.binaries if b not in dropped]
for b in dropped:
    print(f"baresnap.spec: left out (GPL): {b[0]}")
names = [os.path.basename(b[0]).lower() for b in a.binaries]
for needed in ("libheif", "libde265", "_pi_heif"):
    if not any(n.startswith(needed) for n in names):
        raise SystemExit(f"baresnap.spec: {needed} is missing, HEIC would not work (is pi-heif installed?)")
if any(m in n for n in names for m in GPL) or any("pillow_heif" in p[0] for p in a.pure):
    raise SystemExit("baresnap.spec: GPL code (x265 / pillow-heif) would be bundled")
print("baresnap.spec: HEIC binaries:", ", ".join(sorted(n for n in names if "heif" in n or "de265" in n
                                                         or n.startswith(("libgcc", "libstdc", "libwinpthread")))))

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
