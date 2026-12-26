"""Entry point: ``python3 -m opendroid``."""

import os
import sys

if __package__ in (None, ""):
    # Allow running this file directly (used by the .app launcher).
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from opendroid.cli import main
else:
    from .cli import main

if __name__ == "__main__":
    sys.exit(main() or 0)
