"""Bounded minimizer and standalone shell-reproduction emitter.

The minimizer greedily removes paths and shrinks file sizes while a caller
supplied predicate over the real adapter result keeps holding.  Every candidate
is executed with the real tool adapter through ``runner.run_case``; nothing is
simulated.  The evaluation budget is explicit and deterministic.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from .adapters import AdapterSpec, AdapterTools
from .model import ContentSpec, FileSpec, Fixture, FixtureError
from .runner import ScratchManager, run_case

Predicate = Callable[[dict[str, Any]], bool]


@dataclass(frozen=True)
class MinimizeResult:
    fixture: Fixture
    evaluations: int
    initial_metric: int
    final_metric: int
    accepted: tuple[dict[str, Any], ...]
    exhausted_budget: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixture": self.fixture.to_dict(),
            "evaluations": self.evaluations,
            "initial_metric": self.initial_metric,
            "final_metric": self.final_metric,
            "accepted": list(self.accepted),
            "exhausted_budget": self.exhausted_budget,
        }


def fixture_metric(fixture: Fixture) -> int:
    """Smaller is simpler: content bytes plus a per-path overhead."""
    return (
        fixture.source.total_content_bytes()
        + fixture.destination.total_content_bytes()
        + 1024 * (len(fixture.source.files) + len(fixture.destination.files))
    )


def clone_fixture(fixture: Fixture) -> Fixture:
    return Fixture.from_dict(json.loads(json.dumps(fixture.to_dict())))


def _rebuild(fixture: Fixture, src_files: dict[str, FileSpec], dst_files: dict[str, FileSpec]) -> Fixture:
    src = type(fixture.source)(files=src_files)
    dst = type(fixture.destination)(files=dst_files)
    candidate = Fixture(
        id=fixture.id,
        category=fixture.category,
        description=fixture.description,
        seed=fixture.seed,
        source=src,
        destination=dst,
        untouched=tuple(sorted(set(dst_files) - set(src_files))),
    )
    candidate.validate()
    return candidate


def _remove_dest_entry(dst_files: dict[str, FileSpec], path: str) -> dict[str, FileSpec]:
    """Remove a destination path, promoting one hard-link referrer if needed."""
    files = dict(dst_files)
    target = files[path]
    referrers = sorted(p for p, spec in files.items() if spec.link == path)
    if referrers:
        if target.link is not None:
            raise FixtureError("link chains are not supported")
        promoted = referrers[0]
        files[promoted] = FileSpec(content=target.content, mtime=target.mtime)
        for other in referrers[1:]:
            files[other] = FileSpec(link=promoted)
    del files[path]
    return files


def _remove_path_candidates(fixture: Fixture) -> Iterator[tuple[str, Fixture]]:
    src_files = dict(fixture.source.files)
    dst_files = dict(fixture.destination.files)
    # Untouched destination paths.
    for path in sorted(fixture.untouched):
        new_dst = _remove_dest_entry(dst_files, path)
        try:
            yield f"remove untouched {path}", _rebuild(fixture, src_files, new_dst)
        except FixtureError:
            continue
    # Source paths (source-only and shared).
    for path in sorted(src_files):
        spec = src_files[path]
        if spec.link is None and any(other.link == path for other in src_files.values()):
            continue  # keep link targets in source
        new_src = dict(src_files)
        del new_src[path]
        new_dst = dict(dst_files)
        if path in new_dst:
            try:
                new_dst = _remove_dest_entry(new_dst, path)
            except FixtureError:
                continue
        # If removing this source path leaves destination links dangling to
        # it, those referrers would be promoted by _remove_dest_entry only for
        # the removed path itself; skip unsafe cases.
        try:
            yield f"remove source path {path}", _rebuild(fixture, new_src, new_dst)
        except FixtureError:
            continue


def _resize_content(spec: ContentSpec, new_size: int) -> ContentSpec | None:
    if new_size >= spec.size or new_size < 1:
        return None
    patches: list[tuple[int, bytes]] = []
    spans: list[tuple[int, int]] = []
    for offset, data in spec.patches:
        if len(data) > new_size:
            return None
        # Keep the patch's relative position in the file.
        scaled = int(offset * new_size / spec.size) if spec.size else 0
        scaled = max(0, min(scaled, new_size - len(data)))
        span = (scaled, scaled + len(data))
        for start, end in spans:
            if scaled < end and start < span[1]:
                return None
        spans.append(span)
        patches.append((scaled, data))
    patches.sort(key=lambda pair: pair[0])
    return ContentSpec(seed=spec.seed, size=new_size, patches=tuple(patches))


def _shrink_candidates(fixture: Fixture) -> Iterator[tuple[str, Fixture]]:
    src_files = dict(fixture.source.files)
    dst_files = dict(fixture.destination.files)
    handled_dest: set[str] = set()
    for path in sorted(src_files):
        spec = src_files[path]
        if spec.content is None:
            continue
        size = spec.content.size
        if size <= 4096:
            continue
        targets: list[int] = []
        half = max(4096, (size // 2 // 4096) * 4096)
        quarter = max(4096, (size // 4 // 4096) * 4096)
        for target in (half, quarter):
            if 0 < target < size and target not in targets:
                targets.append(target)
        dst_spec = dst_files.get(path)
        paired = (
            dst_spec is not None
            and dst_spec.content is not None
            and dst_spec.content.seed == spec.content.seed
        )
        if paired:
            handled_dest.add(path)
        for target in targets:
            new_src = dict(src_files)
            new_src[path] = FileSpec(content=_resize_content(spec.content, target), mtime=spec.mtime)
            if new_src[path].content is None:
                continue
            new_dst = dict(dst_files)
            if paired:
                assert dst_spec is not None and dst_spec.content is not None
                resized_dst = _resize_content(dst_spec.content, target)
                if resized_dst is None:
                    continue
                new_dst[path] = FileSpec(content=resized_dst, mtime=dst_spec.mtime)
            try:
                yield f"shrink {path} from {size} to {target}", _rebuild(fixture, new_src, new_dst)
            except FixtureError:
                continue
    for path in sorted(dst_files):
        if path in handled_dest:
            continue
        spec = dst_files[path]
        if spec.content is None or spec.content.size <= 4096:
            continue
        size = spec.content.size
        target = max(4096, (size // 2 // 4096) * 4096)
        if target >= size:
            continue
        resized = _resize_content(spec.content, target)
        if resized is None:
            continue
        new_dst = dict(dst_files)
        new_dst[path] = FileSpec(content=resized, mtime=spec.mtime)
        try:
            yield f"shrink dest {path} from {size} to {target}", _rebuild(fixture, src_files, new_dst)
        except FixtureError:
            continue


def candidates(fixture: Fixture) -> Iterator[tuple[str, Fixture]]:
    yield from _remove_path_candidates(fixture)
    yield from _shrink_candidates(fixture)


def minimize_fixture(
    fixture: Fixture,
    adapter: AdapterSpec,
    tools: AdapterTools,
    scratch: ScratchManager,
    predicate: Predicate,
    *,
    max_evals: int = 12,
    timeout: float = 120.0,
    tool_version: str = "",
) -> MinimizeResult:
    """Greedy deterministic minimization with a bounded number of real runs."""
    current = clone_fixture(fixture)
    initial_metric = fixture_metric(current)
    evaluations = 0
    accepted: list[dict[str, Any]] = []
    exhausted = False
    while True:
        improved = False
        for label, candidate in candidates(current):
            if evaluations >= max_evals:
                exhausted = True
                break
            if fixture_metric(candidate) >= fixture_metric(current):
                continue
            evaluations += 1
            result = run_case(
                candidate,
                adapter,
                tools,
                scratch,
                tool_version=tool_version,
                timeout=timeout,
                case_name=f"minimize--{adapter.name}--{candidate.id}",
            )
            if predicate(result):
                current = candidate
                accepted.append(
                    {"candidate": label, "metric": fixture_metric(current), "evaluation": evaluations}
                )
                improved = True
                break
        if not improved or exhausted:
            if evaluations >= max_evals and not improved:
                exhausted = True
            break
    return MinimizeResult(
        fixture=current,
        evaluations=evaluations,
        initial_metric=initial_metric,
        final_metric=fixture_metric(current),
        accepted=tuple(accepted),
        exhausted_budget=exhausted,
    )


_MATERIALIZER = r"""
import hashlib, json, os, sys
from pathlib import Path
work = Path(sys.argv[1])
fixture = json.loads(@@FIXTURE_JSON@@)
def render(c):
    data = hashlib.shake_256(("linkrestore-pattern-v1:%d" % c["seed"]).encode()).digest(c["size"])
    if c.get("patches"):
        buf = bytearray(data)
        for p in c["patches"]:
            off = int(p["offset"]); raw = bytes.fromhex(p["hex"])
            buf[off:off+len(raw)] = raw
        data = bytes(buf)
    return data
