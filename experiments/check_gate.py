#!/usr/bin/env python3
"""Evaluate the pre-registered LinkRestore gate from checked-in evidence.

Writes reports/gate.json (deterministic JSON, no timestamps) with per-criterion
observed values computed from the matrix summary/results, the deterministic
fixture corpus, repeatability evidence, upstream survey and findings narrative.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from linkrestore.corpus import CORPUS_SEED, corpus_document, generate_corpus  # noqa: E402
from linkrestore.model import Fixture  # noqa: E402
from linkrestore.tools import RESTIC_RELEASES  # noqa: E402

NON_HISTORICAL_CLASSES = {"unexpected_divergence", "unsupported_semantics"}
HISTORICAL_FINDING = "restic-issue-22085-zero-fill"
AFFECTED_ADAPTERS = ["restic-0.19.1-if-changed", "restic-0.19.1-always"]
FIXED_ADAPTERS = ["restic-0.20.0-if-changed", "restic-0.20.0-always"]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_csv(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def check_s1(summary: dict[str, Any], rows: list[dict[str, str]]) -> dict[str, Any]:
    partial_ids = sorted({row["fixture_id"] for row in rows if row["category"] == "partial_change"})
    restic_22085 = summary.get("restic_22085", {}).get("by_adapter", {})
    affected: dict[str, Any] = {}
    fixed: dict[str, Any] = {}
    for name in AFFECTED_ADAPTERS:
        entry = restic_22085.get(name, {})
        csv_known = sum(
            1
            for row in rows
            if row["adapter"] == name
            and row["category"] == "partial_change"
            and row["first_zero_fill_signature"] == "true"
        )
        affected[name] = {
            "known_issue_cases": entry.get("known_issue_cases", 0),
            "zero_fill_first_cases": entry.get("zero_fill_first_cases", 0),
            "csv_zero_fill_first_cases": csv_known,
            "partial_change_cases": entry.get("partial_change_cases", 0),
            "second_pass": entry.get("second_pass", 0),
        }
    for name in FIXED_ADAPTERS:
        entry = restic_22085.get(name, {})
        csv_known = sum(
            1
            for row in rows
            if row["adapter"] == name
            and row["category"] == "partial_change"
            and (row["classification"] == "known_issue_22085" or row["first_zero_fill_signature"] == "true")
        )
        fixed[name] = {
            "known_issue_cases": entry.get("known_issue_cases", 0),
            "zero_fill_first_cases": entry.get("zero_fill_first_cases", 0),
            "zero_fill_second_cases": entry.get("zero_fill_second_cases", 0),
            "csv_known_or_zero_fill_cases": csv_known,
            "partial_change_cases": entry.get("partial_change_cases", 0),
            "first_pass": entry.get("first_pass", 0),
            "second_pass": entry.get("second_pass", 0),
        }
    pin_checks: dict[str, Any] = {}
    tools_restic = summary.get("tools", {}).get("restic", {})
    for version, release in RESTIC_RELEASES.items():
        entry = tools_restic.get(version, {})
        pin_checks[version] = {
            "installed": bool(entry.get("installed")),
            "actual_sha256": entry.get("actual_sha256"),
            "pinned_binary_sha256": entry.get("pinned_binary_sha256"),
            "pinned_compressed_sha256": entry.get("pinned_compressed_sha256"),
            "binary_matches_pin": entry.get("actual_sha256") == release.binary_sha256,
            "compressed_matches_pin": entry.get("pinned_compressed_sha256") == release.compressed_sha256,
            "version_output": entry.get("version_output", ""),
            "version_output_matches": f"restic {version}" in str(entry.get("version_output", "")),
        }
    expected_partial = 10
    passed = (
        len(partial_ids) == expected_partial
        and all(
            entry["known_issue_cases"] >= 1
            and entry["zero_fill_first_cases"] >= 1
            and entry["csv_zero_fill_first_cases"] >= 1
            and entry["partial_change_cases"] == expected_partial
            for entry in affected.values()
        )
        and all(
            entry["known_issue_cases"] == 0
            and entry["zero_fill_first_cases"] == 0
            and entry["zero_fill_second_cases"] == 0
            and entry["csv_known_or_zero_fill_cases"] == 0
            and entry["partial_change_cases"] == expected_partial
            and entry["first_pass"] == expected_partial
            and entry["second_pass"] == expected_partial
            for entry in fixed.values()
        )
        and all(
            check["installed"]
            and check["binary_matches_pin"]
            and check["compressed_matches_pin"]
            and check["version_output_matches"]
            for check in pin_checks.values()
        )
    )
    return {
        "threshold": (
            "Both restic 0.19.1 adapters have >=1 known_issue_22085/zero-fill partial_change case; both "
            "restic 0.20.0 adapters have 0 known/zero-fill cases and pass 10/10 partial_change fixtures on "
            "first and second restore; pinned binary/compressed SHA-256 hashes verified for both versions. "
            "Matrix uses one fresh repository template per pinned version; restic's random per-init chunker "
            "polynomial makes the exact affected subset vary between fresh repositories."
        ),
        "observed": {
            "partial_change_fixtures": len(partial_ids),
            "affected_adapters": affected,
            "fixed_adapters": fixed,
            "pins": pin_checks,
        },
        "passed": bool(passed),
    }


def check_s2(corpus_path: Path) -> dict[str, Any]:
    checked_in = corpus_path.read_text(encoding="utf-8")
    generated = corpus_document(CORPUS_SEED)
    parsed_fixtures = [Fixture.from_dict(item) for item in json.loads(checked_in)["fixtures"]]
    ids = [f.id for f in parsed_fixtures]
    canonical = [f.to_json() for f in parsed_fixtures]
    categories = Counter(f.category for f in parsed_fixtures)
    passed = (
        len(parsed_fixtures) == 100
        and len(set(ids)) == 100
        and len(set(canonical)) == 100
        and len(categories) == 10
        and set(categories.values()) == {10}
        and checked_in == generated
        and ids == [f.id for f in generate_corpus()]
    )
    return {
        "threshold": (
            "fixtures/corpus.json has exactly 100 valid fixtures, 100 unique ids and canonical documents, "
            "10 categories x 10, and equals deterministic regeneration byte-for-byte."
        ),
        "observed": {
            "fixtures": len(parsed_fixtures),
            "unique_ids": len(set(ids)),
            "unique_canonical_documents": len(set(canonical)),
            "categories": dict(sorted(categories.items())),
            "regeneration_byte_identical": checked_in == generated,
            "corpus_sha256": hashlib.sha256(checked_in.encode()).hexdigest(),
        },
        "passed": bool(passed),
    }


def check_s3(summary: dict[str, Any], repeatability: dict[str, Any]) -> dict[str, Any]:
    family_cases: Counter[str] = Counter()
    for entry in summary.get("by_adapter", {}).values():
        family_cases[entry.get("family", "unknown")] += int(entry.get("cases", 0))
    families_100 = sorted(family for family, count in family_cases.items() if count >= 100)
    by_family = repeatability.get("by_family", {})
    repeatable_families = sorted(
        family
        for family, entry in by_family.items()
        if entry.get("cases_compared", 0) >= 1 and entry.get("identical") == entry.get("cases_compared")
    )
    passed = (
        repeatability.get("rounds") == 2
        and repeatability.get("cases_per_round", 0) >= 20
        and len(repeatable_families) >= 2
        and not repeatability.get("differences")
        and len(families_100) >= 2
    )
    return {
        "threshold": (
            "Two independent real-tool runs over >=20 representative cases with identical outcome signatures "
            "for >=2 tool families; full matrix has >=2 real tool families with >=100 cases each."
        ),
        "observed": {
            "repeatability_rounds": repeatability.get("rounds"),
            "repeatability_cases_per_round": repeatability.get("cases_per_round"),
            "repeatability_cases_compared": repeatability.get("cases_compared"),
            "repeatability_identical_cases": repeatability.get("identical_cases"),
            "repeatability_differences": len(repeatability.get("differences", [])),
            "families_with_all_cases_identical": repeatable_families,
            "repeatability_by_family": by_family,
            "full_matrix_cases_by_family": dict(sorted(family_cases.items())),
            "full_matrix_families_with_100_plus_cases": families_100,
        },
        "passed": bool(passed),
    }


def check_s4(summary: dict[str, Any], rows: list[dict[str, str]], findings_text: str) -> dict[str, Any]:
    fixed_adapter_set = set(FIXED_ADAPTERS)
    csv_cases = [
        row
        for row in rows
        if row["adapter"] in fixed_adapter_set
        and row["classification"] in NON_HISTORICAL_CLASSES
        and row["finding"] != HISTORICAL_FINDING
    ]
    csv_by_finding = Counter(row["finding"] for row in csv_cases)
    summary_cases = 0
    summary_by_adapter: dict[str, Any] = {}
    for adapter in FIXED_ADAPTERS:
        entry = summary.get("by_adapter", {}).get(adapter, {})
        classifications = entry.get("classifications", {})
        count = sum(classifications.get(status, 0) for status in NON_HISTORICAL_CLASSES)
        summary_cases += count
        summary_by_adapter[adapter] = {
            "non_historical_unexplained_or_unsupported_cases": count,
            "findings": entry.get("findings", {}),
        }
    findings_lower = findings_text.lower()
    caveat_present = "not maintainer-confirmed" in findings_lower and "no upstream issue" in findings_lower
    passed = summary_cases >= 1 and len(csv_cases) == summary_cases and caveat_present
    return {
        "threshold": (
            "On the fixed maintained restic 0.20.0 adapters: >=1 case classified unexpected_divergence or "
            "unsupported_semantics with finding != restic-issue-22085-zero-fill, consistent between summary "
            "and CSV; findings.md labels candidates not maintainer-confirmed and says no upstream issue was filed."
        ),
        "observed": {
            "fixed_adapters": FIXED_ADAPTERS,
            "summary_non_historical_cases": summary_cases,
            "csv_non_historical_cases": len(csv_cases),
            "csv_by_finding": dict(sorted(csv_by_finding.items())),
            "by_adapter": summary_by_adapter,
            "candidate_caveat_present_in_findings": caveat_present,
        },
        "passed": bool(passed),
    }


def evaluate(root: Path) -> dict[str, Any]:
    reports = root / "reports"
    summary_path = reports / "summary.json"
    rows_path = reports / "results.csv"
    repeatability_path = reports / "repeatability.json"
    survey_path = reports / "upstream_survey.json"
    findings_path = reports / "findings.md"
    corpus_path = root / "fixtures" / "corpus.json"
    summary = load_json(summary_path)
    rows = load_csv(rows_path)
    repeatability = load_json(repeatability_path)
    survey = load_json(survey_path)
    findings_text = findings_path.read_text(encoding="utf-8")

    s1 = check_s1(summary, rows)
    s2 = check_s2(corpus_path)
    s3 = check_s3(summary, repeatability)
    s4 = check_s4(summary, rows, findings_text)
    criteria = [
        {
            "id": "S1",
            "description": "Reproduce restic #22085 on affected release and show absence on fixed release",
            **s1,
        },
        {"id": "S2", "description": "Publish 100 distinct source/destination configurations", **s2},
        {
            "id": "S3",
            "description": "Obtain repeatable results on at least two backup/synchronization tools",
            **s3,
        },
        {
            "id": "S4",
            "description": "Identify at least one non-historical undocumented/unsupported behavior on fixed release",
            **s4,
        },
    ]

    totals = summary.get("totals", {})
    total_cases = int(totals.get("cases", 0))
    total_non_pass = sum(
        int(count) for status, count in totals.get("classifications", {}).items() if status != "pass"
    )
    non_hist_rows = [
        row
        for row in rows
        if row["classification"] in NON_HISTORICAL_CLASSES and row["finding"] != HISTORICAL_FINDING
    ]
    k1_triggered = total_cases >= 500 and len(non_hist_rows) == 0
    k1 = {
        "id": "K1",
        "description": "Historical restic bug is the only meaningful result after testing at least 500 cases",
        "observed": {
            "cases_tested": total_cases,
            "precondition_at_least_500_cases": total_cases >= 500,
            "non_historical_unexplained_or_unsupported_cases": len(non_hist_rows),
        },
        "triggered": bool(k1_triggered),
    }
    k2_triggered = total_non_pass > 0 and len(non_hist_rows) == 0
    k2 = {
        "id": "K2",
        "description": "All remaining discrepancies are straightforward documented limitations",
        "observed": {
            "non_pass_cases": total_non_pass,
            "non_historical_unexplained_or_unsupported_cases": len(non_hist_rows),
            "classification_counts": totals.get("classifications", {}),
        },
        "triggered": bool(k2_triggered),
    }
    source_files = survey.get("source_files", [])
    survey_pinned = (
        survey.get("tag") == "v0.20.0"
        and len(source_files) >= 1
        and all(len(str(item.get("sha256", ""))) == 64 for item in source_files)
    )
    equivalent_found = bool(survey.get("equivalent_coverage_found", False))
    k3 = {
        "id": "K3",
        "description": "Existing upstream suites already provide equivalent systematic coverage",
        "observed": {
            "survey_tag": survey.get("tag"),
            "surveyed_files": [item.get("path") for item in source_files],
            "survey_hashes_recorded": survey_pinned,
            "total_test_functions": survey.get("total_test_functions"),
            "known_22085_regression_tests": survey.get("known_22085_regression_tests", []),
            "equivalent_coverage_tests": survey.get("equivalent_coverage_tests", []),
            "equivalent_coverage_found": equivalent_found,
            "heuristic": survey.get("equivalent_coverage_heuristic"),
        },
        "triggered": bool(equivalent_found),
    }
    kill_criteria = [k1, k2, k3]
    all_success_passed = all(item["passed"] for item in criteria)
    kill_triggered = any(item["triggered"] for item in kill_criteria)
    evidence = {
        "summary.json": sha256_file(summary_path),
        "results.csv": sha256_file(rows_path),
        "fixtures/corpus.json": sha256_file(corpus_path),
        "repeatability.json": sha256_file(repeatability_path),
        "upstream_survey.json": sha256_file(survey_path),
        "findings.md": sha256_file(findings_path),
    }
    return {
        "schema_version": 1,
        "gate_protocol": "GATE_PROTOCOL.md",
        "project": "linkrestore",
        "check_command": "uv run python experiments/check_gate.py",
        "criteria": criteria,
        "kill_criteria": kill_criteria,
        "all_success_passed": bool(all_success_passed),
        "kill_triggered": bool(kill_triggered),
        "gate_passed": bool(all_success_passed and not kill_triggered),
        "evidence_sha256": dict(sorted(evidence.items())),
    }


def render(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--out", default=None)
    parser.add_argument("--check", action="store_true", help="verify reports/gate.json is fresh and passing")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    out = Path(args.out) if args.out else root / "reports" / "gate.json"
    document = evaluate(root)
    rendered = render(document)
    if args.check:
        if not out.is_file():
            print(f"gate: {out} is missing", file=sys.stderr)
            return 1
        if out.read_text(encoding="utf-8") != rendered:
            print(f"gate: {out} is stale; rerun experiments/check_gate.py", file=sys.stderr)
            return 1
        status = "PASSED" if document["gate_passed"] else "FAILED"
        print(
            f"gate {status}: all_success_passed={document['all_success_passed']} kill_triggered={document['kill_triggered']}"
        )
        return 0 if document["gate_passed"] else 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(rendered, encoding="utf-8")
    for item in document["criteria"]:
        print(f"{item['id']}: {'PASS' if item['passed'] else 'FAIL'} — {item['description']}")
    for item in document["kill_criteria"]:
        print(
            f"{item['id']}: {'TRIGGERED' if item['triggered'] else 'not triggered'} — {item['description']}"
        )
    print(
        f"wrote {out}: all_success_passed={document['all_success_passed']} "
        f"kill_triggered={document['kill_triggered']} gate_passed={document['gate_passed']}"
    )
    return 0 if document["gate_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
