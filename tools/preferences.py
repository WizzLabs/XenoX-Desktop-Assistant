"""Portable, non-sensitive presentation settings for source installs."""
import argparse
import json
from pathlib import Path

from memory import config_manager
from memory.settings_repository import Settings

FIELDS = ("voice_name", "media_resolution", "thinking_enabled", "proactive_audio")


def export_file(repository, path):
    settings = repository.load()
    values = {key: getattr(settings, key) for key in FIELDS}
    with path.open("x", encoding="utf-8") as target:
        json.dump({"version": 1, "preferences": values}, target, indent=2)


def import_file(repository, path):
    if path.stat().st_size > 4096:
        raise ValueError("Unexpected preferences size")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or set(raw) != {"version", "preferences"} or raw["version"] != 1:
        raise ValueError("Unsupported preferences file")
    values = raw["preferences"]
    if not isinstance(values, dict) or set(values) != set(FIELDS):
        raise ValueError("Unsupported preference fields")
    parsed = Settings.from_mapping(values)
    for key, value in values.items():
        expected = getattr(parsed, key)
        if type(value) is not type(expected) or value != expected:
            raise ValueError("Invalid preference value")
    repository.update(values)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["export", "import"])
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    operation = export_file if args.action == "export" else import_file
    operation(config_manager._repository(), args.file)

