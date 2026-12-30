"""``python -m gui`` 入口。"""
from __future__ import annotations

import sys

from .electron_launcher import main

if __name__ == "__main__":
    sys.exit(main())
