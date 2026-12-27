#!/usr/bin/env python3
"""Generate or check the deterministic 100-fixture corpus."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from linkrestore.corpus import CORPUS_SEED, corpus_document  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "fixtures" / "corpus.json"))
    parser.add_argument("--seed", type=int, default=CORPUS_SEED)
    parser.add_argument("--check", action="store_true", help="fail if the file differs from generated output")
    args = parser.parse_args()
    document = corpus_document(args.seed)
    out_path = Path(args.out)
    if args.check:
        if not out_path.is_file() or out_path.read_text(encoding="utf-8") != document:
            print(f"corpus at {out_path} is out of date; run experiments/generate_corpus.py", file=sys.stderr)
            return 1
        print(f"corpus OK: {out_path}")
        return 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(document, encoding="utf-8")
    print(f"wrote {out_path} ({len(document)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
