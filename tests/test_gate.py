from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path


def _run_gate(project_root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    script = project_root / "experiments" / "check_gate.py"
    return subprocess.run(
        [sys.executable, str(script), *extra],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _copy_evidence(project_root: Path, dest: Path) -> None:
    (dest / "fixtures").mkdir(parents=True)
    (dest / "reports").mkdir(parents=True)
    shutil.copy2(project_root / "fixtures" / "corpus.json", dest / "fixtures" / "corpus.json")
    for name in (
        "summary.json",
        "results.csv",
        "repeatability.json",
        "upstream_survey.json",
        "findings.md",
    ):
        shutil.copy2(project_root / "reports" / name, dest / "reports" / name)


def test_gate_passes_and_checked_in_gate_json_is_fresh(project_root):
    completed = _run_gate(project_root, "--check")
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "gate PASSED" in completed.stdout
    gate = json.loads((project_root / "reports" / "gate.json").read_text())
    assert gate["gate_passed"] is True
    assert gate["all_success_passed"] is True
    assert gate["kill_triggered"] is False
    assert [c["id"] for c in gate["criteria"]] == ["S1", "S2", "S3", "S4"]
    assert [k["id"] for k in gate["kill_criteria"]] == ["K1", "K2", "K3"]
    for criterion in gate["criteria"]:
        assert criterion["passed"] is True
        assert criterion["threshold"]
        assert criterion["observed"]
    for kill in gate["kill_criteria"]:
        assert kill["triggered"] is False
        assert kill["description"]
        assert kill["observed"]


def test_gate_observed_values_come_from_checked_in_evidence(project_root):
    reports = project_root / "reports"
    summary = json.loads((reports / "summary.json").read_text())
    gate = json.loads((reports / "gate.json").read_text())
    criteria = {c["id"]: c for c in gate["criteria"]}
    kills = {k["id"]: k for k in gate["kill_criteria"]}

    s1 = criteria["S1"]["observed"]
    assert s1["affected_adapters"]["restic-0.19.1-if-changed"]["known_issue_cases"] == 5
    assert s1["affected_adapters"]["restic-0.19.1-always"]["known_issue_cases"] == 5
    assert s1["fixed_adapters"]["restic-0.20.0-if-changed"]["known_issue_cases"] == 0
    assert s1["fixed_adapters"]["restic-0.20.0-always"]["zero_fill_first_cases"] == 0
    assert all(pin["binary_matches_pin"] for pin in s1["pins"].values())

    s2 = criteria["S2"]["observed"]
    assert s2["fixtures"] == 100
    assert s2["unique_ids"] == 100
    assert s2["regeneration_byte_identical"] is True
    assert set(s2["categories"].values()) == {10}

    s3 = criteria["S3"]["observed"]
    assert s3["repeatability_rounds"] == 2
    assert s3["repeatability_cases_per_round"] == 42
    assert s3["repeatability_differences"] == 0
    assert s3["families_with_all_cases_identical"] == ["cp", "restic", "rsync", "tar"]
    assert set(s3["full_matrix_families_with_100_plus_cases"]) == {"cp", "restic", "rsync", "tar"}

    s4 = criteria["S4"]["observed"]
    assert s4["summary_non_historical_cases"] == 26
    assert s4["csv_non_historical_cases"] == 26
    assert s4["csv_by_finding"] == {
        "restic-extra-link-metadata-propagation": 8,
        "restic-unchanged-hardlink-topology": 18,
    }
    assert s4["candidate_caveat_present_in_findings"] is True

    assert kills["K1"]["observed"]["cases_tested"] == summary["totals"]["cases"] == 900
    assert kills["K1"]["observed"]["non_historical_unexplained_or_unsupported_cases"] == 52
    assert kills["K2"]["observed"]["non_pass_cases"] == 195
    assert kills["K3"]["observed"]["equivalent_coverage_found"] is False
    assert kills["K3"]["observed"]["known_22085_regression_tests"] == [
        "TestRestorerOverwriteHardlinkedPartial"
    ]

    survey = json.loads((reports / "upstream_survey.json").read_text())
    assert survey["tag"] == "v0.20.0"
    assert survey["total_test_functions"] == 30
    assert survey["equivalent_coverage_found"] is False
    assert len(survey["source_files"]) == 3
    assert all(len(item["sha256"]) == 64 for item in survey["source_files"])

    repeatability = json.loads((reports / "repeatability.json").read_text())
    assert repeatability["rounds"] == 2
    assert repeatability["cases_compared"] == 42
    assert repeatability["identical_cases"] == 42
    assert repeatability["differences"] == []

    for name, digest in gate["evidence_sha256"].items():
        path = project_root / name if "/" in name else reports / name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


def test_gate_detects_stale_gate_json_and_missing_evidence(project_root, tmp_path):
    root = tmp_path / "copy"
    _copy_evidence(project_root, root)
    first = _run_gate(project_root, "--root", str(root))
    assert first.returncode == 0, first.stdout + first.stderr
    gate_path = root / "reports" / "gate.json"
    assert gate_path.is_file()
    fresh = _run_gate(project_root, "--root", str(root), "--check")
    assert fresh.returncode == 0, fresh.stdout + fresh.stderr
    gate_path.write_text(gate_path.read_text() + " ")
    stale = _run_gate(project_root, "--root", str(root), "--check")
    assert stale.returncode == 1
    assert "stale" in stale.stderr.lower()
    gate_path.unlink()
    missing = _run_gate(project_root, "--root", str(root), "--check")
    assert missing.returncode == 1
    assert "missing" in missing.stderr.lower()


def test_gate_fails_honestly_when_evidence_is_tampered(project_root, tmp_path):
    root = tmp_path / "tampered"
    _copy_evidence(project_root, root)
    summary_path = root / "reports" / "summary.json"
    summary = json.loads(summary_path.read_text())
    summary["totals"]["cases"] = 1
    summary["by_adapter"] = {}
    summary["restic_22085"] = {"by_adapter": {}, "partial_change_sweep": []}
    summary["tools"] = {}
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    completed = _run_gate(project_root, "--root", str(root))
    assert completed.returncode == 1
    gate = json.loads((root / "reports" / "gate.json").read_text())
    assert gate["gate_passed"] is False
    criteria = {c["id"]: c for c in gate["criteria"]}
    assert criteria["S1"]["passed"] is False
    assert criteria["S2"]["passed"] is True  # corpus is copied unchanged
    assert criteria["S3"]["passed"] is False
    assert criteria["S4"]["passed"] is False
    kills = {k["id"]: k for k in gate["kill_criteria"]}
    assert kills["K1"]["triggered"] is False  # precondition (>=500 cases) unmet
    assert kills["K2"]["triggered"] is False  # CSV still shows unexplained cases
    assert kills["K3"]["triggered"] is False
    assert gate["all_success_passed"] is False
    assert gate["kill_triggered"] is False
