# Changelog

## 0.2.0 - 2026-12-01

- HEIC/HEIF photos (the iPhone default) are now read: their location, camera,
  date and other data are shown like any other photo, and the clean copy is
  saved as a JPEG (`name.clean.jpg`), upright, at the chosen quality. HEIC is
  never written. Reading uses pi-heif (libheif and libde265, LGPL-3.0, as
  separate libraries); no GPL code is included, and the build checks this.
- Arabic interface: an English / العربية switch, right-to-left layout,
  translated messages (including errors from the app) and Arabic plural forms.
  The choice is remembered.
- "Check for updates" button: one request to GitHub, only when clicked.
- Errors now carry a stable code, so the window can translate them.
- The altitude of a GPS location is now shown (0.1.0 always read it as missing).
- README: screenshots, an Arabic section, the update check in Privacy, and an
  "Open-source components" list.

## 0.1.0 - 2026-11-30

First version: shows the location, camera, date, software, author, thumbnail,
XMP and IPTC data in JPEG, PNG, WebP and TIFF photos; saves clean copies
(lossless for upright JPEG and WebP at the original size), turns photos
upright, optionally resizes them, and checks every copy afterwards. Windows
and macOS apps built by GitHub Actions.
