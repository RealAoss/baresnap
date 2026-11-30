"""baresnap: remove location and other hidden metadata from photos before
sharing them, and optionally make them smaller.

Reads EXIF (including GPS), XMP, IPTC, comments and PNG text, writes a clean
copy next to the original, and checks the copy afterwards. Offline.
"""

__version__ = "0.2.0"
