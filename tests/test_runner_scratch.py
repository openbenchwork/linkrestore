from __future__ import annotations

import shutil
import stat

import pytest
from support import make_fixture, reg

from linkrestore.adapters import AdapterSpec, AdapterTools
from linkrestore.runner import (
    ScratchBudgetExceeded,
    ScratchManager,
    WorkerBusy,
    run_case,
)


def test_scratch_manager_enforces_cap_and_cleans_case_dirs(tmp_path):
    root = tmp_path / "runtime"
    manager = ScratchManager(root, cap_bytes=100)
    with manager:
        manager.reserve(60)
        assert manager.active_reserved == 60
        with pytest.raises(ScratchBudgetExceeded):
            manager.reserve(50)
        manager.release(60)
        manager.reserve(100)
        manager.release(100)
        case = manager.new_case_dir("some/case name")
        (case / "data.bin").write_bytes(b"x" * 25)
        stats_before = manager.stats()
        manager.remove_case_dir(case)
        assert not case.exists()
    stats = manager.stats()
    assert stats.cap_bytes == 100
    assert stats.peak_reserved_bytes == 100
    assert stats.max_case_reserved_bytes == 100
    assert stats.cases_run == 1
    assert stats.peak_case_directory_bytes >= 25
    assert stats_before.cases_run == 1
    assert not (root / "runs").exists()
    with pytest.raises(ValueError):
        ScratchManager(root, cap_bytes=0)


def test_scratch_manager_lock_allows_only_one_worker(tmp_path):
    root = tmp_path / "runtime"
    with ScratchManager(root) as first:
        first.reserve(1)
        with pytest.raises(WorkerBusy):
            with ScratchManager(root):
                pass
        # A stale file inside runs/ from an interrupted run is removed on entry.
        (first.runs_dir / "stale").mkdir()
    with ScratchManager(root) as second:
        assert second.active_reserved == 0
        assert not (second.runs_dir / "stale").exists()


def _write_script(path, content):
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_run_case_orchestrates_two_restores_and_detects_state_change(tmp_path):
    real_cp = shutil.which("cp")
    assert real_cp is not None
    state_file = tmp_path / "calls.txt"
    fake_cp = _write_script(
        tmp_path / "fake-cp",
        f"""#!/bin/sh
set -eu
n=$(cat "{state_file}" 2>/dev/null || echo 0)
n=$((n + 1))
echo "$n" > "{state_file}"
"{real_cp}" -a "$2" "$3"
if [ "$n" -eq 1 ]; then
  printf 'CORRUPT' > "$3/a.bin"
fi
""",
    )
    fixture = make_fixture(
        fixture_id="untouched_extras-94",
        source={"a.bin": reg(1, 200, 1_700_000_010)},
        destination={"a.bin": reg(2, 200, 1_700_000_000), "keep.bin": reg(3, 50, 1_700_000_001)},
    )
    spec = AdapterSpec(name="fake-cp", family="cp", variant="default")
    tools = AdapterTools(system_binaries={"cp": fake_cp})
    with ScratchManager(tmp_path / "runtime", cap_bytes=10 * 1024 * 1024) as scratch:
        result = run_case(fixture, spec, tools, scratch, tool_version="fake cp 1.0", case_name="fake case")
        stats = scratch.stats()
    assert state_file.read_text().strip() == "2"
    assert result["first_classification"] == "unexpected_divergence"
    assert result["first_ok"] is False
    assert "content_mismatch" in result["first_violation_types"]
    assert result["second_classification"] == "pass"
    assert result["second_ok"] is True
    assert result["classification"] == "unexpected_divergence"
    assert result["second_restore_state_changed"] is True
    assert result["changed_paths_second"] == ["a.bin"]
    assert len(result["first_commands"]) == 1
    assert len(result["second_commands"]) == 1
    assert result["command_failed"] is False
    assert result["tool_version"] == "fake cp 1.0"
    assert result["first_observations"]["untouched_checked"] == 1
    assert stats.cases_run == 1
    assert stats.peak_reserved_bytes == fixture.estimate_scratch_bytes()
    assert not (tmp_path / "runtime" / "runs").exists()


def test_run_case_reports_tool_error_when_restore_fails(tmp_path):
    fake_cp = _write_script(tmp_path / "failing-cp", "#!/bin/sh\necho boom >&2\nexit 7\n")
    fixture = make_fixture(
        fixture_id="merge_links-94", source={"a": reg(1, 20, 5)}, destination={"a": reg(2, 20, 4)}
    )
    spec = AdapterSpec(name="failing-cp", family="cp", variant="default")
    tools = AdapterTools(system_binaries={"cp": fake_cp})
    with ScratchManager(tmp_path / "runtime") as scratch:
        result = run_case(fixture, spec, tools, scratch)
    assert result["classification"] == "tool_error"
    assert result["finding"] == "tool-error"
    assert result["command_failed"] is True
    assert result["first_commands"][0]["returncode"] == 7
    assert "boom" in result["first_commands"][0]["stderr_tail"]


def test_run_case_uses_template_restic_repo_without_init(tmp_path):
    """Unit test of template copy path using a fake restic executable."""
    # A fake "restic" that succeeds on init/backup/restore and records argv.
    log = tmp_path / "restic.log"
    fake = _write_script(
        tmp_path / "fake-restic",
        f"""#!/bin/sh
echo "$@" >> "{log}"
exit 0
""",
    )
    from linkrestore.adapters import AdapterRuntime

    template = tmp_path / "template"
    template.mkdir()
    (template / "config").write_text("skeleton")
    spec = AdapterSpec(
        name="restic-0.20.0-if-changed", family="restic", variant="if-changed", version="0.20.0"
    )
    tools = AdapterTools(
        restic_binaries={"0.20.0": fake},
        restic_templates={"0.20.0": template},
    )
    case_dir = tmp_path / "case"
    runtime = AdapterRuntime(spec, case_dir, tools)
    runtime.prepare_dirs()
    records = runtime.setup()
    assert len(records) == 1  # backup only; init replaced by template copy
    assert "backup" in records[0].argv
    assert (case_dir / "work" / "repo" / "config").read_text() == "skeleton"
    assert "init" not in log.read_text()
    restore_records = runtime.restore()
    assert restore_records[0].argv[1:3] == ["--insecure-no-password", "-q"]
    assert "--overwrite" in restore_records[0].argv
    assert restore_records[0].argv[restore_records[0].argv.index("--overwrite") + 1] == "if-changed"
    env = runtime.env()
    assert env["TMPDIR"].startswith(str(case_dir.resolve()))
    assert "RESTIC_PASSWORD" not in env
