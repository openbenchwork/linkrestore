from __future__ import annotations

import hashlib
import json

import pytest

from linkrestore import __version__
from linkrestore.cli import main


def test_cli_generate_corpus_check_and_list(project_root, tmp_path, capsys):
    corpus_path = project_root / "fixtures" / "corpus.json"
    assert main(["generate-corpus", "--out", str(corpus_path), "--check"]) == 0
    capsys.readouterr()
    tampered = tmp_path / "corpus.json"
    tampered.write_text(corpus_path.read_text() + " ")
    assert main(["generate-corpus", "--out", str(tampered), "--check"]) == 1
    assert main(["list", "--corpus", str(corpus_path), "--category", "partial_change"]) == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 10
    assert lines[0].startswith("partial_change-01\t")


def test_cli_generate_corpus_writes_valid_file(tmp_path):
    out = tmp_path / "corpus.json"
    assert main(["generate-corpus", "--out", str(out)]) == 0
    assert out.read_text() == generate_corpus_document()


def generate_corpus_document() -> str:
    from linkrestore.corpus import CORPUS_SEED, corpus_document

    return corpus_document(CORPUS_SEED)


def test_cli_tools_rejects_unknown_version_and_run_rejects_bad_selector(capsys):
    assert main(["tools", "install", "--versions", "9.9.9"]) == 2
    assert "unknown pinned restic version" in capsys.readouterr().err
    assert (
        main(
            [
                "run",
                "--fixtures",
                "does-not-exist",
                "--adapters",
                "rsync-hardlinks",
                "--out-dir",
                "/tmp/unused",
            ]
        )
        == 2
    )
    assert "unknown fixture selector" in capsys.readouterr().err
    assert (
        main(["run", "--scratch-cap-gb", "11", "--adapters", "rsync-hardlinks", "--out-dir", "/tmp/unused"])
        == 2
    )


def test_help_and_version(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert __version__ in capsys.readouterr().out
    with pytest.raises(SystemExit) as excinfo:
        main(["run", "--help"])
    assert excinfo.value.code == 0
    assert "--scratch-cap-gb" in capsys.readouterr().out


def test_required_project_files_exist(project_root):
    for rel in [
        "README.md",
        "AGENTS.md",
        "CHANGELOG.md",
        "GATE.md",
        "LICENSE",
        "docs/methodology.md",
        "docs/fixture-language.md",
        "fixtures/corpus.json",
        "fixtures/schema/linkrestore-fixture.schema.json",
        "pyproject.toml",
        "uv.lock",
        ".gitignore",
        ".python-version",
        ".github/workflows/ci.yml",
        "reports/summary.json",
        "reports/results.csv",
        "reports/matrix.md",
        "reports/findings.md",
        "reports/environment.json",
        "reports/repeatability.json",
        "reports/upstream_survey.json",
        "reports/gate.json",
        "experiments/check_gate.py",
        "experiments/check_repeatability.py",
        "experiments/survey_upstream.py",
        "repros/README.md",
    ]:
        assert (project_root / rel).is_file(), f"missing required file {rel}"
    license_text = (project_root / "LICENSE").read_text()
    assert "Apache License" in license_text and "Version 2.0" in license_text


def test_checked_in_reports_are_consistent_with_corpus(project_root):
    summary = json.loads((project_root / "reports" / "summary.json").read_text())
    assert summary["tool"]["name"] == "linkrestore"
    assert summary["corpus"]["fixtures"] == 100
    assert len(summary["adapters"]) == 9
    assert summary["totals"]["cases"] == 900
    assert summary["totals"]["command_failures"] == 0
    assert summary["totals"]["classifications"] == {
        "pass": 705,
        "documented_limitation": 133,
        "unsupported_semantics": 16,
        "known_issue_22085": 10,
        "unexpected_divergence": 36,
        "tool_error": 0,
    }
    assert summary["second_restore"]["state_changed_cases"] == 39
    assert summary["scratch"]["cap_bytes"] == 10 * 1024**3
    assert summary["scratch"]["peak_reserved_bytes"] <= summary["scratch"]["cap_bytes"]
    assert (
        summary["corpus"]["sha256"]
        == hashlib.sha256((project_root / "fixtures" / "corpus.json").read_bytes()).hexdigest()
    )
    # Every partial-change case on the pinned fixed release passes.
    for adapter in ("restic-0.20.0-if-changed", "restic-0.20.0-always"):
        entry = summary["restic_22085"]["by_adapter"][adapter]
        assert entry["known_issue_cases"] == 0
        assert entry["zero_fill_first_cases"] == 0
        assert entry["first_pass"] == entry["partial_change_cases"] == 10
    # Affected release reproduces the known bug on linked multi-blob fixtures.
    for adapter in ("restic-0.19.1-if-changed", "restic-0.19.1-always"):
        entry = summary["restic_22085"]["by_adapter"][adapter]
        assert entry["known_issue_cases"] > 0
        assert adapter in summary["restic_22085"]["reproduced_on"]
    assert set(summary["restic_22085"]["fixed_clean_on"]) == {
        "restic-0.20.0-if-changed",
        "restic-0.20.0-always",
    }
    # No unexpected divergence in default tar/cp or documented-only rsync modes.
    for adapter in ("tar-default", "cp-archive"):
        counts = summary["by_adapter"][adapter]["classifications"]
        assert counts["pass"] == 100
    # Checked-in CSV has one row per case.
    csv_lines = (project_root / "reports" / "results.csv").read_text().splitlines()
    assert len(csv_lines) == 901
    findings_md = (project_root / "reports" / "findings.md").read_text()
    assert "reproduced" in findings_md.lower()
    assert "not maintainer-confirmed" in findings_md.lower()
    for finding in (
        "restic-issue-22085-zero-fill",
        "restic-unchanged-hardlink-topology",
        "restic-extra-link-metadata-propagation",
        "rsync-documented-extraneous-hardlinks",
        "rsync-inplace-hardlink-caveat",
        "tar-overwrite-inplace",
    ):
        assert finding in summary["findings"]
    gate = json.loads((project_root / "reports" / "gate.json").read_text())
    assert gate["gate_passed"] is True