def materialize(root, tree):
    root.mkdir(parents=True, exist_ok=True)
    for rel in sorted(tree["files"]):
        spec = tree["files"][rel]
        if "link" in spec:
            continue
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(render(spec["content"]))
        ts = spec["mtime"] * 1000000000
        os.utime(target, ns=(ts, ts))
    for rel in sorted(tree["files"]):
        spec = tree["files"][rel]
        if "link" not in spec:
            continue
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(root / spec["link"], target)
def fingerprint(root):
    out = {}
    for dirpath, _, names in os.walk(root):
        for name in sorted(names):
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            st = os.lstat(full)
            digest = hashlib.sha256(full.read_bytes()).hexdigest() if os.path.isfile(full) and not os.path.islink(full) else ""
            out[rel] = {"ino": st.st_ino, "dev": st.st_dev, "nlink": st.st_nlink, "size": st.st_size,
                        "mtime_ns": st.st_mtime_ns, "sha256": digest}
    return out
run = work / "run"
(run / "work").mkdir(parents=True, exist_ok=True)
src = run / "src"
dest = run / @@DEST_REL@@
materialize(src, fixture["source"])
materialize(dest, fixture["destination"])
(work / "pre.json").write_text(json.dumps(fingerprint(dest)))
"""

_VERIFIER = r"""
import hashlib, json, os, sys
from pathlib import Path
work = Path(sys.argv[1])
fixture = json.loads(@@FIXTURE_JSON@@)
adapter_family = @@FAMILY@@
def render(c):
    data = hashlib.shake_256(("linkrestore-pattern-v1:%d" % c["seed"]).encode()).digest(c["size"])
    if c.get("patches"):
        buf = bytearray(data)
        for p in c["patches"]:
            off = int(p["offset"]); raw = bytes.fromhex(p["hex"])
            buf[off:off+len(raw)] = raw
        data = bytes(buf)
    return data
