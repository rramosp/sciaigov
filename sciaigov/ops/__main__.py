"""Entrypoint for python3 -m sciaigov.ops."""

import sys

from sciaigov.ops.cli import main

if __name__ == "__main__":
    sys.exit(main())
