# baresnap

[![Build apps](https://github.com/RealAoss/baresnap/actions/workflows/build.yml/badge.svg)](https://github.com/RealAoss/baresnap/actions/workflows/build.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

A small desktop app for Windows and macOS that removes the location and other
hidden data from photos before you share them, and can make them smaller. It
works offline; your photos never leave the computer. It reads JPEG, PNG,
WebP, TIFF and iPhone HEIC photos, and the window is in English or Arabic.

<p align="center"><img src="packaging/baresnap.png" width="96" alt=""></p>

![baresnap showing three photos with a location: an iPhone JPEG and two HEIC photos](docs/screenshot-en.png)

After saving, every clean copy is read again and checked:

![The result: four clean copies, the two HEIC photos converted to JPEG, each with "No location"](docs/screenshot-result.png)

## What it does

1. **Pick photos or a folder.** JPEG, PNG, WebP, TIFF and HEIC/HEIF (iPhone).
2. **See what they reveal.** For each photo: file size, dimensions, and
   - the GPS location (coordinates rounded to 3 decimals, about 100 m) with a
     clear *Has location* badge,
   - camera make, model, lens and serial number,
   - the date taken,
   - the editing software,
   - author, copyright, description and comments (EXIF, Windows XP tags, JPEG
     comments, PNG text chunks such as `Author` or AI-generator `parameters`),
   - an embedded thumbnail (a small copy of the original picture, which may
     show what you cropped out),
   - XMP and IPTC blocks, maker notes, multi-picture data and data hidden
     after the end of the picture.
3. **Choose options.** Remove everything (default) or keep only the date
   taken; optionally limit the long side to 2048, 1600, 1280 or 1024 pixels;
   JPEG and WebP quality (default 90).
4. **Save clean copies** next to the originals as `name.clean.jpg` (or into a
   folder you choose). Each copy is then read back and checked: the result
   shows the size before and after and a *No location* check per file.

### How cleaning works, and the quality trade-off

- **Upright JPEG or WebP at its original size: no re-encoding.** baresnap
  copies the file block by block and leaves out every metadata block (EXIF,
  XMP, IPTC/Photoshop, comments, application blocks, extra images). The
  compressed picture data is copied byte for byte, so the picture is exactly
  the same as before. The quality setting is not used.
- **A photo with a rotation flag** (phones often store a photo sideways with
  a flag that says "turn me"): baresnap turns the pixels upright first,
  because removing the flag alone would leave the photo sideways. Turning
  needs decoding, so JPEG and WebP are **re-encoded at the chosen quality**,
  which loses a little detail. At quality 90 this is hard to see, but it is
  not zero.
- **Resizing** always re-encodes JPEG and WebP at the chosen quality.
- **PNG and TIFF** are re-saved; both are lossless formats, so the pixels stay
  the same.
- **HEIC/HEIF (iPhone)** is read and always saved as a **new JPEG**
  (`IMG_0412.HEIC` becomes `IMG_0412.clean.jpg`) at the chosen quality,
  upright. baresnap never writes HEIC: it has a HEIC decoder only, no
  encoder (see [Open-source components](#open-source-components)). The
  thumbnails, depth map, HDR gain map and other extra images inside a HEIC
  file are not copied.
- You can turn off *Do not re-encode when it is not needed* to always
  re-encode (for example, to make every file smaller).

The **colour profile (ICC) is kept**. It describes how to show the colours,
not who you are or where you were, and removing it can make colours look
wrong. The JPEG density (DPI) is kept for the same reason.

Originals are never changed. An existing file is never overwritten: if
`name.clean.jpg` already exists, baresnap writes `name.clean-2.jpg`, and so
on. File and folder names in any script (Arabic, for example) and with spaces
work.

## What it does NOT do

- **HEIC is converted, not kept as HEIC.** A clean HEIC photo is a JPEG, so
  it loses the small extra detail of re-encoding, its HDR effect (the gain
  map) and its portrait depth map. The colour profile is kept when the HEIC
  file carries one (iPhone photos usually do); a HEIC with only a colour *tag* (nclx)
  gets no profile in the JPEG, and its colours can look a little flatter on
  wide-gamut screens. 10-bit HEIC is reduced to 8-bit.
- AVIF, GIF, camera RAW (DNG, CR2, NEF, ARW...) and video are not supported.
- It removes data stored *around* the picture, not what is visible *in* it:
  faces, street signs, house numbers, screens, reflections and landmarks stay.
- It does not edit or remove metadata in place: you always get a new file.
- Animated WebP and multi-page TIFF files are refused.
- A TIFF is re-saved with LZW compression, so its file size can change.
- Apps and websites you share with may add their own data or keep the
  original; baresnap only controls the file it writes.
- It has not been tested against every camera's maker notes or every
  editor's XMP; the check after saving looks for EXIF, GPS, XMP, IPTC,
  Photoshop blocks, comments, PNG text, thumbnails and trailing data, and
  reports anything it finds.

## Arabic interface

The window has an English / العربية switch at the top. In Arabic the whole
layout runs right to left, and every label, message and count is in Arabic;
file names, paths and numbers stay left to right. The first time, baresnap
follows the language of your system; it remembers your choice afterwards.

![baresnap in Arabic](docs/screenshot-ar.png)

## Download

From the [latest release](https://github.com/RealAoss/baresnap/releases/latest):

- **Windows 10 and 11:** `baresnap-windows.exe`. Double-click it. Windows
  SmartScreen may say it protected your PC, because the app is not signed:
  choose *More info*, then *Run anyway*. The window uses Microsoft Edge
  WebView2, which Windows 10 and 11 already have.
  If **Smart App Control** is on (Windows 11: *Windows Security → App &
  browser control*), it blocks unsigned apps outright and offers no
  *Run anyway*. The app is not code-signed yet, so with Smart App Control
  on, use [Run from source](#run-from-source) instead.
- **macOS (Apple silicon, M1 and later):** `baresnap-macos-apple-silicon.zip`.
- **macOS (Intel):** `baresnap-macos-intel.zip`.

  Unzip it and move `baresnap.app` to Applications. The app is not notarised
  by Apple, so the first time macOS refuses to open it: open *System Settings
  → Privacy & Security*, scroll down and click *Open Anyway* (on older macOS,
  right-click the app and choose *Open*).

Every build is made from this repository by
[GitHub Actions](.github/workflows/build.yml), and the release page lists
which commit it came from.

## Run from source

Python 3.10 or newer:

```
pip install "baresnap[window] @ git+https://github.com/RealAoss/baresnap"
baresnap
```

Without `pywebview` (or with `baresnap --browser`) the same page opens in your
default browser, served from `127.0.0.1` only. The browser has no file
dialogs, so there you type or paste the path of a photo or folder. That local
server answers only requests that carry a random token made for each run, so
other web pages cannot use it.

Tests: `python -m unittest discover -s tests`. They create their own sample
photos (EXIF with GPS, rotation, camera data, PNG text, XMP, IPTC, thumbnails).
The HEIC test photos are written by `tests/heic_maker.py`, a small pure-Python
writer that stores the picture as uncompressed HEVC blocks, so the tests need
no HEVC encoder. The update check is tested with mocked answers: the tests
make no network requests.

## Build the apps yourself

```
pip install . "pi-heif>=1.0" "pywebview>=5" "pyinstaller>=6.10"
pyinstaller packaging/baresnap.spec
```

Do not install `pillow-heif` in the build environment: its wheels include the
GPL x265 encoder. The spec file stops the build if a GPL HEIC library would be
bundled, and also if `libheif` or `libde265` is missing.

The result is `dist/baresnap.exe` on Windows and `dist/baresnap.app` on macOS.
PyInstaller does not cross-compile: build the Windows app on Windows and the
macOS app on a Mac. `python packaging/make_icon.py` redraws the icons.

## Privacy

This program will not transfer any information to other networked systems
unless specifically requested by the user or the person installing or
operating it.

The only network request baresnap can make is the update check, and only
when you click *Check for updates*: one request to
`https://api.github.com/repos/RealAoss/baresnap/releases/latest`. It sends
nothing but the request itself (with `baresnap/<version>` as its user agent).
Nothing is sent at start-up or in the background. If a newer version exists,
the button offers to open the release page in your browser.

Apart from that, baresnap reads the photos you pick, writes the clean copies
where you choose, and keeps nothing else (only the chosen interface language,
stored by the window itself).

## Uninstall

baresnap is not installed into the system and changes no system settings.

- **Windows:** delete `baresnap-windows.exe`.
- **macOS:** drag `baresnap.app` from Applications to the Trash.
- **From source:** `pip uninstall baresnap`.

## Open-source components

baresnap itself is MIT licensed. The apps you download also contain:

| Component | Licence | Used for | Source |
|---|---|---|---|
| [Python](https://www.python.org/) | PSF License 2.0 | runs the app | https://github.com/python/cpython |
| [Pillow](https://python-pillow.github.io/) and the image libraries in its wheels | MIT-CMU (HPND); libjpeg-turbo, libpng, libtiff, libwebp, zlib and others under their own permissive licences | reading and writing JPEG, PNG, WebP, TIFF | https://github.com/python-pillow/Pillow |
| [pywebview](https://pywebview.flowrl.com/) | BSD-3-Clause | the window | https://github.com/r0x0r/pywebview |
| [pi-heif](https://pypi.org/project/pi-heif/) | BSD-3-Clause | HEIC reading (Python part) | https://github.com/bigcat88/pillow_heif |
| [libheif](https://github.com/strukturag/libheif) | **LGPL-3.0** | HEIC reading | https://github.com/strukturag/libheif (tag of the version shown at the bottom of the window, e.g. `v1.23.0`) |
| [libde265](https://github.com/strukturag/libde265) | **LGPL-3.0** | HEVC decoding | https://github.com/strukturag/libde265 (the Windows build reports 1.1.1) |
| MinGW-w64 runtime: libstdc++, libgcc (Windows only) | GPL-3.0 **with the GCC Runtime Library Exception**, which allows use in programs under any licence | needed by libheif and libde265 | https://gcc.gnu.org/ |
| MinGW-w64 runtime: libwinpthread (Windows only) | MIT and BSD | needed by libheif and libde265 | https://github.com/mingw-w64/mingw-w64 |

libheif and libde265 are shipped unmodified, as separate shared libraries
(`libheif-*.dll` and `libde265-*.dll` on Windows, `libheif.*.dylib` and
`libde265.*.dylib` inside `baresnap.app` on macOS), exactly as they come in the
pi-heif wheels. You can use your own builds of them by running baresnap from
source or building it yourself (see above). The list is also in
`THIRD-PARTY-NOTICES.txt` inside the apps. The LGPL-3.0 text is at
https://www.gnu.org/licenses/lgpl-3.0.html.

**No GPL code is shipped.** HEIC support deliberately uses `pi-heif`, the
decode-only build of `pillow-heif`, and not `pillow-heif` itself: the
`pillow-heif` wheels (version 1.9.0 checked, Windows and macOS) include the
x265 HEVC encoder (GPL-2.0) and their `libheif` is linked directly to it, so
it cannot be left out without breaking HEIC reading. The `pi-heif` wheels
contain only libheif and libde265 (plus the MinGW runtime on Windows), and no
encoder at all, which is why baresnap can read HEIC but never writes it.

## License

MIT
