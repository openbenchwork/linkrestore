#!/usr/bin/env python3
"""Download and verify pinned restic binaries into the ignored .runtime directory."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from linkrestore.tools import (  # noqa: E402
    DEFAULT_RESTIC_VERSIONS,
    RESTIC_RELEASES,
    install_restic,
    sha256_file,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--versions",
        default=",".join(DEFAULT_RESTIC_VERSIONS),
        help="comma-separated pinned restic versions",
    )
    parser.add_argument("--runtime-dir", default=str(ROOT / ".runtime"))
    parser.add_argument("--force", action="store_true", help="redownload even if the binary matches the pin")
    args = parser.parse_args()
    runtime_dir = Path(args.runtime_dir)
    versions = [v.strip() for v in args.versions.split(",") if v.strip()]
    for version in versions:
        if version not in RESTIC_RELEASES:
            print(f"unknown pinned restic version {version!r}", file=sys.stderr)
            return 2
        target = install_restic(version, runtime_dir, force=args.force)
        digest = sha256_file(target)
        print(f"restic {version}: {target} sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
