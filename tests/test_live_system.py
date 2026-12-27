from __future__ import annotations

import pytest

from linkrestore.adapters import AdapterTools, probe_adapter_version, select_adapters
from linkrestore.runner import run_case, run_suite

pytestmark = pytest.mark.live

SYSTEM_FIXTURES = [
    "split_links-01",
    "split_links-02",
    "merge_links-01",
    "merge_links-04",
    "unchanged_topology-03",
    "unchanged_topology-10",
    "unchanged_timestamps-04",
    "partial_change-01",
    "untouched_extras-02",
    "split_with_extra_link-02",
    "group_transforms-03",
    "content_swap-01",
    "mixed_nested-04",
]


def _run(fixture, spec, tools, scratch):
    return run_case(fixture, spec, tools, scratch, tool_version=probe_adapter_version(spec, tools))


def test_live_system_tool_versions(live_tools, adapter_map):
    for name in ("rsync-hardlinks", "tar-default", "cp-archive"):
        version = probe_adapter_version(adapter_map[name], live_tools)
        assert version != "unavailable", f"{name} tool missing"
        assert any(word in version.lower() for word in ("rsync", "tar", "cp"))
    for binary in ("rsync", "tar", "cp"):
        assert live_tools.system(binary).exists()


def test_live_rsync_default_and_inplace_behavior(fixtures_by_id, adapter_map, live_tools, live_scratch):
    default = adapter_map["rsync-hardlinks"]
    inplace = adapter_map["rsync-hardlinks-inplace"]
    # Correctness on split/merge/extra-link fixtures.
    for fixture_id in ("split_links-01", "merge_links-01", "untouched_extras-02", "unchanged_timestamps-04"):
        result = _run(fixtures_by_id[fixture_id], default, live_tools, live_scratch)
        assert result["classification"] == "pass", (fixture_id, result["first_violations"])
        assert result["second_restore_state_changed"] is False
    # Identical content/mtime leaves pre-existing merged destination files linked.
    topo = _run(fixtures_by_id["unchanged_topology-10"], default, live_tools, live_scratch)
    assert topo["classification"] == "documented_limitation"
    assert topo["finding"] == "rsync-documented-extraneous-hardlinks"
    assert topo["first_violation_types"] == ["source_link_merged"]
    assert topo["second_restore_state_changed"] is False
    # --inplace writes through shared destination inodes (documented caveat).
    corrupt = _run(fixtures_by_id["untouched_extras-02"], inplace, live_tools, live_scratch)
    assert corrupt["classification"] == "documented_limitation"
    assert corrupt["finding"] == "rsync-inplace-hardlink-caveat"
    assert "untouched_content_changed" in corrupt["first_violation_types"]
    split = _run(fixtures_by_id["split_links-01"], inplace, live_tools, live_scratch)
    assert split["classification"] == "documented_limitation"
    assert "content_mismatch" in split["first_violation_types"]
    assert split["second_restore_state_changed"] is True


def test_live_tar_default_and_overwrite_behavior(fixtures_by_id, adapter_map, live_tools, live_scratch):
    default = adapter_map["tar-default"]
    overwrite = adapter_map["tar-overwrite"]
    for fixture_id in (
        "split_links-01",
        "merge_links-01",
        "unchanged_topology-10",
        "untouched_extras-02",
        "unchanged_timestamps-04",
    ):
        result = _run(fixtures_by_id[fixture_id], default, live_tools, live_scratch)
        assert result["classification"] == "pass", (fixture_id, result["first_violations"])
        assert result["second_restore_state_changed"] is False
    corrupt = _run(fixtures_by_id["split_links-01"], overwrite, live_tools, live_scratch)
    assert corrupt["classification"] == "documented_limitation"
    assert corrupt["finding"] == "tar-overwrite-inplace"
    assert "content_mismatch" in corrupt["first_violation_types"]
    topo = _run(fixtures_by_id["unchanged_topology-10"], overwrite, live_tools, live_scratch)
    assert topo["classification"] == "documented_limitation"
    assert "source_link_merged" in topo["first_violation_types"]


def test_live_cp_archive_behavior(fixtures_by_id, adapter_map, live_tools, live_scratch):
    spec = adapter_map["cp-archive"]
    for fixture_id in (
        "split_links-01",
        "merge_links-01",
        "unchanged_topology-10",
        "untouched_extras-02",
        "unchanged_timestamps-04",
        "split_with_extra_link-02",
    ):
        result = _run(fixtures_by_id[fixture_id], spec, live_tools, live_scratch)
        assert result["classification"] == "pass", (fixture_id, result["first_violations"])
        assert result["second_restore_state_changed"] is False


def test_live_system_matrix_smoke(fixtures_by_id, adapter_specs, live_tools, live_scratch):
    adapters = select_adapters(adapter_specs, "system")
    fixtures = [fixtures_by_id[fid] for fid in SYSTEM_FIXTURES]
    results = run_suite(fixtures, adapters, live_tools, live_scratch, timeout=60.0)
    assert len(results) == len(fixtures) * len(adapters)
    assert not any(r["command_failed"] for r in results)
    for result in results:
        assert result["classification"] != "tool_error", result["adapter"]
        if result["adapter"] in ("tar-default", "cp-archive"):
            assert result["classification"] == "pass", (
                result["fixture_id"],
                result["adapter"],
                result["first_violations"],
            )
        else:
            assert result["classification"] in ("pass", "documented_limitation"), (
                result["fixture_id"],
                result["adapter"],
                result["classification"],
                result["first_violations"],
            )
    for adapter in ("rsync-hardlinks", "rsync-hardlinks-inplace", "tar-overwrite"):
        assert any(
            r["adapter"] == adapter and r["classification"] == "documented_limitation" for r in results
        ), f"{adapter} did not show its documented limitation on the smoke fixtures"
    assert isinstance(live_tools, AdapterTools)
