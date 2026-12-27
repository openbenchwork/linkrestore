"""Materialize fixture trees and fingerprint them on disk."""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from .model import Fixture, TreeSpec


@dataclass(frozen=True)
class FileState:
    path: str
    dev: int
    ino: int
    nlink: int
    size: int
    mtime_ns: int
    sha256: str
    regular: bool = True

    @property
    def inode_key(self) -> tuple[int, int]:
        return (self.dev, self.ino)


@dataclass(frozen=True)
class TreeState:
    entries: dict[str, FileState]

    def groups(self) -> list[tuple[str, ...]]:
        """Groups of paths sharing a device/inode, sorted; singletons included."""
        by_inode: dict[tuple[int, int], list[str]] = {}
        for path, st in self.entries.items():
            by_inode.setdefault(st.inode_key, []).append(path)
        return sorted(tuple(sorted(members)) for members in by_inode.values())

    def nontrivial_groups(self) -> list[tuple[str, ...]]:
        return [group for group in self.groups() if len(group) > 1]

    def inode_group(self, path: str) -> tuple[str, ...]:
        st = self.entries[path]
        return tuple(sorted(p for p, other in self.entries.items() if other.inode_key == st.inode_key))

    def total_bytes(self) -> int:
        """Bytes occupied by regular-file inodes (hard links counted once)."""
        seen: set[tuple[int, int]] = set()
        total = 0
        for st in self.entries.values():
            if st.regular and st.inode_key not in seen:
                seen.add(st.inode_key)
                total += st.size
        return total


def materialize_tree(root: Path, tree: TreeSpec) -> None:
    """Create ``tree`` under ``root`` with real hard links and mtimes."""
    root.mkdir(parents=True, exist_ok=True)
    # Content files first so links can target them.
    for path in sorted(tree.files):
        spec = tree.files[path]
        if spec.link is not None:
            continue
        assert spec.content is not None and spec.mtime is not None
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(spec.content.render())
        ts = spec.mtime * 1_000_000_000
        os.utime(target, ns=(ts, ts))
    for path in sorted(tree.files):
        spec = tree.files[path]
        if spec.link is None:
            continue
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(root / spec.link, target)


def materialize_fixture(fixture: Fixture, src_root: Path, dest_root: Path) -> None:
    """Materialize source tree and destination pre-state into separate roots."""
    if dest_root.exists():
        raise FileExistsError(f"destination root already exists: {dest_root}")
    materialize_tree(src_root, fixture.source)
    materialize_tree(dest_root, fixture.destination)


def fingerprint_tree(root: Path) -> TreeState:
    """Fingerprint every non-directory entry under ``root``.

    The walk does not follow symlinks; non-regular entries are recorded with
    ``regular=False`` so grading can flag them instead of silently skipping.
    """
    entries: dict[str, FileState] = {}
    root = Path(root)
    if not root.exists():
        return TreeState(entries={})
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in sorted(filenames):
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            st = os.lstat(full)
            if stat.S_ISREG(st.st_mode):
                digest = hashlib.sha256()
                with open(full, "rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                entries[rel] = FileState(
                    path=rel,
                    dev=st.st_dev,
                    ino=st.st_ino,
                    nlink=st.st_nlink,
                    size=st.st_size,
                    mtime_ns=st.st_mtime_ns,
                    sha256=digest.hexdigest(),
                    regular=True,
                )
            else:
                entries[rel] = FileState(
                    path=rel,
                    dev=st.st_dev,
                    ino=st.st_ino,
                    nlink=st.st_nlink,
                    size=st.st_size,
                    mtime_ns=st.st_mtime_ns,
                    sha256="",
                    regular=False,
                )
    return TreeState(entries=entries)
