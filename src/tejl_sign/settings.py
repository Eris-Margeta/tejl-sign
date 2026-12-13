"""Saved default settings, shared by the desktop app and the MCP server."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .core import SignError, SignOptions


def config_dir() -> Path:
    if env := os.environ.get("TEJL_SIGN_CONFIG_DIR"):
        return Path(env).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "tejl-sign"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "tejl-sign"


def settings_path() -> Path:
    return config_dir() / "settings.json"


def load_settings() -> SignOptions:
    p = settings_path()
    if not p.exists():
        return SignOptions()
    try:
        return SignOptions.from_dict(json.loads(p.read_text()))
    except (ValueError, SignError):
        return SignOptions()  # broken file: fall back to defaults rather than refuse to start


def save_settings(opts: SignOptions) -> Path:
    opts.validate()
    p = settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(opts.to_dict(), indent=2, ensure_ascii=False))
    tmp.replace(p)
    return p
