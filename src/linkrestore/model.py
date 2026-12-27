"""Declarative fixture language for source trees and populated destinations.

A fixture describes two trees using the same small language:

* a *source* tree (what a backup or synchronization source contains), and
* a *destination* tree (the pre-existing populated directory before restore).

Each tree is a mapping of relative POSIX file paths to either a deterministic
content recipe plus an integer-second mtime, or a hard link to another file in
the same tree.  Destination paths that do not exist in the source are listed in
``untouched`` and must survive a restore with identical bytes, mtime and inode.

The model is deliberately small: regular files, directories implied by paths,
hard links and mtimes.  Symlinks, ownership, ACLs, xattrs and sparse files are
out of scope.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = 1
MAX_MTIME = 2**31 - 1
MAX_FILE_SIZE = 64 * 1024 * 1024

_ID_RE = re.compile(r"^[a-z][a-z0-9_]*-\d{2}$")
_CATEGORY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_HEX_RE = re.compile(r"^[0-9a-f]*$")


class FixtureError(ValueError):
    """Raised when a fixture document is malformed or internally inconsistent."""


@dataclass(frozen=True)
class ContentSpec:
    """Deterministic byte content: SHAKE-256 stream optionally patched in place."""

    seed: int
    size: int
    patches: tuple[tuple[int, bytes], ...] = ()

    def render(self) -> bytes:
        if self.size < 0 or self.size > MAX_FILE_SIZE:
            raise FixtureError(f"file size {self.size} outside supported range")
        base = hashlib.shake_256(f"linkrestore-pattern-v1:{self.seed}".encode()).digest(self.size)
        if not self.patches:
            return base
        out = bytearray(base)
        for offset, data in self.patches:
            if offset < 0 or offset + len(data) > self.size:
                raise FixtureError(
                    f"patch at offset {offset} ({len(data)} bytes) exceeds file size {self.size}"
                )
            out[offset : offset + len(data)] = data
        return bytes(out)

    def hexdigest(self) -> str:
        return hashlib.sha256(self.render()).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        doc: dict[str, Any] = {"seed": self.seed, "size": self.size}
        if self.patches:
            doc["patches"] = [{"offset": offset, "hex": data.hex()} for offset, data in self.patches]
        return doc

    @staticmethod
    def from_dict(doc: Any) -> ContentSpec:
        if not isinstance(doc, dict):
            raise FixtureError("content must be an object")
        extra = set(doc) - {"seed", "size", "patches"}
        if extra:
            raise FixtureError(f"unknown content fields: {sorted(extra)}")
        seed = doc.get("seed")
        size = doc.get("size")
        if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
            raise FixtureError("content.seed must be a non-negative integer")
        if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= MAX_FILE_SIZE:
            raise FixtureError(f"content.size must be an integer between 0 and {MAX_FILE_SIZE}")
        raw_patches = doc.get("patches", [])
        if not isinstance(raw_patches, list):
            raise FixtureError("content.patches must be a list")
        patches: list[tuple[int, bytes]] = []
        spans: list[tuple[int, int]] = []
        for item in raw_patches:
            if not isinstance(item, dict) or set(item) != {"offset", "hex"}:
                raise FixtureError("each patch must have exactly 'offset' and 'hex'")
            offset = item["offset"]
            hex_data = item["hex"]
            if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
                raise FixtureError("patch.offset must be a non-negative integer")
            if (
                not isinstance(hex_data, str)
                or len(hex_data) == 0
                or len(hex_data) % 2
                or not _HEX_RE.match(hex_data)
            ):
                raise FixtureError("patch.hex must be a non-empty even-length lowercase hex string")
            data = bytes.fromhex(hex_data)
            if offset + len(data) > size:
                raise FixtureError("patch extends past end of file")
            span = (offset, offset + len(data))
            for start, end in spans:
                if offset < end and start < span[1]:
                    raise FixtureError(f"overlapping patches at offsets {offset} and {start}")
            spans.append(span)
            patches.append((offset, data))
        patches.sort(key=lambda pair: pair[0])
        return ContentSpec(seed=seed, size=size, patches=tuple(patches))


@dataclass(frozen=True)
class FileSpec:
    """Either a regular file with content and mtime, or a hard link to a file."""

    content: ContentSpec | None = None
    mtime: int | None = None
    link: str | None = None

    def to_dict(self) -> dict[str, Any]:
        if self.link is not None:
            return {"link": self.link}
        assert self.content is not None and self.mtime is not None
        return {"content": self.content.to_dict(), "mtime": self.mtime}

    @staticmethod
    def from_dict(doc: Any) -> FileSpec:
        if not isinstance(doc, dict):
            raise FixtureError("file entry must be an object")
        if set(doc) == {"link"}:
            target = doc["link"]
            if not isinstance(target, str):
                raise FixtureError("link target must be a string")
            return FileSpec(link=target)
        if set(doc) == {"content", "mtime"}:
            mtime = doc["mtime"]
            if isinstance(mtime, bool) or not isinstance(mtime, int) or not 0 <= mtime <= MAX_MTIME:
                raise FixtureError(f"mtime must be an integer between 0 and {MAX_MTIME}")
            return FileSpec(content=ContentSpec.from_dict(doc["content"]), mtime=mtime)
        raise FixtureError("file entry must be {'link': path} or {'content': ..., 'mtime': int}")


def validate_rel_path(path: Any) -> str:
    """Validate a relative POSIX path used as a tree key or link target."""
    if not isinstance(path, str) or not path:
        raise FixtureError("path must be a non-empty string")
    if len(path) > 240:
        raise FixtureError(f"path too long: {path!r}")
    if path.startswith("/") or path.endswith("/") or "\\" in path or "\x00" in path:
        raise FixtureError(f"path must be a relative POSIX path without trailing slash: {path!r}")
    parts = path.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise FixtureError(f"invalid path component in {path!r}")
    return path


@dataclass(frozen=True)
class TreeSpec:
    files: dict[str, FileSpec] = field(default_factory=dict)

    def validate(self, label: str) -> None:
        for path in self.files:
            validate_rel_path(path)
        prefixes: set[str] = set()
        for path in self.files:
            parts = path.split("/")
            for i in range(1, len(parts)):
                prefixes.add("/".join(parts[:i]))
        for path in self.files:
            if path in prefixes:
                raise FixtureError(f"{label}: path {path!r} is both a file and a parent directory")
            spec = self.files[path]
            if spec.link is not None:
                validate_rel_path(spec.link)
                if spec.link == path:
                    raise FixtureError(f"{label}: {path!r} links to itself")
                if spec.link not in self.files:
                    raise FixtureError(f"{label}: {path!r} links to missing target {spec.link!r}")
                target = self.files[spec.link]
                if target.link is not None:
                    raise FixtureError(f"{label}: link chains are not supported ({path!r} -> {spec.link!r})")
            else:
                if spec.content is None or spec.mtime is None:
                    raise FixtureError(f"{label}: file {path!r} needs content and mtime")
                # Render once so invalid patches are rejected up front.
                spec.content.render()

    def canonical_path(self, path: str) -> str:
        """Return the path holding the inode's content and mtime."""
        spec = self.files[path]
        return spec.link if spec.link is not None else path

    def effective_content(self, path: str) -> ContentSpec:
        spec = self.files[self.canonical_path(path)]
        assert spec.content is not None
        return spec.content

    def effective_mtime(self, path: str) -> int:
        spec = self.files[self.canonical_path(path)]
        assert spec.mtime is not None
        return spec.mtime

    def link_groups(self) -> list[tuple[str, ...]]:
        """Hard-link groups (content file plus its direct links), sorted."""
        groups: list[tuple[str, ...]] = []
        for path, spec in self.files.items():
            if spec.link is None:
                members = [path] + sorted(p for p, s in self.files.items() if s.link == path)
                if len(members) > 1:
                    groups.append(tuple(sorted(members)))
        groups.sort()
        return groups

    def topology(self) -> dict[str, tuple[str, ...]]:
        """Partition every path into its inode-sharing group."""
        result: dict[str, tuple[str, ...]] = {}
        for group in self.link_groups():
            for member in group:
                result[member] = group
        for path in self.files:
            if path not in result:
                result[path] = (path,)
        return result

    def total_content_bytes(self) -> int:
        """Sum of on-disk bytes for files that hold content (links are free)."""
        return sum(
            spec.content.size
            for spec in self.files.values()
            if spec.content is not None and spec.link is None
        )

    def to_dict(self) -> dict[str, Any]:
        return {"files": {path: self.files[path].to_dict() for path in sorted(self.files)}}

    @staticmethod
    def from_dict(doc: Any) -> TreeSpec:
        if not isinstance(doc, dict) or set(doc) != {"files"}:
            raise FixtureError("tree must be an object with exactly a 'files' key")
        files = doc["files"]
        if not isinstance(files, dict):
            raise FixtureError("tree.files must be an object")
        return TreeSpec(files={path: FileSpec.from_dict(spec) for path, spec in files.items()})


