"""Classify observed restore outcomes as pass, documented, unsupported, known or unexpected.

The rubric is intentionally explicit and conservative:

``pass``
    All hard invariants hold: restored source paths have the expected bytes,
    lengths, mtimes and inode-sharing partition; untouched files keep bytes,
    mtime and inode; no unexpected paths appear.

``documented_limitation``
    A hard invariant fails in a way that follows from an explicit manual
    warning or documented option semantics:

    * rsync ``--hard-links`` manual: extraneous destination hard links are not
      broken explicitly when paths have no content differences; ``--inplace``
      does not break hard links ("tug of war").
    * GNU tar ``--overwrite``: overwrite existing files in place rather than
      unlinking first (in-place writes leak through shared destination inodes).

``unsupported_semantics``
    The failure touches a destination state outside the tool's documented
    model with no explicit warning (here: metadata restored onto a source path
    that an untouched destination file is still hard-linked to).

``known_issue_22085``
    restic < 0.20.0 content mismatch whose signature matches restic issue
    #22085: same-size file, pre-existing destination hard link, partially
    matching content, zero-filled regions.

``unexpected_divergence``
    A hard invariant fails without documented basis and without matching the
    known issue signature.  These are candidates for upstream reports; this
    project never files upstream issues automatically.

``tool_error``
    A restore command exited non-zero or timed out (not expected for any
    fixture/adapter in the current matrix).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .adapters import AdapterSpec
from .grade import Grade, is_zero_fill_content_mismatch
from .materialize import TreeState
from .model import Fixture
from .tools import RESTIC_RELEASES

STATUSES = [
    "pass",
    "documented_limitation",
    "unsupported_semantics",
    "known_issue_22085",
    "unexpected_divergence",
    "tool_error",
]
_SEVERITY = {status: index for index, status in enumerate(STATUSES)}


@dataclass(frozen=True)
class Classification:
    status: str
    finding: str | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "finding": self.finding, "note": self.note}


def worst_status(first: str, second: str) -> str:
    return first if _SEVERITY[first] >= _SEVERITY[second] else second


def _only_violations(grade: Grade, allowed: set[str]) -> bool:
    return all(v.type in allowed for v in grade.violations)


def _known_22085(adapter: AdapterSpec, grade: Grade) -> bool:
    if adapter.family != "restic" or adapter.version is None:
        return False
    if not RESTIC_RELEASES[adapter.version].affects_issue_22085:
        return False
    if not grade.violations or not _only_violations(grade, {"content_mismatch"}):
        return False
    return all(is_zero_fill_content_mismatch(v) for v in grade.violations)


def _extra_link_metadata_propagation(grade: Grade) -> bool:
    if not grade.violations:
        return False
    if not _only_violations(grade, {"untouched_mtime_changed"}):
        return False
    extra_paths = {pair["extra"] for pair in grade.observations.get("stale_extra_links", [])}
    return all(v.path in extra_paths for v in grade.violations)


def _rsync_documented_extraneous_links(
    grade: Grade,
    source_state: TreeState,
    dest_pre: TreeState,
) -> bool:
    """True if every violation is a pre-existing extra hard link left intact.

    Matches the rsync manual's --hard-links caveat: destination hard links are
    not broken explicitly when the involved paths have no content differences.
    """
    if not grade.violations or not _only_violations(grade, {"source_link_merged"}):
        return False
    for violation in grade.violations:
        paths = violation.extra.get("paths", [])
        if len(paths) < 2:
            return False
        pre_entries = [dest_pre.entries.get(path) for path in paths]
        if any(entry is None for entry in pre_entries):
            return False
        if len({entry.inode_key for entry in pre_entries if entry is not None}) != 1:
            return False
        for path in paths:
            src = source_state.entries.get(path)
            pre = dest_pre.entries.get(path)
            if src is None or pre is None:
                return False
            if src.sha256 != pre.sha256 or src.size != pre.size or src.mtime_ns != pre.mtime_ns:
                return False
    return True


def _finding_name(adapter: AdapterSpec, grade: Grade, status: str) -> str | None:
    if status == "pass":
        return None
    if status == "tool_error":
        return "tool-error"
    if status == "known_issue_22085":
        return "restic-issue-22085-zero-fill"
    if status == "unsupported_semantics":
        return "restic-extra-link-metadata-propagation"
    if adapter.family == "rsync":
        return (
            "rsync-inplace-hardlink-caveat"
            if adapter.variant == "inplace"
            else "rsync-documented-extraneous-hardlinks"
        )
    if adapter.family == "tar":
        return "tar-overwrite-inplace"
    if adapter.family == "restic":
        if grade.violations and _only_violations(grade, {"source_link_split", "source_link_merged"}):
            return "restic-unchanged-hardlink-topology"
        return "restic-unexpected-divergence"
    return f"{adapter.family}-unexpected-divergence"


def classify_grade(
    adapter: AdapterSpec,
    fixture: Fixture,
    source_state: TreeState,
    dest_pre: TreeState,
    grade: Grade,
    *,
    command_failed: bool = False,
) -> Classification:
    """Classify one graded restore (first or second)."""
    if command_failed:
        return Classification("tool_error", "tool-error", "restore command failed or timed out")
    if not grade.violations:
        return Classification("pass", None, "")

    if adapter.family == "restic":
        if _known_22085(adapter, grade):
            return Classification(
                "known_issue_22085",
                "restic-issue-22085-zero-fill",
                "same-size hard-linked destination file has zero-filled regions on restic < 0.20.0",
            )
        if _extra_link_metadata_propagation(grade):
            return Classification(
                "unsupported_semantics",
                "restic-extra-link-metadata-propagation",
                "metadata update propagated through a pre-existing extra hard link to an untouched path",
            )
        status = "unexpected_divergence"
        name = _finding_name(adapter, grade, status)
        return Classification(status, name, "undocumented restore divergence")

    if adapter.family == "rsync":
        if adapter.variant == "inplace":
            return Classification(
                "documented_limitation",
                "rsync-inplace-hardlink-caveat",
                "rsync --inplace writes through shared destination inodes (manual documents hard links not broken)",
            )
        if _rsync_documented_extraneous_links(grade, source_state, dest_pre):
            return Classification(
                "documented_limitation",
                "rsync-documented-extraneous-hardlinks",
                "rsync manual: extraneous destination hard links are not broken when content is unchanged",
            )
        return Classification(
            "unexpected_divergence",
            _finding_name(adapter, grade, "unexpected_divergence"),
            "rsync outcome not explained by its documented hard-link caveats",
        )

    if adapter.family == "tar":
        if adapter.variant == "overwrite":
            return Classification(
                "documented_limitation",
                "tar-overwrite-inplace",
                "GNU tar --overwrite writes over existing files without unlinking, affecting shared inodes",
            )
        return Classification(
            "unexpected_divergence",
            _finding_name(adapter, grade, "unexpected_divergence"),
            "GNU tar default extraction diverged from source contract",
        )

    return Classification(
        "unexpected_divergence",
        _finding_name(adapter, grade, "unexpected_divergence"),
        f"{adapter.family} outcome diverged from source contract",
    )
