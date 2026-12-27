from __future__ import annotations

import os
import subprocess

import pytest

from linkrestore.adapters import AdapterSpec, AdapterTools, probe_adapter_version
from linkrestore.runner import run_case
from linkrestore.tools import RESTIC_RELEASES, sha256_file


def _selected_versions() -> list[str]:
    raw = os.environ.get("LINKRESTORE_RESTIC_VERSIONS", "0.19.1,0.20.0")
    return [v.strip() for v in raw.split(",") if v.strip()]


VERSIONS = _selected_versions()

pytestmark = [pytest.mark.live, pytest.mark.restic]


def _run(fixture, spec, tools, scratch):
    return run_case(fixture, spec, tools, scratch, tool_version=probe_adapter_version(spec, tools))


def _fresh_tools(live_tools, version):
    """Tools without a repository template, forcing a fresh restic init per case.

    restic chooses a random chunker polynomial at repository initialization, so
    a fresh init yields a new chunk layout.  Issue #22085 retries use this to
    avoid assuming one particular layout.
    """
    return AdapterTools(
        runtime_dir=live_tools.runtime_dir,
        restic_binaries={version: live_tools.restic(version)},
    )


def _run_until_first_classification(fixture, spec, version, live_tools, live_scratch, want, max_attempts=10):
    last = None
    for attempt in range(1, max_attempts + 1):
        last = _run(fixture, spec, _fresh_tools(live_tools, version), live_scratch)
        if last["first_classification"] == want:
            return last, attempt
    raise AssertionError(
        f"fixture {fixture.id} with {spec.name} never reached {want} in {max_attempts} fresh "
        f"repositories; last classifications: {last and (last['first_classification'], last['first_violation_types'])}"
    )


@pytest.mark.parametrize("version", VERSIONS)
def test_live_restic_binary_pin(version, live_tools):
    binary = live_tools.restic(version)
    assert binary.is_file()
    assert sha256_file(binary) == RESTIC_RELEASES[version].binary_sha256
    spec = AdapterSpec(
        name=f"restic-{version}-if-changed",
        family="restic",
        variant="if-changed",
        version=version,
    )
    resolved = probe_adapter_version(spec, live_tools)
    assert f"restic {version}" in resolved


@pytest.mark.parametrize("version", VERSIONS)
def test_live_restic_partial_change_by_version(
    version, fixtures_by_id, adapter_map, live_tools, live_scratch
):
    if_changed = adapter_map[f"restic-{version}-if-changed"]
    always = adapter_map[f"restic-{version}-always"]
    big = fixtures_by_id["partial_change-08"]  # 8 MiB, destination hard-linked to untouched keep
    independent = fixtures_by_id["partial_change-09"]  # 8 MiB control, independent destination
    two_mib_control = fixtures_by_id["partial_change-06"]  # 2 MiB control, independent destination

    if version == "0.19.1":
        # The bug's expression depends on the repository's random chunker
        # polynomial, so retry fresh initializations until the first restore
        # exhibits the zero-fill signature.
        res_if, attempts_if = _run_until_first_classification(
            big, if_changed, version, live_tools, live_scratch, "known_issue_22085"
        )
        res_always, attempts_always = _run_until_first_classification(
            big, always, version, live_tools, live_scratch, "known_issue_22085"
        )
        for res in (res_if, res_always):
            assert res["classification"] == "known_issue_22085"
            assert res["finding"] == "restic-issue-22085-zero-fill"
            assert res["first_zero_fill_signature"] is True
            assert res["first_zeroed_bytes"] > 100_000
            assert "content_mismatch" in res["first_violation_types"]
            assert "untouched_content_changed" not in res["first_violation_types"]
        assert 1 <= attempts_if <= 10
        assert 1 <= attempts_always <= 10
        # if-changed trusts size+mtime on the second run and keeps the corruption.
        assert res_if["second_classification"] == "known_issue_22085"
        assert res_if["second_restore_state_changed"] is False
        # always re-verifies content and repairs the damage on the second run.
        assert res_always["second_classification"] == "pass"
        assert res_always["second_restore_state_changed"] is True
        assert res_always["changed_paths_second"] == ["data.bin"]
    elif version == "0.20.0":
        # Fixed behavior must hold for any chunk layout: one fresh repo each.
        res_if = _run(big, if_changed, _fresh_tools(live_tools, version), live_scratch)
        res_always = _run(big, always, _fresh_tools(live_tools, version), live_scratch)
        for res in (res_if, res_always):
            assert res["classification"] == "pass", res["first_violations"]
            assert res["first_zero_fill_signature"] is False
            assert res["second_restore_state_changed"] is False
    else:  # pragma: no cover - only pinned versions are supported
        raise AssertionError(f"unexpected pinned restic version {version}")

    for fixture in (independent, two_mib_control):
        res = _run(fixture, if_changed, _fresh_tools(live_tools, version), live_scratch)
        assert res["classification"] == "pass", (res["fixture_id"], res["first_violations"])
        assert res["first_zero_fill_signature"] is False


@pytest.mark.parametrize("version", VERSIONS)
def test_live_restic_topology_metadata_and_regular_restores(
    version, fixtures_by_id, adapter_map, live_tools, live_scratch
):
    if_changed = adapter_map[f"restic-{version}-if-changed"]

    for fixture_id in ("split_links-01", "merge_links-01", "split_with_extra_link-02", "untouched_extras-02"):
        res = _run(fixtures_by_id[fixture_id], if_changed, live_tools, live_scratch)
        assert res["classification"] == "pass", (fixture_id, res["first_violations"])

    topo = _run(fixtures_by_id["unchanged_topology-10"], if_changed, live_tools, live_scratch)
    assert topo["classification"] == "unexpected_divergence"
    assert topo["finding"] == "restic-unchanged-hardlink-topology"
    assert "source_link_merged" in topo["first_violation_types"]
    assert topo["second_restore_state_changed"] is False

    mtime = _run(fixtures_by_id["unchanged_timestamps-04"], if_changed, live_tools, live_scratch)
    assert mtime["classification"] == "unsupported_semantics"
    assert mtime["finding"] == "restic-extra-link-metadata-propagation"
    assert "untouched_mtime_changed" in mtime["first_violation_types"]
    assert mtime["first_extra_link_retained"] is True
    assert mtime["second_restore_state_changed"] is False

    same = _run(fixtures_by_id["unchanged_timestamps-05"], if_changed, live_tools, live_scratch)
    assert same["classification"] == "pass", same["first_violations"]
    assert same["first_extra_link_retained"] is True


@pytest.mark.parametrize("version", VERSIONS)
def test_live_restic_repro_scripts(version, project_root, live_tools, tmp_path):
    scripts = sorted((project_root / "repros").glob(f"restic-{version}-*.sh"))
    assert scripts, f"no checked-in repro scripts for restic {version}"
    binary = live_tools.restic(version)
    for script in scripts:
        env = dict(os.environ, RESTIC_BIN=str(binary), TMPDIR=str(tmp_path))
        completed = subprocess.run(
            ["sh", str(script)], capture_output=True, text=True, env=env, timeout=300, check=False
        )
        assert completed.returncode == 0, (script.name, completed.stderr + completed.stdout)
        assert "REPRODUCED" in completed.stdout, (script.name, completed.stdout)
