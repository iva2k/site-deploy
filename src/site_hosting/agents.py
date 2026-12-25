"""Refresh the shared site instructions while keeping operator notes separate."""

import re
from pathlib import Path

from . import resource

MARKER = "<!-- ===== This server:"


def update(root: Path, notes: Path, settings=(), check=False):
    target = root / "AGENTS.md"
    previous = target.read_bytes() if target.exists() else None
    if previous is not None and MARKER.encode() not in previous:
        raise ValueError(f"{target} has no This server marker")
    template = resource("examples/AGENTS.md").read_text("utf-8")
    end = template.index("\n", template.index(MARKER))
    values = {}
    for setting in settings:
        key, sep, value = setting.partition("=")
        if not sep or not key:
            raise ValueError("expected NAME=VALUE")
        values[key] = value

    def replace(match):
        if match[1] not in values:
            raise ValueError(f"missing --set {match[1]}=VALUE")
        return values[match[1]]

    body = re.sub(r"\{\{(\w+)\}\}", replace, notes.read_text("utf-8"))
    new = (template[:end] + "\n\n" + body.strip() + "\n").encode()
    if new == previous:
        print(f"{target} unchanged")
        return 0
    if check:
        print(f"{target} out of date")
        return 1
    target.write_bytes(new)
    print(f"{target} updated")
    return 0
