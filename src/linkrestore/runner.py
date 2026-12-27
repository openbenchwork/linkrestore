"""Bounded-scratch, single-worker execution of fixture/adapter restore cases."""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from .adapters import AdapterRuntime, AdapterSpec, AdapterTools, probe_adapter_version, run_command
from .classify import Classification, classify_grade, worst_status
from .grade import Grade, Violation, changed_paths, grade_restore, is_zero_fill_content_mismatch
from .materialize import fingerprint_tree, materialize_fixture
from .model import Fixture

DEFAULT_SCRATCH_CAP_BYTES = 10 * 1024 * 1024 * 1024  # 10 GiB


class ScratchBudgetExceeded(RuntimeError):
    """Raised when a case would push reserved scratch space past the cap."""


class WorkerBusy(RuntimeError):
    """Raised when another linkrestore worker holds the runtime lock."""


@dataclass
class ScratchStats:
    cap_bytes: int
    peak_reserved_bytes: int
    total_reserved_bytes: int
    max_case_reserved_bytes: int
    cases_run: int
    peak_case_directory_bytes: int


class ScratchManager:
    """Owns the ignored runtime scratch directory, its lock and a byte budget.

    Only one worker may hold the lock at a time.  A case reserves its estimated
    footprint before running and the reservation is released after the case
    directory is removed, so the budget bounds active scratch rather than
    cumulative writes across the whole run.
    """

    def __init__(self, root: Path, cap_bytes: int = DEFAULT_SCRATCH_CAP_BYTES) -> None:
        if cap_bytes <= 0:
            raise ValueError("scratch cap must be positive")
        self.root = Path(root).resolve()
        self.cap_bytes = cap_bytes
        self.runs_dir = self.root / "runs"
        self.templates_dir = self.root / "templates"
        self.lock_path = self.root / "worker.lock"
        self._lock_handle: TextIO | None = None
        self._active_reserved = 0
        self._peak_reserved = 0
        self._total_reserved = 0
        self._max_case_reserved = 0
        self._cases_run = 0
        self._peak_case_dir_bytes = 0
        self._run_id = f"{os.getpid()}-{time.time_ns()}"

    def __enter__(self) -> ScratchManager:
        self.root.mkdir(parents=True, exist_ok=True)
        handle = open(self.lock_path, "w", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            handle.close()
            raise WorkerBusy(f"another linkrestore worker holds {self.lock_path}") from exc
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        self._lock_handle = handle
        # The lock guarantees no other worker is using runs_dir; remove leftovers
        # from interrupted runs before starting.
        for leftover in (self.runs_dir, self.templates_dir):
            if leftover.exists():
                shutil.rmtree(leftover)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.templates_dir.mkdir(parents=True, exist_ok=True)
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        for leftover in (self.runs_dir, self.templates_dir):
            if leftover.exists():
                shutil.rmtree(leftover, ignore_errors=True)
        if self._lock_handle is not None:
            try:
                fcntl.flock(self._lock_handle.fileno(), fcntl.LOCK_UN)
            finally:
                self._lock_handle.close()
                self._lock_handle = None

    def reserve(self, nbytes: int) -> None:
        if nbytes < 0:
            raise ValueError("reservation must be non-negative")
        if self._active_reserved + nbytes > self.cap_bytes:
            raise ScratchBudgetExceeded(
                f"case reservation {nbytes} bytes would raise active scratch to "
                f"{self._active_reserved + nbytes} bytes, above cap {self.cap_bytes}"
            )
        self._active_reserved += nbytes
        self._peak_reserved = max(self._peak_reserved, self._active_reserved)
        self._total_reserved += nbytes
        self._max_case_reserved = max(self._max_case_reserved, nbytes)

    def release(self, nbytes: int) -> None:
        self._active_reserved = max(0, self._active_reserved - nbytes)

    def new_case_dir(self, name: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._")[:160] or "case"
        case_dir = self.runs_dir / f"{self._run_id}-{self._cases_run:04d}-{safe}"
        case_dir.mkdir(parents=True, exist_ok=False)
        self._cases_run += 1
        return case_dir

    def remove_case_dir(self, case_dir: Path) -> None:
        try:
            if case_dir.exists():
                self._peak_case_dir_bytes = max(self._peak_case_dir_bytes, _directory_bytes(case_dir))
        finally:
            shutil.rmtree(case_dir, ignore_errors=True)

    @property
    def active_reserved(self) -> int:
        return self._active_reserved

    def stats(self) -> ScratchStats:
        return ScratchStats(
            cap_bytes=self.cap_bytes,
            peak_reserved_bytes=self._peak_reserved,
            total_reserved_bytes=self._total_reserved,
            max_case_reserved_bytes=self._max_case_reserved,
            cases_run=self._cases_run,
            peak_case_directory_bytes=self._peak_case_dir_bytes,
        )


def _directory_bytes(path: Path) -> int:
    total = 0
    for dirpath, _, filenames in os.walk(path):
        for name in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def _command_failed(records: list[dict[str, Any]] | list[Any]) -> bool:
    for record in records:
        rc = record["returncode"] if isinstance(record, dict) else record.returncode
        timed_out = record["timed_out"] if isinstance(record, dict) else record.timed_out
        if rc != 0 or timed_out:
            return True
    return False


def _records_to_dicts(records: list[Any]) -> list[dict[str, Any]]:
    return [record.to_dict() for record in records]


def _grade_has_zero_fill(grade: Grade) -> bool:
    return any(is_zero_fill_content_mismatch(v) for v in grade.violations)


def run_case(
    fixture: Fixture,
    adapter: AdapterSpec,
    tools: AdapterTools,
    scratch: ScratchManager,
    *,
    tool_version: str = "",
    timeout: float = 120.0,
    case_name: str | None = None,
) -> dict[str, Any]:
    """Run one fixture against one adapter with two consecutive restores."""
    started = time.monotonic()
    footprint = fixture.estimate_scratch_bytes()
    scratch.reserve(footprint)
    case_dir: Path | None = None
    try:
        name = case_name or f"{adapter.name}--{fixture.id}"
        case_dir = scratch.new_case_dir(name)
        runtime = AdapterRuntime(adapter, case_dir, tools, timeout=timeout)
        dest_tree_root = runtime.dest_tree_root
        materialize_fixture(fixture, runtime.src_dir, dest_tree_root)
        source_state = fingerprint_tree(runtime.src_dir)
        dest_pre = fingerprint_tree(dest_tree_root)

        setup_records = runtime.setup()
        setup_records_dicts = _records_to_dicts(setup_records)
        setup_failed = _command_failed(setup_records_dicts)
        first_records: list[dict[str, Any]] = []
        second_records: list[dict[str, Any]] = []
        post1_state = None
        post2_state = None
        if setup_failed:
            failure = Grade(
                violations=[Violation("command_failed", None, "adapter setup command failed")],
                observations={},
            )
            first_grade = second_grade = failure
            first_cls = second_cls = Classification("tool_error", "tool-error", "setup command failed")
            first_failed = second_failed = True
            command_failed = True
            changed: list[str] = []
        else:
            first_records = _records_to_dicts(runtime.restore())
            first_failed = _command_failed(first_records)
            post1_state = fingerprint_tree(dest_tree_root)
            first_grade = grade_restore(fixture, source_state, dest_pre, post1_state, dest_tree_root)
            first_cls = classify_grade(
                adapter, fixture, source_state, dest_pre, first_grade, command_failed=first_failed
            )

            second_records = _records_to_dicts(runtime.restore())
            second_failed = _command_failed(second_records)
            post2_state = fingerprint_tree(dest_tree_root)
            second_grade = grade_restore(fixture, source_state, dest_pre, post2_state, dest_tree_root)
            second_cls = classify_grade(
                adapter, fixture, source_state, dest_pre, second_grade, command_failed=second_failed
            )
            changed = changed_paths(post1_state, post2_state, fixture)
            command_failed = bool(first_failed or second_failed)

        overall_status = worst_status(first_cls.status, second_cls.status)
        if first_cls.status != "pass":
            finding = first_cls.finding
            note = first_cls.note
        else:
            finding = second_cls.finding
            note = second_cls.note
        if overall_status == "pass":
            finding = None
            note = ""
        overall = Classification(overall_status, finding, note)
        duration_ms = int((time.monotonic() - started) * 1000)
        return {
            "fixture_id": fixture.id,
            "category": fixture.category,
            "description": fixture.description,
            "fixture_seed": fixture.seed,
            "adapter": adapter.name,
            "family": adapter.family,
            "variant": adapter.variant,
            "pinned_version": adapter.version,
            "tool_version": tool_version,
            "classification": overall.status,
            "finding": overall.finding,
            "note": overall.note,
            "first_classification": first_cls.status,
            "first_finding": first_cls.finding,
            "second_classification": second_cls.status,
            "second_finding": second_cls.finding,
            "first_violations": [v.to_dict() for v in first_grade.violations],
            "second_violations": [v.to_dict() for v in second_grade.violations],
            "first_ok": first_grade.ok,
            "second_ok": second_grade.ok,
            "first_violation_types": sorted({v.type for v in first_grade.violations}),
            "second_violation_types": sorted({v.type for v in second_grade.violations}),
            "first_observations": first_grade.observations,
            "second_observations": second_grade.observations,
            "first_zero_fill_signature": _grade_has_zero_fill(first_grade),
            "second_zero_fill_signature": _grade_has_zero_fill(second_grade),
            "first_zeroed_bytes": sum(
                int(v.extra.get("zeroed_bytes", 0) or 0) for v in first_grade.violations
            ),
            "second_zeroed_bytes": sum(
                int(v.extra.get("zeroed_bytes", 0) or 0) for v in second_grade.violations
            ),
            "first_extra_link_retained": bool(first_grade.observations.get("extra_link_retained", False)),
            "second_extra_link_retained": bool(second_grade.observations.get("extra_link_retained", False)),
            "second_restore_state_changed": bool(changed),
            "changed_paths_second": changed,
            "setup_commands": setup_records_dicts,
            "first_commands": first_records,
            "second_commands": second_records,
            "command_failed": command_failed,
            "duration_ms": duration_ms,
            "footprint_bytes": footprint,
            "source_path_count": len(fixture.source.files),
            "untouched_path_count": len(fixture.untouched),
        }
    finally:
        if case_dir is not None:
            scratch.remove_case_dir(case_dir)
        scratch.release(footprint)


def resolve_adapter_versions(adapters: list[AdapterSpec], tools: AdapterTools) -> dict[str, str]:
    return {spec.name: probe_adapter_version(spec, tools) for spec in adapters}


def prepare_restic_templates(
    adapters: list[AdapterSpec], tools: AdapterTools, scratch: ScratchManager
) -> None:
    """Initialize one empty-password restic repository skeleton per version.

    Restic's key derivation makes ``init`` cost a couple of seconds.  Each case
    copies this skeleton into its own scratch directory and runs ``backup`` and
    ``restore`` against the independent copy.  No snapshots are shared.
    """
    versions = sorted({spec.version for spec in adapters if spec.family == "restic" and spec.version})
    for version in versions:
        target = scratch.templates_dir / f"restic-{version}"
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_dir = scratch.templates_dir / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        env = {key: value for key, value in os.environ.items() if not key.startswith("RESTIC_")}
        env.update({"TMPDIR": str(tmp_dir), "TEMP": str(tmp_dir), "TMP": str(tmp_dir), "LC_ALL": "C"})
        binary = tools.restic(version)
        record = run_command(
            [str(binary), "--insecure-no-password", "-q", "-r", str(target), "init"],
            cwd=scratch.templates_dir,
            env=env,
            timeout=120.0,
        )
        if record.returncode != 0:
            raise RuntimeError(f"restic {version} template init failed: {record.stderr_tail}")
        tools.restic_templates[version] = target


def run_suite(
    fixtures: list[Fixture],
    adapters: list[AdapterSpec],
    tools: AdapterTools,
    scratch: ScratchManager,
    *,
    timeout: float = 120.0,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    """Run every fixture against every adapter sequentially (single worker)."""
    versions = resolve_adapter_versions(adapters, tools)
    prepare_restic_templates(adapters, tools, scratch)
    results: list[dict[str, Any]] = []
    for fixture in fixtures:
        for adapter in adapters:
            result = run_case(
                fixture,
                adapter,
                tools,
                scratch,
                tool_version=versions[adapter.name],
                timeout=timeout,
            )
            results.append(result)
            if progress is not None:
                progress(result)
    return results
