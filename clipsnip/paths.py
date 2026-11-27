"""Application folder layout.

The application folder is the folder containing ClipSnip.exe when built, or the
repository root when running from source. It always contains:

    source/   media files to snip from
    target/   one sub folder per project, holding that project's snippets
"""

from __future__ import annotations

import sys
from pathlib import Path


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def source_dir() -> Path:
    return app_dir() / "source"


def target_dir() -> Path:
    return app_dir() / "target"


def ensure_app_folders() -> None:
    source_dir().mkdir(parents=True, exist_ok=True)
    target_dir().mkdir(parents=True, exist_ok=True)
