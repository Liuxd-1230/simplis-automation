#!/usr/bin/env python3
"""Zero-install stdlib entrypoint for SIMPLIS Automation v4."""

from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from simplis_v4.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
