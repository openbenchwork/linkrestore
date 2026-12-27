#!/usr/bin/env python3
"""Run the fixture x adapter matrix and write JSON/CSV/Markdown reports.

With no arguments this runs all 100 fixtures against all adapters (restic
0.19.1, restic 0.20.0, rsync, rsync --inplace, tar, tar --overwrite, cp -a)
and writes reports into ``reports/``.  The pinned restic binaries must already
be installed with ``experiments/setup_tools.py``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from linkrestore.cli import main as cli_main  # noqa: E402
from linkrestore.tools import DEFAULT_RESTIC_VERSIONS  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=str(ROOT / "reports"))
    parser.add_argument("--adapters", default="all")
    parser.add_argument("--restic-versions", default=",".join(DEFAULT_RESTIC_VERSIONS))
    parser.add_argument("--fixtures", default="all")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--runtime-dir", default=str(ROOT / ".runtime"))
    parser.add_argument("--scratch-cap-gb", default="10")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--with-findings", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    argv = [
        "run",
        "--corpus",
        str(ROOT / "fixtures" / "corpus.json"),
        "--adapters",
        args.adapters,
        "--restic-versions",
        args.restic_versions,
        "--fixtures",
        args.fixtures,
        "--out-dir",
        args.out_dir,
        "--runtime-dir",
        args.runtime_dir,
        "--scratch-cap-gb",
        args.scratch_cap_gb,
        "--timeout",
        str(args.timeout),
    ]
    if args.limit is not None:
        argv += ["--limit", str(args.limit)]
    if args.with_findings:
        argv.append("--with-findings")
    if args.quiet:
        argv.append("--quiet")
    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
