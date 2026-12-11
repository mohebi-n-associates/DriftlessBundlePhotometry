"""Small operator preferences kept beside the theme in ``ui_preferences.json``."""

from __future__ import annotations

import json
from typing import Any

from driftless_photometry.settings import settings_root

from .theme import _PREFERENCES_NAME

CHECK_UPDATES_AT_STARTUP = "check_updates_at_startup"


def load_preference(key: str, default: Any) -> Any:
    try:
        saved = json.loads((settings_root() / _PREFERENCES_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return saved.get(key, default) if isinstance(saved, dict) else default


def save_preference(key: str, value: Any) -> None:
    path = settings_root() / _PREFERENCES_NAME
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            saved = {}
    except (OSError, ValueError):
        saved = {}
    saved[key] = value
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass  # a display preference; it still applies for this session
