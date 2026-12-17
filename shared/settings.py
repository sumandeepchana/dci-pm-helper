"""
Shared settings: finds the project folder and reads config.json.

Every helper imports from here, so there's only ONE place that knows where
config.json lives. (Settings themselves stay in config.json, never in code.)
"""

import json
from pathlib import Path

# This file is   <project>/shared/settings.py
# so the project folder is two levels up.
PROJECT_FOLDER = Path(__file__).resolve().parent.parent


def load_config():
    """Read config.json from the project folder and return it as a dictionary.

    Keys that start with "_" are just notes for humans, so we skip them.
    """
    config_path = PROJECT_FOLDER / "config.json"
    # "utf-8-sig" also accepts files saved by Notepad (it adds a hidden marker at the start)
    with open(config_path, encoding="utf-8-sig") as f:
        config = json.load(f)
    return _drop_notes(config)


def _drop_notes(value):
    """Remove the "_note" keys at every level, leaving only real settings."""
    if isinstance(value, dict):
        return {k: _drop_notes(v) for k, v in value.items() if not k.startswith("_")}
    return value