@dataclass(frozen=True)
class Fixture:
    id: str
    category: str
    description: str
    seed: int
    source: TreeSpec
    destination: TreeSpec
    untouched: tuple[str, ...] = ()

    def validate(self) -> None:
        if not _ID_RE.match(self.id) or not self.category or not self.id.startswith(self.category + "-"):
            raise FixtureError(f"fixture id {self.id!r} must match '<category>-NN'")
        if not _CATEGORY_RE.match(self.category):
            raise FixtureError(f"invalid category {self.category!r}")
        if not self.description:
            raise FixtureError("description must not be empty")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int) or self.seed < 0:
            raise FixtureError("seed must be a non-negative integer")
        if not self.source.files:
            raise FixtureError("source tree must not be empty")
        self.source.validate("source")
        self.destination.validate("destination")
        untouched = list(self.untouched)
        if len(set(untouched)) != len(untouched):
            raise FixtureError("untouched paths must be unique")
        extras = set(self.destination.files) - set(self.source.files)
        if set(untouched) != extras:
            raise FixtureError(
                "untouched must list exactly the destination paths absent from source; "
                f"missing={sorted(extras - set(untouched))}, extra={sorted(set(untouched) - extras)}"
            )
        for path in untouched:
            validate_rel_path(path)
        # An untouched path cannot be hard-linked to a source path only via
        # validation issues elsewhere; sharing an inode with a source path is
        # an intentional and important test case.

    @property
    def source_link_groups(self) -> list[tuple[str, ...]]:
        return self.source.link_groups()

    @property
    def destination_link_groups(self) -> list[tuple[str, ...]]:
        return self.destination.link_groups()

    def shared_paths(self) -> list[str]:
        return sorted(set(self.source.files) & set(self.destination.files))

    def estimate_scratch_bytes(self) -> int:
        # Source + destination content, doubled for tool working copies
        # (repository/cache or archive + restored tree).
        return 2 * (self.source.total_content_bytes() + self.destination.total_content_bytes()) + 256 * 1024

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "id": self.id,
            "category": self.category,
            "description": self.description,
            "seed": self.seed,
            "source": self.source.to_dict(),
            "destination": self.destination.to_dict(),
            "untouched": list(self.untouched),
        }

    def to_json(self) -> str:
        return _dumps(self.to_dict())

    @staticmethod
    def from_dict(doc: Any) -> Fixture:
        if not isinstance(doc, dict):
            raise FixtureError("fixture must be an object")
        required = {
            "schema_version",
            "id",
            "category",
            "description",
            "seed",
            "source",
            "destination",
            "untouched",
        }
        extra = set(doc) - required
        if extra:
            raise FixtureError(f"unknown fixture fields: {sorted(extra)}")
        if set(doc) != required:
            raise FixtureError(f"fixture missing fields: {sorted(required - set(doc))}")
        if doc["schema_version"] != SCHEMA_VERSION:
            raise FixtureError(f"unsupported schema_version {doc['schema_version']!r}")
        untouched = doc["untouched"]
        if not isinstance(untouched, list) or not all(isinstance(p, str) for p in untouched):
            raise FixtureError("untouched must be a list of paths")
        fixture = Fixture(
            id=doc["id"],
            category=doc["category"],
            description=doc["description"],
            seed=doc["seed"],
            source=TreeSpec.from_dict(doc["source"]),
            destination=TreeSpec.from_dict(doc["destination"]),
            untouched=tuple(untouched),
        )
        fixture.validate()
        return fixture


