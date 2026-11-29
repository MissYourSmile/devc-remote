"""JSONC parsing built on json5."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import json5

from ..errors import ConfigError


def loads(text: str, *, source: str = "<string>") -> Any:
    try:
        return json5.loads(text)
    except Exception as exc:  # json5 raises several exception types
        raise ConfigError(f"failed to parse JSONC from {source}: {exc}") from exc


def load_file(path: Path) -> Any:
    try:
        text = path.read_text("utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"configuration file not found: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read configuration file {path}: {exc}") from exc
    return loads(text, source=str(path))


def require_object(value: Any, *, source: str) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{source} must contain a JSON object")
    return value
