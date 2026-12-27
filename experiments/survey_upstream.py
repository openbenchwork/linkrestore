#!/usr/bin/env python3
"""Bounded survey of pinned restic v0.20.0 restorer tests (prior-art evidence).

Downloads the three restorer test files from the pinned tag, records their
SHA-256 and test function names, and applies a transparent text heuristic for
an equivalent populated-destination topology test: a test function that creates
an extra hard link in an existing restore target (``os.Link(``) AND defines a
snapshot node map with at least two file entries whose independence would be
tested. The heuristic is intentionally narrow; manual review notes are included.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TAG = "v0.20.0"
FILES = [
    "internal/restorer/restorer_test.go",
    "internal/restorer/restorer_unix_test.go",
    "internal/restorer/fileswriter_test.go",
]
BASE_URL = f"https://raw.githubusercontent.com/restic/restic/{TAG}/"


def _extract_block(text: str, start: int) -> str:
    """Return the brace-delimited block starting at the first '{' at/after start."""
    open_index = text.find("{", start)
    if open_index < 0:
        return ""
    depth = 0
    for index in range(open_index, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[open_index : index + 1]
    return text[open_index:]


def _node_file_counts(body: str) -> list[int]:
    """Count direct 'File{' entries inside each `Nodes: map[string]Node{...}` block."""
    counts: list[int] = []
    for match in re.finditer(r"Nodes:\s*map\[string\]Node", body):
        block = _extract_block(body, match.end())
        if not block:
            continue
        inner = block[1:-1]
        depth = 0
        direct = []
        token = "File{"
        i = 0
        while i < len(inner):
            char = inner[i]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
            elif depth == 0 and inner.startswith(token, i):
                direct.append("File")
                i += len(token) - 1
            i += 1
        counts.append(len(direct))
    return counts


def extract_tests(source: str) -> list[dict[str, Any]]:
    matches = list(re.finditer(r"^func (Test\w+)\(", source, flags=re.MULTILINE))
    tests: list[dict[str, Any]] = []
    for index, match in enumerate(matches):
        name = match.group(1)
        end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
        body = source[match.start() : end]
        has_os_link = "os.Link(" in body
        node_counts = _node_file_counts(body)
        multi_file_snapshot = any(count >= 2 for count in node_counts)
        tests.append(
            {
                "name": name,
                "has_os_link": has_os_link,
                "snapshot_file_node_counts": node_counts,
                "multi_file_snapshot": multi_file_snapshot,
                "equivalent_topology_heuristic_match": bool(has_os_link and multi_file_snapshot),
            }
        )
    return tests


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "reports" / "upstream_survey.json"))
    parser.add_argument("--cache-dir", default=str(ROOT / ".runtime" / "upstream-survey"))
    args = parser.parse_args()
    cache_dir = Path(args.cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    source_records: list[dict[str, Any]] = []
    all_tests: list[dict[str, Any]] = []
    for rel_path in FILES:
        url = BASE_URL + rel_path
        cache_path = cache_dir / rel_path.replace("/", "__")
        if not cache_path.is_file():
            request = urllib.request.Request(url, headers={"User-Agent": "linkrestore/0.1.0"})
            with urllib.request.urlopen(request, timeout=120) as response:
                cache_path.write_bytes(response.read())
        raw = cache_path.read_bytes()
        text = raw.decode("utf-8")
        tests = extract_tests(text)
        for test in tests:
            test["file"] = rel_path
        all_tests.extend(tests)
        source_records.append(
            {
                "path": rel_path,
                "url": url,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
                "test_count": len(tests),
            }
        )
    equivalent = [t["name"] for t in all_tests if t["equivalent_topology_heuristic_match"]]
    os_link_tests = [t["name"] for t in all_tests if t["has_os_link"]]
    known_22085 = [t["name"] for t in all_tests if "OverwriteHardlinkedPartial" in t["name"]]
    document = {
        "schema_version": 1,
        "generated_by": "experiments/survey_upstream.py",
        "upstream_repo": "restic/restic",
        "tag": TAG,
        "source_files": source_records,
        "total_test_functions": len(all_tests),
        "tests_with_os_link": os_link_tests,
        "known_22085_regression_tests": known_22085,
        "equivalent_coverage_heuristic": (
            "test body contains 'os.Link(' AND a snapshot Nodes map with >=2 direct File{ entries"
        ),
        "equivalent_coverage_tests": equivalent,
        "equivalent_coverage_found": bool(equivalent),
        "tests": all_tests,
        "bounded_review_note": (
            "Only the three pinned v0.20.0 restorer test files were surveyed. "
            "TestRestorerOverwriteHardlinkedPartial creates an extra link outside a single-file snapshot to "
            "cover issue #22085; TestRestorerOverwriteBehavior covers overwrite modes without pre-existing "
            "destination hard links. No test in this bounded scan combines multiple independent snapshot files "
            "with pre-existing destination hard links. This is not a claim of exhaustive novelty."
        ),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"wrote {out}: files={len(source_records)} tests={len(all_tests)} "
        f"os_link_tests={os_link_tests} equivalent={equivalent} known_22085={known_22085}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
