from __future__ import annotations

import dataclasses
import os

from support import ln, make_fixture, reg

from linkrestore.adapters import build_adapters
from linkrestore.classify import classify_grade, worst_status
from linkrestore.grade import (
    Grade,
    Violation,
    changed_paths,
    grade_restore,
    is_zero_fill_content_mismatch,
)
from linkrestore.materialize import TreeState, fingerprint_tree, materialize_fixture, materialize_tree
from linkrestore.model import TreeSpec

BASE = 1_700_000_000


def _ideal_restore(fixture, src_root, dst_root):
    for path in fixture.source.files:
        target = dst_root / path
        if target.exists() or target.is_symlink():
            target.unlink()
    for path in sorted(fixture.source.files):
        target = dst_root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(src_root / path, target)


def test_grade_passes_after_ideal_restore(tmp_path):
    fixture = make_fixture(
        fixture_id="split_links-98",
        source={
            "a.bin": reg(1, 128, BASE + 10),
            "b.bin": reg(2, 256, BASE + 11),
            "c.bin": ln("a.bin"),
        },
        destination={
            "a.bin": reg(9, 64, BASE),
            "b.bin": ln("a.bin"),
            "c.bin": ln("a.bin"),
            "keep/extra.txt": reg(5, 40, BASE + 3),
        },
    )
    src, dst = tmp_path / "src", tmp_path / "dst"
    materialize_fixture(fixture, src, dst)
    source_state = fingerprint_tree(src)
    dest_pre = fingerprint_tree(dst)
    _ideal_restore(fixture, src, dst)
    post = fingerprint_tree(dst)
    grade = grade_restore(fixture, source_state, dest_pre, post, dst)
    assert grade.ok, [v.to_text() for v in grade.violations]
    assert grade.observations["extra_link_retained"] is False
    assert grade.observations["stale_extra_links"] == []
    assert grade.observations["untouched_checked"] == 1
    assert changed_paths(dest_pre, post, fixture)  # sanity: state really changed


def test_grade_detects_wrong_content_mtime_and_link_split(tmp_path):
    # Source expects a.bin and b.bin to share an inode; destination holds two
    # independent old files, so a no-op restore leaves them split.
    fixture = make_fixture(
        fixture_id="merge_links-97",
        source={"a.bin": reg(1, 64, BASE + 20), "b.bin": ln("a.bin")},
        destination={"a.bin": reg(9, 64, BASE), "b.bin": reg(10, 64, BASE + 1), "keep": reg(11, 8, BASE)},
    )
    src, dst = tmp_path / "src", tmp_path / "dst"
    materialize_fixture(fixture, src, dst)
    source_state = fingerprint_tree(src)
    dest_pre = fingerprint_tree(dst)
    # "Restore" does nothing: destination keeps its old independent files.
    post = fingerprint_tree(dst)
    grade = grade_restore(fixture, source_state, dest_pre, post, dst)
    types = {v.type for v in grade.violations}
    assert "content_mismatch" in types
    assert "source_mtime_mismatch" in types
    assert "source_link_split" in types
    assert "untouched_mtime_changed" not in types
    assert "untouched_content_changed" not in types


def test_grade_detects_untouched_changes_after_inplace_overwrite(tmp_path):
    fixture = make_fixture(
        fixture_id="untouched_extras-97",
        source={"data.bin": reg(77, 4096, BASE + 30, [(2048, b"NEWDATA")])},
        destination={"data.bin": reg(77, 4096, BASE), "keep.bin": ln("data.bin")},
    )
    src, dst = tmp_path / "src", tmp_path / "dst"
    materialize_fixture(fixture, src, dst)
    source_state = fingerprint_tree(src)
    dest_pre = fingerprint_tree(dst)
    # Buggy in-place restore overwrites bytes through the shared inode.
    expected = fixture.source.files["data.bin"].content.render()
    data_path = dst / "data.bin"
    with open(data_path, "r+b") as handle:
        handle.write(expected)
    os.utime(data_path, ns=((BASE + 30) * 10**9, (BASE + 30) * 10**9))
    post = fingerprint_tree(dst)
    grade = grade_restore(fixture, source_state, dest_pre, post, dst)
    types = {v.type for v in grade.violations}
    assert "content_mismatch" not in types
    assert {"untouched_content_changed", "untouched_mtime_changed"} <= types
    assert grade.observations["stale_extra_links"] == [{"source": "data.bin", "extra": "keep.bin"}]
    # The source path itself matches: untouched corruption is the only damage.
    assert not any(v.path == "data.bin" for v in grade.violations)


