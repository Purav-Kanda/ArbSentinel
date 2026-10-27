"""Lets `python -m arbsentinel ...` work, which needs no PATH setup (handy on Windows)."""

import sys

from arbsentinel.cli import main

sys.exit(main())
