from __future__ import annotations

import csv
import io
import json
import os
import stat
import subprocess
import sys

from support import ln, make_fixture, reg, synthetic_result

from linkrestore.adapters import AdapterSpec, AdapterTools, build_adapters
from linkrestore.minimize import (
    candidates,
    emit_repro_script,
    fixture_metric,
    minimize_fixture,
)
from linkrestore.report import (
    build_summary,
    render_findings_md,
    render_matrix_md,
    results_csv,
    write_reports,
)
from linkrestore.runner import ScratchManager


def test_summary_csv_markdown_from_synthetic_results(tmp_path, fixtures_by_id):
    fixture = fixtures_by_id["split_links-01"]
    adapters = [a for a in build_adapters() if a.name in ("restic-0.20.0-if-changed", "rsync-hardlinks")]
    results = [
        synthetic_result(
            fixture_id=fixture.id,
            category=fixture.category,
            adapter="restic-0.20.0-if-changed",
            classification="unexpected_divergence",
            finding="restic-unchanged-hardlink-topology",
            first_violations=[{"type": "source_link_merged"}],
            second_restore_state_changed=True,
            changed_paths_second=["a.bin"],
        ),
        synthetic_result(
            fixture_id=fixture.id,
            category=fixture.category,
            adapter="rsync-hardlinks",
            family="rsync",
            variant="default",
            pinned_version=None,
            tool_version="rsync  version 3.2.7  protocol version 31",
            classification="documented_limitation",
            finding="rsync-documented-extraneous-hardlinks",
            first_violations=[{"type": "source_link_merged"}],
        ),
    ]
    summary = build_summary(
        results,
        adapters,
        [fixture],
        tools_info={"restic": {}, "system": {}},
        scratch_stats={"cap_bytes": 10, "peak_reserved_bytes": 5},
        run_info={"duration_s": 1.5},
        corpus_sha256="abc123",
    )
    assert summary["totals"]["cases"] == 2
    assert summary["totals"]["classifications"]["unexpected_divergence"] == 1
    assert summary["totals"]["classifications"]["documented_limitation"] == 1
    assert summary["by_adapter"]["restic-0.20.0-if-changed"]["cases"] == 1
    assert summary["findings"]["restic-unchanged-hardlink-topology"]["count"] == 1
    assert summary["anomalies"][0]["fixture_id"] == "split_links-01"
    assert summary["second_restore"]["state_changed_cases"] == 1
    assert summary["restic_22085"]["reproduced"] is False
    parsed = json.loads(json.dumps(summary))
    assert parsed["corpus"]["fixtures"] == 1

    csv_text = results_csv(results)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(rows) == 2
    assert {row["adapter"] for row in rows} == {"restic-0.20.0-if-changed", "rsync-hardlinks"}
    restic_row = next(row for row in rows if row["adapter"] == "restic-0.20.0-if-changed")
    assert restic_row["classification"] == "unexpected_divergence"
    assert restic_row["second_restore_state_changed"] == "true"
    assert restic_row["changed_paths_second"] == "a.bin"

    matrix = render_matrix_md(summary)
    assert "Classification counts by adapter" in matrix
    assert "restic-0.20.0-if-changed" in matrix
    assert "restic-unchanged-hardlink-topology" in matrix
    findings = render_findings_md(summary)
    assert "Restic issue #22085" in findings
    assert "candidate" in findings.lower()
    assert "Classification rubric" in findings
    assert "restic-0.20.0-if-changed" in findings

    written = write_reports(tmp_path / "reports", results, summary=summary, write_findings=True)
    assert written["summary"].is_file()
    assert written["csv"].is_file()
    assert written["matrix"].is_file()
    assert written["findings"].is_file()
    assert written["environment"].is_file()
    assert json.loads(written["summary"].read_text())["totals"]["cases"] == 2