def _dumps(obj: Any) -> str:
    import json

    return json.dumps(obj, indent=2, sort_keys=True) + "\n"


def dump_corpus_document(fixtures: list[Fixture], *, corpus_seed: int) -> str:
    doc = {
        "schema_version": SCHEMA_VERSION,
        "corpus_seed": corpus_seed,
        "count": len(fixtures),
        "fixtures": [f.to_dict() for f in fixtures],
    }
    return _dumps(doc)


def parse_corpus_document(text: str) -> list[Fixture]:
    import json

    doc = json.loads(text)
    if not isinstance(doc, dict):
        raise FixtureError("corpus must be a JSON object")
    if doc.get("schema_version") != SCHEMA_VERSION:
        raise FixtureError(f"unsupported corpus schema_version {doc.get('schema_version')!r}")
    raw = doc.get("fixtures")
    if not isinstance(raw, list):
        raise FixtureError("corpus.fixtures must be a list")
    fixtures = [Fixture.from_dict(item) for item in raw]
    if doc.get("count") != len(fixtures):
        raise FixtureError("corpus count does not match number of fixtures")
    ids = [f.id for f in fixtures]
    if len(set(ids)) != len(ids):
        raise FixtureError("fixture ids must be unique")
    return fixtures


def load_corpus(path: str) -> list[Fixture]:
    from pathlib import Path

    return parse_corpus_document(Path(path).read_text(encoding="utf-8"))