def fingerprint(root):
    out = {}
    for dirpath, _, names in os.walk(root):
        for name in sorted(names):
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            st = os.lstat(full)
            digest = hashlib.sha256(full.read_bytes()).hexdigest() if os.path.isfile(full) and not os.path.islink(full) else ""
            out[rel] = {"ino": st.st_ino, "dev": st.st_dev, "nlink": st.st_nlink, "size": st.st_size,
                        "mtime_ns": st.st_mtime_ns, "sha256": digest, "bytes": full.read_bytes() if os.path.isfile(full) and not os.path.islink(full) else b""}
    return out
run = work / "run"
root = run / @@DEST_REL@@
pre = json.loads((work / "pre.json").read_text())
post = fingerprint(root)
src = fixture["source"]["files"]
violations = []
zero_fill = False
for rel, spec in sorted(src.items()):
    canon = spec.get("link", rel)
    cspec = src[canon]["content"]
    expected_bytes = render(cspec)
    if rel not in post:
        violations.append("missing_path " + rel); continue
    act = post[rel]
    if act["size"] != len(expected_bytes) or act["sha256"] != hashlib.sha256(expected_bytes).hexdigest():
        violations.append("content_mismatch " + rel)
        if act["size"] == len(expected_bytes) and pre.get(rel, {}).get("nlink", 0) > 1:
            z = sum(1 for e, a in zip(expected_bytes, act["bytes"]) if e != 0 and a == 0)
            if z > 0:
                zero_fill = True
                violations.append("zero_fill %s %d" % (rel, z))
    if act["mtime_ns"] != src[canon]["mtime"] * 1000000000:
        violations.append("source_mtime_mismatch " + rel)
groups = {}
for rel, spec in src.items():
    groups.setdefault(spec.get("link", rel), []).append(rel)
for canon, members in sorted(groups.items()):
    inodes = {post[m]["ino"] for m in members if m in post}
    if len(members) > 1 and len(inodes) > 1:
        violations.append("source_link_split " + ",".join(sorted(members)))
by_inode = {}
for rel in sorted(src):
    if rel in post:
        by_inode.setdefault(post[rel]["ino"], []).append(rel)
for ino, members in sorted(by_inode.items()):
    if len(members) > 1 and len({src[m].get("link", m) for m in members}) > 1:
        violations.append("source_link_merged " + ",".join(sorted(members)))
for rel in fixture["untouched"]:
    before = pre.get(rel)
    after = post.get(rel)
    if before is None or after is None:
        violations.append("untouched_missing " + rel); continue
    if before["sha256"] != after["sha256"] or before["size"] != after["size"]:
        violations.append("untouched_content_changed " + rel)
    if before["ino"] != after["ino"]:
        violations.append("untouched_inode_changed " + rel)
    if before["mtime_ns"] != after["mtime_ns"]:
        violations.append("untouched_mtime_changed " + rel)