def test_minimizer_removes_paths_and_shrinks_with_fake_adapter(tmp_path):
    # A cp adapter script that does nothing still lets the predicate (always
    # true) drive deterministic structural minimization.
    fake_cp = tmp_path / "noop-cp"
    fake_cp.write_text("#!/bin/sh\nexit 0\n")
    fake_cp.chmod(fake_cp.stat().st_mode | stat.S_IXUSR)
    fixture = make_fixture(
        fixture_id="merge_links-93",
        source={"a.bin": reg(5, 8192, 1_700_000_000), "b.bin": ln("a.bin")},
        destination={"a.bin": reg(5, 8192, 1_700_000_000), "b.bin": ln("a.bin")},
    )
    initial = fixture_metric(fixture)
    candidate_labels = [label for label, _ in candidates(fixture)]
    assert any("remove source path b.bin" in label for label in candidate_labels)
    assert any("shrink a.bin" in label for label in candidate_labels)
    spec = AdapterSpec(name="noop-cp", family="cp", variant="default")
    tools = AdapterTools(system_binaries={"cp": fake_cp})
    with ScratchManager(tmp_path / "runtime") as scratch:
        result = minimize_fixture(fixture, spec, tools, scratch, lambda r: True, max_evals=8)
    assert result.initial_metric == initial
    assert result.final_metric < initial
    assert result.evaluations <= 8
    assert result.accepted
    final = result.fixture
    assert set(final.source.files) == {"a.bin"}
    assert set(final.destination.files) == {"a.bin"}
    assert final.source.files["a.bin"].content.size == 4096
    assert final.destination.files["a.bin"].content.size == 4096
    assert final.validate() is None
    assert result.to_dict()["fixture"]["id"] == fixture.id


def test_emit_repro_script_materializes_and_verifies_with_fake_tool(tmp_path):
    fixture = make_fixture(
        fixture_id="unchanged_topology-93",
        source={"a": reg(5, 256, 1_700_000_000), "b": reg(5, 256, 1_700_000_000)},
        destination={"a": reg(5, 256, 1_700_000_000), "b": ln("a")},
    )
    spec = AdapterSpec(name="rsync-hardlinks", family="rsync", variant="default")
    script = emit_repro_script(
        fixture,
        spec,
        "source_link_merged",
        finding="rsync-documented-extraneous-hardlinks",
        classification="documented_limitation",
        origin_fixture_id="unchanged_topology-10",
        minimization={"evaluations": 2, "initial_metric": 100, "final_metric": 50},
    )
    script_path = tmp_path / "repro.sh"
    script_path.write_text(script)
    assert script.startswith("#!/bin/sh\n")
    assert "set -eu" in script
    assert "RSYNC_BIN" in script
    assert "REPRODUCED" in script
    # Fake rsync that does nothing: destination keeps its pre-existing hard link.
    fake_rsync = tmp_path / "fake-rsync"
    fake_rsync.write_text("#!/bin/sh\nexit 0\n")
    fake_rsync.chmod(fake_rsync.stat().st_mode | stat.S_IXUSR)
    env = dict(os.environ, RSYNC_BIN=str(fake_rsync), TMPDIR=str(tmp_path))
    completed = subprocess.run(
        ["sh", str(script_path)], capture_output=True, text=True, env=env, timeout=60, check=False
    )
    assert completed.returncode == 0, completed.stderr + completed.stdout
    assert "REPRODUCED: condition source_link_merged observed" in completed.stdout
    assert "source_link_merged a,b" in completed.stdout
    # With a fake rsync that replaces each file with an independent copy, the
    # destination topology becomes correct and the condition is absent.
    copy_script = tmp_path / "copy_independent.py"
    copy_script.write_text(
        "import os, shutil, sys\n"
        "src, dst = sys.argv[1], sys.argv[2]\n"
        "os.makedirs(dst, exist_ok=True)\n"
        "for name in ('a', 'b'):\n"
        "    target = os.path.join(dst, name)\n"
        "    if os.path.lexists(target):\n"
        "        os.unlink(target)\n"
        "    shutil.copy2(os.path.join(src, name), target)\n",
        encoding="utf-8",
    )
    good_rsync = tmp_path / "good-rsync"
    good_rsync.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{copy_script}" "$3" "$4"\n')
    good_rsync.chmod(good_rsync.stat().st_mode | stat.S_IXUSR)
    env["RSYNC_BIN"] = str(good_rsync)
    completed2 = subprocess.run(
        ["sh", str(script_path)], capture_output=True, text=True, env=env, timeout=60, check=False
    )
    assert completed2.returncode == 1, completed2.stderr + completed2.stdout
    assert "NOT REPRODUCED" in completed2.stdout