def test_zero_fill_signature_detection(tmp_path):
    fixture = make_fixture(
        fixture_id="partial_change-97",
        source={"data.bin": reg(123, 8192, BASE + 40, [(4096, b"CHANGED")])},
        destination={"data.bin": reg(123, 8192, BASE), "keep.bin": ln("data.bin")},
    )
    src, dst = tmp_path / "src", tmp_path / "dst"
    materialize_fixture(fixture, src, dst)
    source_state = fingerprint_tree(src)
    dest_pre = fingerprint_tree(dst)
    expected = bytearray(fixture.source.files["data.bin"].content.render())
    zeroed_positions = [i for i in range(0, 4096) if expected[i] != 0][:512]
    actual = bytearray(expected)
    for i in zeroed_positions:
        actual[i] = 0
    (dst / "data.bin").unlink()  # restic recreates the file, breaking the extra link
    (dst / "data.bin").write_bytes(bytes(actual))
    ts = (BASE + 40) * 10**9
    os.utime(dst / "data.bin", ns=(ts, ts))
    post = fingerprint_tree(dst)
    grade = grade_restore(fixture, source_state, dest_pre, post, dst)
    mismatches = [v for v in grade.violations if v.type == "content_mismatch"]
    assert len(mismatches) == 1
    violation = mismatches[0]
    assert violation.extra["size_equal"] is True
    assert violation.extra["pre_shared_inode"] is True
    assert violation.extra["pre_nlink"] == 2
    assert violation.extra["zeroed_bytes"] == len(zeroed_positions)
    assert is_zero_fill_content_mismatch(violation)
    assert grade.observations["extra_link_retained"] is False
    assert not any(v.type.startswith("untouched_") for v in grade.violations)


def test_zero_fill_signature_requires_shared_pre_inode(tmp_path):
    fixture = make_fixture(
        fixture_id="partial_change-96",
        source={"data.bin": reg(123, 4096, BASE + 40, [(2048, b"CHANGED")])},
        destination={"data.bin": reg(123, 4096, BASE), "keep.bin": reg(9, 100, BASE)},
    )
    src, dst = tmp_path / "src", tmp_path / "dst"
    materialize_fixture(fixture, src, dst)
    source_state = fingerprint_tree(src)
    dest_pre = fingerprint_tree(dst)
    expected = bytearray(fixture.source.files["data.bin"].content.render())
    actual = bytearray(expected)
    for i in range(100):
        if expected[i] != 0:
            actual[i] = 0
    (dst / "data.bin").write_bytes(bytes(actual))
    os.utime(dst / "data.bin", ns=((BASE + 40) * 10**9, (BASE + 40) * 10**9))
    grade = grade_restore(fixture, source_state, dest_pre, fingerprint_tree(dst), dst)
    mismatch = next(v for v in grade.violations if v.type == "content_mismatch")
    assert mismatch.extra["zeroed_bytes"] > 0
    assert mismatch.extra["pre_shared_inode"] is False
    assert not is_zero_fill_content_mismatch(mismatch)


