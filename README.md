# baresnap

[![Build apps](https://github.com/RealAoss/baresnap/actions/workflows/build.yml/badge.svg)](https://github.com/RealAoss/baresnap/actions/workflows/build.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

A small desktop app for Windows and macOS that removes the location and other
hidden data from photos before you share them, and can make them smaller. It
works offline; your photos never leave the computer.

<p align="center"><img src="packaging/baresnap.png" width="96" alt=""></p>

## What it does

1. **Pick photos or a folder.** JPEG, PNG, WebP and TIFF.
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

- **HEIC/HEIF is not supported** (the iPhone default), nor AVIF, GIF, camera
  RAW (DNG, CR2, NEF, ARW...) or video. On an iPhone, share the photo as JPEG
  or set *Settings > Camera > Formats > Most Compatible*, then clean that.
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

## Build the apps yourself

```
pip install . "pywebview>=5" "pyinstaller>=6.10"
pyinstaller packaging/baresnap.spec
```

The result is `dist/baresnap.exe` on Windows and `dist/baresnap.app` on macOS.
PyInstaller does not cross-compile: build the Windows app on Windows and the
macOS app on a Mac. `python packaging/make_icon.py` redraws the icons.

## Privacy

This program will not transfer any information to other networked systems
unless specifically requested by the user or the person installing or
operating it.

baresnap makes no network connections. It reads the photos you pick, writes
the clean copies where you choose, and keeps nothing else. It uses
[Pillow](https://python-pillow.github.io/) to read and write images.

## Uninstall

baresnap is not installed into the system and changes no system settings.

- **Windows:** delete `baresnap-windows.exe`.
- **macOS:** drag `baresnap.app` from Applications to the Trash.
- **From source:** `pip uninstall baresnap`.

## License

MIT
