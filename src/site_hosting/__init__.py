"""Shared paths and version for the checkout and the installed command."""

import os
import re
import subprocess
from importlib.metadata import version
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
CHECKOUT = PACKAGE.parent.parent
INSTALLED = (PACKAGE / "data").is_dir()


def resource(name: str) -> Path:
    return (PACKAGE / "data" if INSTALLED else CHECKOUT) / name


def config_dir() -> Path:
    if not INSTALLED:
        return resource("edge")
    base = os.getenv("APPDATA") if os.name == "nt" else os.getenv("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "site-hosting"


def package_version() -> str:
    if INSTALLED:
        return version("iva2k-site-hosting")
    text = resource("pyproject.toml").read_text("utf-8")
    return re.findall(r'^version = "([^"]+)"', text, re.M)[0]


def version_label() -> str:
    label = package_version()
    if not INSTALLED and (CHECKOUT / ".git").exists():
        # The server's clone belongs to root, and Git refuses another user's clone without safe.directory.
        git = ["git", "-c", f"safe.directory={CHECKOUT.as_posix()}", "-C", str(CHECKOUT)]
        try:
            result = subprocess.run([*git, "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True)
        except FileNotFoundError:
            return label
        if not result.returncode:
            label += " " + result.stdout.strip()
    return label
