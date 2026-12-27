"""Verify restored trees against source contents, hard-link groups and untouched files."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .materialize import TreeState
from .model import Fixture


@dataclass(frozen=True)
class Violation:
    type: str
    path: str | None = None
    detail: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.type}
        if self.path is not None:
            out["path"] = self.path
        if self.detail:
            out["detail"] = self.detail
        if self.extra:
            out["extra"] = self.extra
        return out

    def to_text(self) -> str:
        where = f" {self.path}" if self.path else ""
        return f"{self.type}{where}"


@dataclass(frozen=True)
class Grade:
    violations: list[Violation]
    observations: dict[str, Any]

    @property
    def ok(self) -> bool:
        return not self.violations

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "violations": [v.to_dict() for v in self.violations],
            "observations": self.observations,
        }


def _source_partition(source_state: TreeState, paths: list[str]) -> dict[str, tuple[str, ...]]:
    """Expected partition of ``paths`` based on the materialized source inodes."""
    present = [p for p in paths if p in source_state.entries]
    result: dict[str, tuple[str, ...]] = {}
    for path in present:
        st = source_state.entries[path]
        group = tuple(sorted(p for p in present if source_state.entries[p].inode_key == st.inode_key))
        result[path] = group
    return result


def grade_restore(
    fixture: Fixture,
    source_state: TreeState,
    dest_pre: TreeState,
    dest_post: TreeState,
    dest_root: Path,
) -> Grade:
    """Compare a restored destination tree with the fixture contract."""
    violations: list[Violation] = []
    source_paths = sorted(fixture.source.files)
    untouched = sorted(fixture.untouched)
    post = dest_post.entries

    # 1. Source paths: existence, regular-file type, bytes/length, mtime.
    for path in source_paths:
        expected = source_state.entries[path]
        actual = post.get(path)
        if actual is None:
            violations.append(Violation("missing_path", path, "source path missing after restore"))
            continue
        if not actual.regular:
            violations.append(Violation("content_mismatch", path, "restored path is not a regular file"))
            continue
        if actual.size != expected.size or actual.sha256 != expected.sha256:
            extra: dict[str, Any] = {
                "expected_size": expected.size,
                "actual_size": actual.size,
                "expected_sha256": expected.sha256,
                "actual_sha256": actual.sha256,
                "size_equal": actual.size == expected.size,
                "zeroed_bytes": 0,
                "mismatched_bytes": 0,
            }
            if actual.size == expected.size:
                expected_bytes = fixture.source.effective_content(path).render()
                try:
                    actual_bytes = (dest_root / path).read_bytes()
                except OSError:
                    actual_bytes = b""
                mismatched = 0
                zeroed = 0
                for exp_byte, act_byte in zip(expected_bytes, actual_bytes, strict=False):
                    if exp_byte != act_byte:
                        mismatched += 1
                        if exp_byte != 0 and act_byte == 0:
                            zeroed += 1
                extra["mismatched_bytes"] = mismatched
                extra["zeroed_bytes"] = zeroed
            pre = dest_pre.entries.get(path)
            extra["pre_exists"] = pre is not None
            extra["pre_nlink"] = pre.nlink if pre is not None else 0
            extra["pre_shared_inode"] = bool(pre is not None and pre.nlink > 1)
            detail = (
                f"content mismatch: expected {expected.size} bytes sha256={expected.sha256[:12]}, "
                f"got {actual.size} bytes sha256={actual.sha256[:12]}"
            )
            if extra["zeroed_bytes"]:
                detail += f", {extra['zeroed_bytes']} expected-nonzero bytes are zero"
            violations.append(Violation("content_mismatch", path, detail, extra))
        if actual.mtime_ns != expected.mtime_ns:
            violations.append(
                Violation(
                    "source_mtime_mismatch",
                    path,
                    f"expected mtime_ns={expected.mtime_ns}, got {actual.mtime_ns}",
                    {"expected_mtime_ns": expected.mtime_ns, "actual_mtime_ns": actual.mtime_ns},
                )
            )

    # 2. Source hard-link topology, restricted to source paths.
    expected_partition = _source_partition(source_state, source_paths)
    actual_present = [p for p in source_paths if p in post and post[p].regular]
    actual_inode_groups: dict[tuple[int, int], tuple[str, ...]] = {}
    for path in actual_present:
        st = post[path]
        actual_inode_groups.setdefault(st.inode_key, ())
    for key in actual_inode_groups:
        actual_inode_groups[key] = tuple(sorted(p for p in actual_present if post[p].inode_key == key))

    checked_split: set[tuple[str, ...]] = set()
    for path in sorted(expected_partition):
        expected_group = expected_partition[path]
        if len(expected_group) < 2 or expected_group in checked_split:
            continue
        checked_split.add(expected_group)
        if any(member not in actual_present for member in expected_group):
            continue
        inodes = {post[member].inode_key for member in expected_group}
        if len(inodes) > 1:
            violations.append(
                Violation(
                    "source_link_split",
                    None,
                    f"source hard-link group {list(expected_group)} has {len(inodes)} distinct inodes",
                    {"paths": list(expected_group), "distinct_inodes": len(inodes)},
                )
            )

    seen_merged: set[tuple[str, ...]] = set()
    for group in sorted(actual_inode_groups.values()):
        if len(group) < 2 or group in seen_merged:
            continue
        seen_merged.add(group)
        expected_groups = sorted({expected_partition[p] for p in group})
        if len(expected_groups) > 1:
            violations.append(
                Violation(
                    "source_link_merged",
                    None,
                    f"source paths {list(group)} share an inode but belong to "
                    f"{len(expected_groups)} expected inode groups",
                    {"paths": list(group), "expected_groups": [list(g) for g in expected_groups]},
                )
            )

    # Observations: extra destination paths still sharing inodes with source paths.
    stale_extra_links: list[dict[str, str]] = []
    source_set = set(source_paths)
    for group in dest_post.groups():
        src_members = [p for p in group if p in source_set]
        extra_members = [p for p in group if p not in source_set]
        if src_members and extra_members:
            for src in src_members:
                for extra_path in extra_members:
                    stale_extra_links.append({"source": src, "extra": extra_path})
    stale_extra_links.sort(key=lambda item: (item["source"], item["extra"]))

    # 3. Designated untouched files: bytes, mtime, inode identity.
    for path in untouched:
        pre = dest_pre.entries.get(path)
        if pre is None:
            raise ValueError(f"untouched path {path!r} missing from destination pre-state")
        actual = post.get(path)
        if actual is None:
            violations.append(Violation("untouched_missing", path, "untouched destination path was removed"))
            continue
        if not actual.regular:
            violations.append(
                Violation("untouched_content_changed", path, "untouched path is no longer a regular file")
            )
            continue
        if actual.size != pre.size or actual.sha256 != pre.sha256:
            violations.append(
                Violation(
                    "untouched_content_changed",
                    path,
                    f"untouched content changed: expected {pre.size} bytes sha256={pre.sha256[:12]}, "
                    f"got {actual.size} bytes sha256={actual.sha256[:12]}",
                    {
                        "expected_size": pre.size,
                        "actual_size": actual.size,
                        "expected_sha256": pre.sha256,
                        "actual_sha256": actual.sha256,
                    },
                )
            )
        if actual.inode_key != pre.inode_key:
            violations.append(
                Violation(
                    "untouched_inode_changed",
                    path,
                    f"untouched inode changed: expected {pre.ino}, got {actual.ino}",
                    {"expected_ino": pre.ino, "actual_ino": actual.ino},
                )
            )
        if actual.mtime_ns != pre.mtime_ns:
            violations.append(
                Violation(
                    "untouched_mtime_changed",
                    path,
                    f"untouched mtime changed: expected mtime_ns={pre.mtime_ns}, got {actual.mtime_ns}",
                    {"expected_mtime_ns": pre.mtime_ns, "actual_mtime_ns": actual.mtime_ns},
                )
            )

    # 4. Unexpected new paths.
    known = source_set | set(untouched)
    for path in sorted(set(post) - known):
        violations.append(Violation("unexpected_path", path, "restore created an unexpected path"))

    observations = {
        "source_paths": len(source_paths),
        "untouched_checked": len(untouched),
        "source_link_groups_expected": [list(g) for g in fixture.source.link_groups()],
        "stale_extra_links": stale_extra_links,
        "extra_link_retained": bool(stale_extra_links),
        "dest_post_nontrivial_groups": [list(g) for g in dest_post.nontrivial_groups()],
        "post_file_count": len(post),
    }
    return Grade(violations=violations, observations=observations)


def is_zero_fill_content_mismatch(violation: Violation) -> bool:
    """True when a content mismatch looks like zero-filled regions in a same-size file."""
    if violation.type != "content_mismatch":
        return False
    extra = violation.extra
    return bool(
        extra.get("size_equal") and extra.get("zeroed_bytes", 0) > 0 and extra.get("pre_shared_inode", False)
    )


def logical_signature(state: TreeState, fixture: Fixture) -> dict[str, tuple[Any, ...]]:
    """Inode-number-independent snapshot of the full destination tree."""
    signature: dict[str, tuple[Any, ...]] = {}
    groups = state.groups()
    membership: dict[str, tuple[str, ...]] = {}
    for group in groups:
        for path in group:
            membership[path] = group
    for path, st in state.entries.items():
        signature[path] = (
            st.regular,
            st.size,
            st.mtime_ns,
            st.sha256,
            membership[path],
        )
    return signature


def changed_paths(before: TreeState, after: TreeState, fixture: Fixture) -> list[str]:
    a = logical_signature(before, fixture)
    b = logical_signature(after, fixture)
    return sorted(path for path in set(a) | set(b) if a.get(path) != b.get(path))
