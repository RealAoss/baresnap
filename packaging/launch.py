"""Entry point for the packaged app (PyInstaller runs this as __main__)."""
import sys

from baresnap.app import main

if __name__ == "__main__":
    sys.exit(main())