condition = @@CONDITION@@
if condition == "content_mismatch_zero_fill":
    met = zero_fill
elif condition == "source_link_merged":
    met = any(v.startswith("source_link_merged") for v in violations)
elif condition == "untouched_mtime_changed":
    met = any(v.startswith("untouched_mtime_changed") for v in violations)
elif condition == "untouched_content_changed":
    met = any(v.startswith("untouched_content_changed") for v in violations)
else:
    met = bool(violations)
print("violations: " + ("; ".join(violations) if violations else "none"))
if met:
    print("REPRODUCED: condition %s observed" % condition)
    sys.exit(0)
print("NOT REPRODUCED: condition %s not observed" % condition)
sys.exit(1)
"""

COMMANDS = {
    ("restic", "if-changed"): (
        'mkdir -p "$WORK/run/work/home" "$WORK/run/work/tmp"\n'
        "unset RESTIC_PASSWORD RESTIC_REPOSITORY RESTIC_PASSWORD_FILE RESTIC_PASSWORD_COMMAND RESTIC_CACHE_DIR 2>/dev/null || true\n"
        'export HOME="$WORK/run/work/home" TMPDIR="$WORK/run/work/tmp" RESTIC_CACHE_DIR="$WORK/run/work/cache" LC_ALL=C TZ=UTC\n'
        '"$RESTIC_BIN" --insecure-no-password -q -r "$WORK/run/work/repo" init\n'
        '(cd "$WORK/run" && "$RESTIC_BIN" --insecure-no-password -q -r "$WORK/run/work/repo" backup --host linkrestore src)\n'
        '"$RESTIC_BIN" --insecure-no-password -q -r "$WORK/run/work/repo" restore latest --target "$WORK/run/dst" --overwrite if-changed\n'
    ),
    ("restic", "always"): (
        'mkdir -p "$WORK/run/work/home" "$WORK/run/work/tmp"\n'
        "unset RESTIC_PASSWORD RESTIC_REPOSITORY RESTIC_PASSWORD_FILE RESTIC_PASSWORD_COMMAND RESTIC_CACHE_DIR 2>/dev/null || true\n"
        'export HOME="$WORK/run/work/home" TMPDIR="$WORK/run/work/tmp" RESTIC_CACHE_DIR="$WORK/run/work/cache" LC_ALL=C TZ=UTC\n'
        '"$RESTIC_BIN" --insecure-no-password -q -r "$WORK/run/work/repo" init\n'
        '(cd "$WORK/run" && "$RESTIC_BIN" --insecure-no-password -q -r "$WORK/run/work/repo" backup --host linkrestore src)\n'
        '"$RESTIC_BIN" --insecure-no-password -q -r "$WORK/run/work/repo" restore latest --target "$WORK/run/dst" --overwrite always\n'
    ),
    ("rsync", "default"): (
        'mkdir -p "$WORK/run/work/home"; export HOME="$WORK/run/work/home" LC_ALL=C TZ=UTC\n'
        '"${RSYNC_BIN:-rsync}" -a --hard-links "$WORK/run/src/" "$WORK/run/dst/"\n'
    ),
    ("rsync", "inplace"): (
        'mkdir -p "$WORK/run/work/home"; export HOME="$WORK/run/work/home" LC_ALL=C TZ=UTC\n'
        '"${RSYNC_BIN:-rsync}" -a --hard-links --inplace "$WORK/run/src/" "$WORK/run/dst/"\n'
    ),
    ("tar", "default"): (
        'mkdir -p "$WORK/run/work/home"; export HOME="$WORK/run/work/home" LC_ALL=C TZ=UTC\n'
        '"${TAR_BIN:-tar}" -C "$WORK/run/src" -cf "$WORK/run/work/archive.tar" .\n'
        '"${TAR_BIN:-tar}" -C "$WORK/run/dst" -xf "$WORK/run/work/archive.tar"\n'
    ),
    ("tar", "overwrite"): (
        'mkdir -p "$WORK/run/work/home"; export HOME="$WORK/run/work/home" LC_ALL=C TZ=UTC\n'
        '"${TAR_BIN:-tar}" -C "$WORK/run/src" -cf "$WORK/run/work/archive.tar" .\n'
        '"${TAR_BIN:-tar}" -C "$WORK/run/dst" -xf "$WORK/run/work/archive.tar" --overwrite\n'
    ),
    ("cp", "default"): (
        'mkdir -p "$WORK/run/work/home"; export HOME="$WORK/run/work/home" LC_ALL=C TZ=UTC\n'
        '"${CP_BIN:-cp}" -a "$WORK/run/src/." "$WORK/run/dst/"\n'
    ),
}


def emit_repro_script(
    fixture: Fixture,
    adapter: AdapterSpec,
    condition: str,
    *,
    finding: str = "",
    classification: str = "",
    origin_fixture_id: str = "",
    minimization: dict[str, Any] | None = None,
    attempts: int = 1,
) -> str:
    """Render a standalone POSIX-sh reproduction of a fixture/adapter case.

    ``attempts > 1`` wraps materialize/tool/verify in a loop over fresh run
    directories.  This is used for restic #22085 because restic chooses a
    random chunker polynomial when a repository is initialized, so chunk
    boundaries and the zero-fill manifestation vary between fresh repos.
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    fixture_json = json.dumps(fixture.to_dict(), sort_keys=True, separators=(",", ":"))
    dest_rel = json.dumps("dst/src" if adapter.family == "restic" else "dst")
    materializer = _MATERIALIZER.replace("@@FIXTURE_JSON@@", repr(fixture_json)).replace(
        "@@DEST_REL@@", dest_rel
    )
    verifier = (
        _VERIFIER.replace("@@FIXTURE_JSON@@", repr(fixture_json))
        .replace("@@FAMILY@@", repr(adapter.family))
        .replace("@@DEST_REL@@", dest_rel)
        .replace("@@CONDITION@@", repr(condition))
    )
    commands = COMMANDS[(adapter.family, adapter.variant)]
    header = [
        "#!/bin/sh",
        "# Minimized reproduction generated by linkrestore (experiments/build_repros.py).",
        f"# Fixture: {fixture.id}"
        + (f" (originated from {origin_fixture_id}; minimized form)" if origin_fixture_id else ""),
        f"# Adapter: {adapter.name}",
    ]
    if classification:
        header.append(f"# Observed classification: {classification}" + (f" ({finding})" if finding else ""))
    header.append(f"# Target condition: {condition}")
    if minimization:
        header.append(
            f"# Minimization: {minimization.get('evaluations', 0)} evaluations, metric "
            f"{minimization.get('initial_metric')} -> {minimization.get('final_metric')}"
        )
    if attempts > 1:
        header.append(
            f"# Attempts: {attempts} fresh run directories (restic chooses a random chunker polynomial per "
            "repository init, so #22085 manifestation varies between fresh repositories)"
        )
    header.append("# Exit status 0 means the target condition was observed; 1 means it was not.")
    header.append("set -eu")
    if adapter.family == "restic":
        header.append('RESTIC_BIN="${RESTIC_BIN:-restic}"')
    header.append(f"MAX_ATTEMPTS={attempts}")
    header.append('REPRO_TMPDIR="${TMPDIR:-/tmp}"')
    header.append('WORK=""')
    header.append('cleanup() { if [ -n "$WORK" ] && [ -d "$WORK" ]; then rm -rf "$WORK"; fi; }')
    header.append("trap cleanup EXIT HUP INT TERM")
    header.append("attempt=1")
    header.append('while [ "$attempt" -le "$MAX_ATTEMPTS" ]; do')
    header.append('  TMPDIR="$REPRO_TMPDIR"')
    header.append('  WORK="$(mktemp -d "$REPRO_TMPDIR/linkrestore-repro.XXXXXX")"')
    header.append('  echo "== attempt $attempt/$MAX_ATTEMPTS =="')
    # Heredoc bodies stay unindented: shell terminates them only at a line
    # starting with the delimiter, and Python top-level code must start at
    # column zero.
    materialize_block = (
        "  python3 - \"$WORK\" <<'PY_MATERIALIZE'\n" + materializer.strip() + "\nPY_MATERIALIZE\n"
    )
    command_block = "\n".join("  " + line for line in commands.strip().splitlines()) + "\n"
    verify_block = (
        "  if python3 - \"$WORK\" <<'PY_VERIFY'\n"
        + verifier.strip()
        + "\nPY_VERIFY\n"
        + "  then\n"
        + f'    echo "REPRODUCED on attempt $attempt/$MAX_ATTEMPTS: condition {condition} observed"\n'
        + "    exit 0\n"
        + "  fi\n"
        + '  rm -rf "$WORK"\n'
        + '  WORK=""\n'
        + "  attempt=$((attempt + 1))\n"
        + "done\n"
        + f'echo "NOT REPRODUCED after $MAX_ATTEMPTS attempts: condition {condition} not observed"\n'
        + "exit 1\n"
    )
    return "\n".join(header) + "\n\n" + materialize_block + "\n" + command_block + "\n" + verify_block
