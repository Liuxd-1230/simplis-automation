from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from simplis_v4.run_storage import (
    KINDS,
    check_budget,
    cleanup,
    compress_run,
    finish_run,
    fresh_directory,
    load_run,
    main,
    protect,
    raw_retention,
    register_metrics,
    register_run,
)

__all__ = [
    "KINDS",
    "check_budget",
    "cleanup",
    "compress_run",
    "finish_run",
    "fresh_directory",
    "load_run",
    "main",
    "protect",
    "raw_retention",
    "register_metrics",
    "register_run",
]

if __name__ == "__main__":
    raise SystemExit(main())
