from __future__ import annotations

from typing import Any

from linkrestore.model import ContentSpec, FileSpec, Fixture, TreeSpec


def reg(seed: int, size: int, mtime: int, patches: list[tuple[int, bytes]] | None = None) -> FileSpec:
    if patches:
        return FileSpec(content=ContentSpec(seed=seed, size=size, patches=tuple(patches)), mtime=mtime)
    return FileSpec(content=ContentSpec(seed=seed, size=size), mtime=mtime)


def ln(target: str) -> FileSpec:
    return FileSpec(link=target)


def make_fixture(
    *,
    fixture_id: str = "split_links-99",
    source: dict[str, FileSpec],
    destination: dict[str, FileSpec],
    untouched: tuple[str, ...] | None = None,
) -> Fixture:
    category = fixture_id.rsplit("-", 1)[0]
    if untouched is None:
        untouched = tuple(sorted(set(destination) - set(source)))
    fixture = Fixture(
        id=fixture_id,
        category=category,
        description="unit-test fixture",
        seed=7,
        source=TreeSpec(files=dict(sorted(source.items()))),
        destination=TreeSpec(files=dict(sorted(destination.items()))),
        untouched=tuple(sorted(untouched)),
    )
    fixture.validate()
    return fixture


def synthetic_result(
    *,
    fixture_id: str = "split_links-01",
    category: str = "split_links",
    adapter: str = "restic-0.20.0-if-changed",
    family: str = "restic",
    variant: str = "if-changed",
    pinned_version: str | None = "0.20.0",
    tool_version: str = "restic 0.20.0 compiled with go1.27.4 on linux/amd64",
    classification: str = "pass",
    finding: str | None = None,
    first_classification: str | None = None,
    second_classification: str | None = None,
    first_violations: list[dict[str, Any]] | None = None,
    second_violations: list[dict[str, Any]] | None = None,
    first_violation_types: list[str] | None = None,
    second_violation_types: list[str] | None = None,
    first_extra_link_retained: bool = False,
    second_extra_link_retained: bool = False,
    second_restore_state_changed: bool = False,
    changed_paths_second: list[str] | None = None,
    command_failed: bool = False,
) -> dict[str, Any]:
    first = first_classification or classification
    second = second_classification or classification
    fv = first_violations or []
    sv = second_violations or []
    ftypes = first_violation_types if first_violation_types is not None else sorted({v["type"] for v in fv})
    stypes = second_violation_types if second_violation_types is not None else sorted({v["type"] for v in sv})
    return {
        "fixture_id": fixture_id,
        "category": category,
        "description": "synthetic",
        "fixture_seed": 1,
        "adapter": adapter,
        "family": family,
        "variant": variant,
        "pinned_version": pinned_version,
        "tool_version": tool_version,
        "classification": classification,
        "finding": finding,
        "note": "",
        "first_classification": first,
        "first_finding": finding if first != "pass" else None,
        "second_classification": second,
        "second_finding": finding if second != "pass" else None,
        "first_violations": fv,
        "second_violations": sv,
        "first_ok": first == "pass",
        "second_ok": second == "pass",
        "first_violation_types": ftypes,
        "second_violation_types": stypes,
        "first_observations": {},
        "second_observations": {},
        "first_zero_fill_signature": False,
        "second_zero_fill_signature": False,
        "first_extra_link_retained": first_extra_link_retained,
        "second_extra_link_retained": second_extra_link_retained,
        "second_restore_state_changed": second_restore_state_changed,
        "changed_paths_second": changed_paths_second or [],
        "setup_commands": [],
        "first_commands": [],
        "second_commands": [],
        "command_failed": command_failed,
        "duration_ms": 1,
        "footprint_bytes": 1000,
        "source_path_count": 2,
        "untouched_path_count": 1,
    }
