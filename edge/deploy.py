#!/usr/bin/env python3
"""Compatibility entry point for the checkout and packaged edge command."""

import subprocess
import sys
from pathlib import Path

if (Path(__file__).resolve().parents[1] / "src/site_hosting").is_dir():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from site_hosting.edge_deploy import main  # noqa: E402

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(130)
    except subprocess.CalledProcessError as e:
        print(f"\nCommand failed (exit {e.returncode}): {' '.join(e.cmd)}", file=sys.stderr)
        sys.exit(e.returncode)