def _materialized_states(fixture, tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    materialize_fixture(fixture, src, dst)
    return fingerprint_tree(src), fingerprint_tree(dst)


def test_classify_restic_22085_only_for_affected_version_and_signature(tmp_path):
    fixture = make_fixture(
        fixture_id="partial_change-95",
        source={"data.bin": reg(1, 100, BASE)},
        destination={"data.bin": reg(1, 100, BASE)},
    )
    materialize_tree(tmp_path / "src", TreeSpec(files=fixture.source.files))
    materialize_tree(tmp_path / "dst", TreeSpec(files=fixture.destination.files))
    source_state = fingerprint_tree(tmp_path / "src")
    dest_pre = fingerprint_tree(tmp_path / "dst")
    violation = Violation(
        "content_mismatch",
        "data.bin",
        "zero filler",
        {"size_equal": True, "zeroed_bytes": 100, "pre_shared_inode": True, "pre_nlink": 2},
    )
    grade = Grade([violation], {})
    adapters = {a.name: a for a in build_adapters()}
    old = adapters["restic-0.19.1-if-changed"]
    new = adapters["restic-0.20.0-if-changed"]
    assert classify_grade(old, fixture, source_state, dest_pre, grade).status == "known_issue_22085"
    assert classify_grade(new, fixture, source_state, dest_pre, grade).status == "unexpected_divergence"
    mixed = Grade([violation, Violation("source_mtime_mismatch", "data.bin")], {})
    assert classify_grade(old, fixture, source_state, dest_pre, mixed).status == "unexpected_divergence"
    assert classify_grade(old, fixture, source_state, dest_pre, Grade([], {})).status == "pass"


def test_classify_rsync_documented_vs_unexpected_topology(tmp_path):
    fixture = make_fixture(
        fixture_id="unchanged_topology-95",
        source={"a": reg(5, 200, BASE), "b": reg(5, 200, BASE)},
        destination={"a": reg(5, 200, BASE), "b": ln("a")},
    )
    src, dst = tmp_path / "src", tmp_path / "dst"
    materialize_fixture(fixture, src, dst)
    source_state = fingerprint_tree(src)
    dest_pre = fingerprint_tree(dst)
    post = fingerprint_tree(dst)  # unchanged merged destination
    grade = grade_restore(fixture, source_state, dest_pre, post, dst)
    assert [v.type for v in grade.violations] == ["source_link_merged"]
    adapters = {a.name: a for a in build_adapters()}
    rsync = classify_grade(adapters["rsync-hardlinks"], fixture, source_state, dest_pre, grade)
    assert rsync.status == "documented_limitation"
    assert rsync.finding == "rsync-documented-extraneous-hardlinks"
    restic = classify_grade(adapters["restic-0.20.0-if-changed"], fixture, source_state, dest_pre, grade)
    assert restic.status == "unexpected_divergence"
    assert restic.finding == "restic-unchanged-hardlink-topology"
    assert (
        classify_grade(adapters["tar-default"], fixture, source_state, dest_pre, grade).status
        == "unexpected_divergence"
    )
    assert (
        classify_grade(adapters["cp-archive"], fixture, source_state, dest_pre, grade).status
        == "unexpected_divergence"
    )
    assert (
        classify_grade(adapters["rsync-hardlinks-inplace"], fixture, source_state, dest_pre, grade).status
        == "documented_limitation"
    )
    assert (
        classify_grade(adapters["tar-overwrite"], fixture, source_state, dest_pre, grade).status
        == "documented_limitation"
    )
    # If source content differed from the pre-existing destination, rsync's
    # normal update path would break the link, so this is not documented.
    changed_state = dict(source_state.entries)
    changed_state["a"] = dataclasses.replace(changed_state["a"], sha256="f" * 64)
    changed_source = TreeState(entries=changed_state)
    unexpected = classify_grade(adapters["rsync-hardlinks"], fixture, changed_source, dest_pre, grade)
    assert unexpected.status == "unexpected_divergence"


def test_classify_extra_link_metadata_and_priority():
    adapters = {a.name: a for a in build_adapters()}
    fixture = make_fixture(
        fixture_id="unchanged_timestamps-95",
        source={"data": reg(1, 10, 2)},
        destination={"data": reg(1, 10, 1), "keep": ln("data")},
    )
    empty = TreeState(entries={})
    grade = Grade(
        [Violation("untouched_mtime_changed", "keep", "mtime")],
        {"stale_extra_links": [{"source": "data", "extra": "keep"}]},
    )
    result = classify_grade(adapters["restic-0.20.0-if-changed"], fixture, empty, empty, grade)
    assert result.status == "unsupported_semantics"
    assert result.finding == "restic-extra-link-metadata-propagation"
    no_link = Grade([Violation("untouched_mtime_changed", "keep", "mtime")], {"stale_extra_links": []})
    assert (
        classify_grade(adapters["restic-0.20.0-if-changed"], fixture, empty, empty, no_link).status
        == "unexpected_divergence"
    )
    assert worst_status("pass", "documented_limitation") == "documented_limitation"
    assert worst_status("known_issue_22085", "unexpected_divergence") == "unexpected_divergence"
    assert worst_status("pass", "pass") == "pass"
