"""Deterministic generation of the 100-fixture LinkRestore corpus.

Ten categories of ten fixtures each vary:

* which paths share inodes in the source vs. the populated destination,
* whether contents and timestamps already match,
* partial multi-blob content changes (for restic #22085),
* extra destination hard links to source paths and untouched files,
* group splits, merges, re-pairings and content swaps.

All content recipes are deterministic; regenerating with the same seed yields
byte-identical JSON.
"""

from __future__ import annotations

import random
from typing import Any

from .model import ContentSpec, FileSpec, Fixture, TreeSpec, dump_corpus_document

CORPUS_SEED = 20261119
BASE_MTIME = 1_700_000_000
CATEGORIES = [
    "split_links",
    "merge_links",
    "unchanged_topology",
    "unchanged_timestamps",
    "partial_change",
    "untouched_extras",
    "split_with_extra_link",
    "group_transforms",
    "content_swap",
    "mixed_nested",
]
FIXTURES_PER_CATEGORY = 10
TOTAL_FIXTURES = len(CATEGORIES) * FIXTURES_PER_CATEGORY


def reg(seed: int, size: int, mtime: int, patches: tuple[tuple[int, bytes], ...] = ()) -> FileSpec:
    return FileSpec(content=ContentSpec(seed=seed, size=size, patches=patches), mtime=mtime)


def ln(target: str) -> FileSpec:
    return FileSpec(link=target)


def tree(files: dict[str, FileSpec]) -> TreeSpec:
    return TreeSpec(files=dict(sorted(files.items())))


def make_fixture(
    category: str,
    index: int,
    description: str,
    seed: int,
    source_files: dict[str, FileSpec],
    dest_files: dict[str, FileSpec],
) -> Fixture:
    src = tree(source_files)
    dst = tree(dest_files)
    untouched = tuple(sorted(set(dst.files) - set(src.files)))
    fixture = Fixture(
        id=f"{category}-{index + 1:02d}",
        category=category,
        description=description,
        seed=seed,
        source=src,
        destination=dst,
        untouched=untouched,
    )
    fixture.validate()
    return fixture


def _seed(rng: random.Random) -> int:
    return rng.randrange(1, 2**31 - 1)


# ---------------------------------------------------------------------------
# 1. split_links: destination hard-link group must become independent files.


def _split_links(i: int, rng: random.Random) -> Fixture:
    n = 2 + (i % 3)
    prefix = ["", "nested/", "a/b/"][i % 3]
    names = [f"{prefix}{chr(ord('a') + k)}.bin" for k in range(n)]
    dest_seed = _seed(rng)
    dest_size = rng.choice([2048, 4096, 8192, 16384])
    src_files: dict[str, FileSpec] = {}
    dst_files: dict[str, FileSpec] = {names[0]: reg(dest_seed, dest_size, BASE_MTIME)}
    for name in names[1:]:
        dst_files[name] = ln(names[0])
    unchanged_first = i % 4 == 3
    for k, name in enumerate(names):
        if k == 0 and unchanged_first:
            src_files[name] = reg(dest_seed, dest_size, BASE_MTIME)
        else:
            size = rng.choice([1024, 2048, 4096, 8192]) + 137 * k
            src_files[name] = reg(_seed(rng), size, BASE_MTIME + 10 + k + i)
    if i % 2 == 1:
        src_files[f"{prefix}added.txt"] = reg(_seed(rng), 512 + i, BASE_MTIME + 500 + i)
    desc = (
        f"destination group of {n} hard-linked files splits into independent source files"
        + (" (first member already matches)" if unchanged_first else "")
        + (" with a source-only added file" if i % 2 == 1 else "")
    )
    return make_fixture("split_links", i, desc, _seed(rng), src_files, dst_files)


# ---------------------------------------------------------------------------
# 2. merge_links: independent destination files must become a shared inode.


def _merge_links(i: int, rng: random.Random) -> Fixture:
    n = 2 + (i % 3)
    prefix = ["", "data/", "x/y/"][i % 3]
    names = [f"{prefix}f{k}.bin" for k in range(n)]
    target_seed = _seed(rng)
    target_size = rng.choice([1536, 3072, 6144, 12288])
    target_mtime = BASE_MTIME + 20 + i
    src_files: dict[str, FileSpec] = {names[0]: reg(target_seed, target_size, target_mtime)}
    for name in names[1:]:
        src_files[name] = ln(names[0])
    dst_files: dict[str, FileSpec] = {}
    if i % 2 == 0:
        for k, name in enumerate(names):
            dst_files[name] = reg(_seed(rng), rng.choice([1024, 2048, 3072]) + 97 * k, BASE_MTIME + k)
        mode = "all members have different old content"
    else:
        # First member already matches the target in content and mtime.
        dst_files[names[0]] = reg(target_seed, target_size, target_mtime)
        for k, name in enumerate(names[1:], start=1):
            dst_files[name] = reg(_seed(rng), rng.choice([1024, 2048, 3072]) + 53 * k, BASE_MTIME + k)
        mode = "first member already matches target; others must link to it"
    if i >= 7:
        src_files[f"{prefix}extra_new.txt"] = reg(_seed(rng), 700 + i, BASE_MTIME + 90 + i)
    desc = f"{n} independent destination files merge into one source hard-link group; {mode}"
    return make_fixture("merge_links", i, desc, _seed(rng), src_files, dst_files)


# ---------------------------------------------------------------------------
# 3. unchanged_topology: same bytes and mtimes, wrong destination inode topology.


def _unchanged_topology(i: int, rng: random.Random) -> Fixture:
    if i < 5:
        j = i
        n = 2 + (j % 2)
        prefix = ["", "p/"][j % 2]
        seed = _seed(rng)
        size = [2048, 4096, 8192, 16384, 65536][j]
        mtime = BASE_MTIME + 100 * j
        names = [f"{prefix}m{k}.bin" for k in range(n)]
        src_files: dict[str, FileSpec] = {names[0]: reg(seed, size, mtime)}
        for name in names[1:]:
            src_files[name] = ln(names[0])
        dst_files: dict[str, FileSpec] = {name: reg(seed, size, mtime) for name in names}
        desc = (
            f"{n} independent destination files with identical content/mtime must merge into "
            "one hard-link group"
        )
    else:
        j = i - 5
        n = 2 + (j % 3)
        prefix = ["", "q/"][j % 2]
        seed = 6400 + j * 37
        size = [2048, 8192, 32768, 65536, 4096][j]
        mtime = BASE_MTIME + 200 + 1000 * j
        names = [f"{prefix}s{k}.bin" for k in range(n)]
        dst_files = {names[0]: reg(seed, size, mtime)}
        for name in names[1:]:
            dst_files[name] = ln(names[0])
        src_files = {name: reg(seed, size, mtime) for name in names}
        if j >= 2:
            dst_files[f"{prefix}note.txt"] = reg(_seed(rng), 256 + j, BASE_MTIME + 12 + j)
        desc = (
            f"{n} destination files in one hard-link group with identical content/mtime must "
            "split into independent source files"
        )
        if j >= 2:
            desc += " while an untouched note stays unchanged"
    return make_fixture("unchanged_topology", i, desc, _seed(rng), src_files, dst_files)


# ---------------------------------------------------------------------------
# 4. unchanged_timestamps: identical bytes, metadata-only mtime change and extra links.


def _unchanged_timestamps(i: int, rng: random.Random) -> Fixture:
    sizes = [4096, 8192, 12288, 16384, 24576, 32768, 4096, 8192, 20480, 65536]
    size = sizes[i]
    seed = _seed(rng)
    delta = 0 if i % 2 == 0 else 37 + i * 11
    linked = i >= 2
    static_seed = _seed(rng)
    static_size = 300 + i * 7
    src_files: dict[str, FileSpec] = {
        "data.bin": reg(seed, size, BASE_MTIME + delta),
        "static.txt": reg(static_seed, static_size, BASE_MTIME + 5),
    }
    dst_files: dict[str, FileSpec] = {
        "data.bin": reg(seed, size, BASE_MTIME),
        "static.txt": reg(static_seed, static_size, BASE_MTIME + 5),
    }
    if linked:
        dst_files["keep.bin"] = ln("data.bin")
    else:
        dst_files["keep.bin"] = reg(_seed(rng), 700, BASE_MTIME + 77)
    if i >= 6:
        dst_files["pair_a.bin"] = reg(_seed(rng), 900 + i, BASE_MTIME + 30)
        dst_files["pair_b.bin"] = ln("pair_a.bin")
    mode = "extra hard link to data" if linked else "independent untouched keep file"
    change = "identical mtime" if delta == 0 else f"source mtime +{delta}s"
    desc = f"same content with {change}; {mode}"
    if i >= 6:
        desc += "; unrelated untouched hard-link pair present"
    return make_fixture("unchanged_timestamps", i, desc, _seed(rng), src_files, dst_files)


# ---------------------------------------------------------------------------
# 5. partial_change: partial content update, multi-blob sweeps for restic #22085.


def partial_change_specs() -> list[dict[str, Any]]:
    sizes = [4096, 65536, 524288, 1048576, 2097152, 2097152, 4194304, 8388608, 8388608, 8388608]
    linked = [True, True, True, True, True, False, True, True, False, True]
    fractions = [0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.75]
    return [
        {"size": size, "linked": is_linked, "fraction": fraction, "patch_len": 7}
        for size, is_linked, fraction in zip(sizes, linked, fractions, strict=True)
    ]


def _partial_change(i: int, rng: random.Random) -> Fixture:
    spec = partial_change_specs()[i]
    size = spec["size"]
    offset = int(size * spec["fraction"])
    seed = 0x5EED0000 + i * 101
    patch = b"CHANGED"
    src_files: dict[str, FileSpec] = {
        "data.bin": reg(seed, size, BASE_MTIME + 100 + i, patches=((offset, patch),)),
    }
    dst_files: dict[str, FileSpec] = {"data.bin": reg(seed, size, BASE_MTIME)}
    if spec["linked"]:
        dst_files["keep.bin"] = ln("data.bin")
    else:
        dst_files["keep.bin"] = reg(_seed(rng), 1024, BASE_MTIME + 55)
    desc = (
        f"partial content change in a {size}-byte file at offset {offset} "
        f"({spec['patch_len']} bytes); destination {'hard-linked to untouched keep.bin' if spec['linked'] else 'independent (control)'}"
    )
    return make_fixture("partial_change", i, desc, _seed(rng), src_files, dst_files)


# ---------------------------------------------------------------------------
# 6. untouched_extras: unrelated extras and extras linked to changed source paths.


def _untouched_extras(i: int, rng: random.Random) -> Fixture:
    prefix = ["", "sub/", "deep/er/"][i % 3]
    size = [2048, 4096, 8192, 16384, 32768][i % 5]
    data_path = f"{prefix}data.bin"
    src_files: dict[str, FileSpec] = {
        data_path: reg(_seed(rng), size, BASE_MTIME + 30 + i),
    }
    dst_files: dict[str, FileSpec] = {
        data_path: reg(_seed(rng), size, BASE_MTIME),
    }
    keep_a = f"{prefix}keep_a.txt"
    dst_files[keep_a] = reg(_seed(rng), 512 + i, BASE_MTIME + 2)
    n_extras = 2 + (i % 3)
    for k in range(1, n_extras):
        name = f"{prefix}keep_{chr(ord('a') + k)}.txt"
        if i % 2 == 0 and k == 1:
            dst_files[name] = ln(keep_a)
        else:
            dst_files[name] = reg(_seed(rng), 600 + k * 31 + i, BASE_MTIME + 20 + k)
    if i % 2 == 1:
        dst_files[f"{prefix}data.keep"] = ln(data_path)
    if i >= 5:
        src_files[f"{prefix}new/added.bin"] = reg(_seed(rng), 700 + i, BASE_MTIME + 70 + i)
    desc = (
        f"{n_extras} unrelated untouched extras"
        + (" (first two hard-linked)" if i % 2 == 0 else " plus an extra hard link to changed data.bin")
        + (" and a source-only added file" if i >= 5 else "")
    )
    return make_fixture("untouched_extras", i, desc, _seed(rng), src_files, dst_files)


# ---------------------------------------------------------------------------
# 7. split_with_extra_link: destination group mixes source files and untouched extras.


def _split_with_extra_link(i: int, rng: random.Random) -> Fixture:
    prefix = ["", "tree/"][i % 2]
    src_names = [f"{prefix}{name}" for name in ["a.bin", "b.bin"]]
    if i >= 6:
        src_names.append(f"{prefix}c.bin")
    extras = [f"{prefix}keep1.bin"]
    if i % 2 == 1:
        extras.append(f"{prefix}keep2.bin")
    group = src_names + extras
    old_seed = _seed(rng)
    old_size = rng.choice([1024, 2048, 4096])
    dst_files: dict[str, FileSpec] = {group[0]: reg(old_seed, old_size, BASE_MTIME)}
    for name in group[1:]:
        dst_files[name] = ln(group[0])
    src_files: dict[str, FileSpec] = {}
    unchanged_first = i % 4 == 3
    for k, name in enumerate(src_names):
        if k == 0 and unchanged_first:
            src_files[name] = reg(old_seed, old_size, BASE_MTIME)
        else:
            src_files[name] = reg(
                _seed(rng), rng.choice([768, 1536, 3072, 6144]) + 61 * k, BASE_MTIME + 40 + i + k
            )
    desc = (
        f"destination hard-link group {group} must split into {len(src_names)} independent source "
        f"files while {len(extras)} untouched extra(s) keep the old content"
    )
    if unchanged_first:
        desc += " (a.bin already matches)"
    return make_fixture("split_with_extra_link", i, desc, _seed(rng), src_files, dst_files)


# ---------------------------------------------------------------------------
# 8. group_transforms: multi-file groups merge, split and re-pair.


def _set_group(files: dict[str, FileSpec], names: list[str], seed: int, size: int, mtime: int) -> None:
    files[names[0]] = reg(seed, size, mtime)
    for name in names[1:]:
        files[name] = ln(names[0])


def _group_transforms(i: int, rng: random.Random) -> Fixture:
    prefix = ["", "g/"][i % 2]
    a, b, c, d = [f"{prefix}{name}" for name in ["a", "b", "c", "d"]]
    src: dict[str, FileSpec] = {}
    dst: dict[str, FileSpec] = {}
    s_old = _seed(rng)
    s_new1 = _seed(rng)
    s_new2 = _seed(rng)
    size = 2048 + i * 257
    mtime = BASE_MTIME + 500 + i
    if i == 0:
        _set_group(dst, [a, b, c], s_old, size, BASE_MTIME)
        _set_group(src, [a, b], s_new1, size + 10, mtime)
        src[c] = reg(s_new2, size + 20, mtime + 1)
        desc = "3-link destination group must become a linked pair plus an independent file"
    elif i == 1:
        _set_group(dst, [a, b], s_old, size, BASE_MTIME)
        dst[c] = reg(s_new2, size + 5, BASE_MTIME + 1)
        _set_group(src, [a, b, c], s_new1, size + 40, mtime)
        desc = "independent destination file must join a restored hard-link group"
    elif i == 2:
        _set_group(dst, [a, b, c], s_old, size, BASE_MTIME)
        _set_group(src, [a, b], s_old, size, BASE_MTIME)
        src[c] = reg(s_old, size, BASE_MTIME)
        desc = (
            "identical content/mtime: 3-link destination group must become a linked pair plus independent c"
        )
    elif i == 3:
        _set_group(dst, [a, b, c], s_old, size, BASE_MTIME)
        _set_group(src, [a, c], s_new1, size + 30, mtime)
        src[b] = reg(s_new2, size + 60, mtime + 2)
        desc = "3-link destination group must be re-paired into {a,c} linked plus independent b"
    elif i == 4:
        _set_group(dst, [a, b], s_old, size, BASE_MTIME)
        _set_group(dst, [c, d], s_new2, size + 11, BASE_MTIME + 1)
        _set_group(src, [a, c], s_new1, size + 20, mtime)
        _set_group(src, [b, d], s_new1, size + 20, mtime)
        desc = "two destination pairs must be re-paired into {a,c} and {b,d}"
    elif i == 5:
        _set_group(dst, [a, b, c, d], s_old, size, BASE_MTIME)
        _set_group(src, [a, b], s_new1, size + 20, mtime)
        _set_group(src, [c, d], s_new2, size + 30, mtime + 1)
        desc = "4-link destination group must split into two linked pairs"
    elif i == 6:
        _set_group(dst, [a, b], s_old, size, BASE_MTIME)
        _set_group(dst, [c, d], s_new2, size + 11, BASE_MTIME + 1)
        _set_group(src, [a, b, c], s_new1, size + 20, mtime)
        src[d] = reg(s_new2, size + 33, mtime + 3)
        desc = "one destination pair must absorb c while d becomes independent"
    elif i == 7:
        _set_group(dst, [a, b, c], s_old, size, BASE_MTIME)
        _set_group(src, [a, b, c], s_old, size, BASE_MTIME)
        desc = "identical topology and content in source and destination (no-op restore)"
    elif i == 8:
        _set_group(dst, [a, b], s_old, size, BASE_MTIME)
        dst[c] = reg(s_old, size, BASE_MTIME)
        _set_group(src, [a, b, c], s_old, size, BASE_MTIME)
        desc = "identical content/mtime: independent c must join existing linked a,b"
    else:
        _set_group(dst, [a, b, c], s_old, size, BASE_MTIME)
        _set_group(src, [a, b], s_new1, size + 20, mtime)
        src[c] = reg(s_old, size, BASE_MTIME)
        desc = "linked a,b get new content while unchanged c must split from the old group"
    return make_fixture("group_transforms", i, desc, _seed(rng), src, dst)


# ---------------------------------------------------------------------------
# 9. content_swap: contents change together with hard-link topology.


def _content_swap(i: int, rng: random.Random) -> Fixture:
    prefix = ["", "sw/"][i % 2]
    a, b, c = [f"{prefix}{name}" for name in ["a", "b", "c"]]
    src: dict[str, FileSpec] = {}
    dst: dict[str, FileSpec] = {}
    old = _seed(rng)
    size = 1024 + 131 * i
    if i % 2 == 0:
        _set_group(dst, [a, b], old, size, BASE_MTIME)
        if i == 0:
            src[a] = reg(_seed(rng), size + 1, BASE_MTIME + 11)
            src[b] = reg(_seed(rng), size + 2, BASE_MTIME + 12)
            desc = "linked destination pair gets two distinct new files"
        elif i == 2:
            dst[c] = ln(a)
            for k, name in enumerate([a, b, c]):
                src[name] = reg(_seed(rng), size + 10 + k, BASE_MTIME + 20 + k)
            desc = "3-link destination group becomes three independent changed files"
        elif i == 4:
            src[a] = reg(_seed(rng), size + 5, BASE_MTIME + 30)
            src[b] = reg(old, size, BASE_MTIME)
            desc = "linked destination pair: a changes, b already matches old content and must split"
        elif i == 6:
            dst[c] = ln(a)
            src[a] = reg(old, size, BASE_MTIME)
            src[b] = reg(_seed(rng), size + 6, BASE_MTIME + 40)
            src[c] = reg(_seed(rng), size + 7, BASE_MTIME + 41)
            desc = "3-link destination group: unchanged a must split from changed b and c"
        else:
            dst[c] = ln(a)
            src[a] = reg(_seed(rng), size + 8, BASE_MTIME + 50)
            src[b] = reg(_seed(rng), size + 9, BASE_MTIME + 51)
            src[c] = reg(old, size, BASE_MTIME)
            desc = "3-link destination group: changed a and b split while unchanged c stays on old inode"
    else:
        if i == 1:
            dst[a] = reg(old, size, BASE_MTIME)
            dst[b] = reg(_seed(rng), size + 3, BASE_MTIME + 1)
            _set_group(src, [a, b], _seed(rng), size + 10, BASE_MTIME + 20)
            desc = "independent destination pair merges into one changed hard-link group"
        elif i == 3:
            dst[a] = reg(old, size, BASE_MTIME)
            dst[b] = reg(_seed(rng), size + 3, BASE_MTIME + 1)
            dst[c] = reg(_seed(rng), size + 4, BASE_MTIME + 2)
            _set_group(src, [a, b, c], _seed(rng), size + 12, BASE_MTIME + 30)
            desc = "three independent destination files merge into one changed group"
        elif i == 5:
            dst[a] = reg(old, size, BASE_MTIME)
            dst[b] = reg(_seed(rng), size + 3, BASE_MTIME + 1)
            dst[c] = reg(_seed(rng), size + 4, BASE_MTIME + 2)
            _set_group(src, [a, b, c], _seed(rng), size + 13, BASE_MTIME + 31)
            desc = "three independent destination files (nested prefix) merge into one changed group"
        elif i == 7:
            dst[a] = reg(old, size, BASE_MTIME)
            dst[b] = reg(_seed(rng), size + 3, BASE_MTIME + 1)
            src[a] = reg(old, size, BASE_MTIME)
            src[b] = reg(old, size, BASE_MTIME)
            desc = "independent destination pair where a matches target; both must merge into one inode"
        else:
            dst[a] = reg(old, size, BASE_MTIME)
            dst[b] = reg(old, size, BASE_MTIME)
            dst[c] = reg(old, size, BASE_MTIME)
            _set_group(src, [a, c], _seed(rng), size + 14, BASE_MTIME + 33)
            src[b] = reg(_seed(rng), size + 15, BASE_MTIME + 34)
            desc = "3 independent destination files must become linked {a,c} plus independent changed b"
    return make_fixture("content_swap", i, desc, _seed(rng), src, dst)


# ---------------------------------------------------------------------------
# 10. mixed_nested: multi-directory combinations of all of the above.


def _mixed_nested(i: int, rng: random.Random) -> Fixture:
    template = i % 5
    prefix = "mix/" if i >= 5 else ""
    src: dict[str, FileSpec] = {}
    dst: dict[str, FileSpec] = {}
    size = 3000 + 211 * i
    mtime = BASE_MTIME + 700 + i * 3

    if template == 0:
        a, b = f"{prefix}etc/a.conf", f"{prefix}etc/b.conf"
        c, d = f"{prefix}var/c.dat", f"{prefix}var/data/d.dat"
        e, keep = f"{prefix}srv/e.bin", f"{prefix}srv/keep.bin"
        old_a, old_b, old_e = _seed(rng), _seed(rng), _seed(rng)
        _set_group(dst, [a, c], old_a, size, BASE_MTIME)
        _set_group(dst, [b, d], old_b, size + 7, BASE_MTIME + 1)
        _set_group(dst, [e, keep], old_e, size + 14, BASE_MTIME + 2)
        _set_group(src, [a, b], _seed(rng), size + 21, mtime)
        _set_group(src, [c, d], _seed(rng), size + 28, mtime + 1)
        if i == 5:
            src[e] = reg(old_e, size + 14, BASE_MTIME + 2)  # unchanged, keep shares inode
            dst[f"{prefix}etc/note.txt"] = reg(_seed(rng), 321, BASE_MTIME + 9)
            desc = "nested cross-group split/merge with an unchanged extra-linked file and untouched note"
        else:
            src[e] = reg(_seed(rng), size + 35, mtime + 2)
            desc = "nested cross-group split/merge with an extra destination link to changed e.bin"
    elif template == 1:
        a, b, c = f"{prefix}aa", f"{prefix}bb", f"{prefix}cc"
        d, e = f"{prefix}sub/dd", f"{prefix}sub/ee"
        old_d = _seed(rng)
        for name in (a, b, c):
            dst[name] = reg(_seed(rng), size + len(name), BASE_MTIME)
        _set_group(dst, [d, e], old_d, size + 15, BASE_MTIME + 3)
        dst[f"{prefix}keep"] = ln(a)
        _set_group(src, [a, b, c], _seed(rng), size + 40, mtime)
        if i == 6:
            src[d] = reg(old_d, size + 15, BASE_MTIME + 3)
            src[e] = reg(old_d, size + 15, BASE_MTIME + 3)
            desc = "nested merge of a,b,c with keep link broken plus split of unchanged d,e"
        else:
            src[d] = reg(_seed(rng), size + 45, mtime + 1)
            src[e] = reg(old_d, size + 15, BASE_MTIME + 3)
            desc = "nested merge of a,b,c with extra keep link broken plus split where e is unchanged"
    elif template == 2:
        a, b = f"{prefix}x/a", f"{prefix}x/b"
        c, d = f"{prefix}sub/c", f"{prefix}sub/d"
        e, keep1, keep2 = f"{prefix}e", f"{prefix}keep1", f"{prefix}keep2"
        old_e = _seed(rng)
        _set_group(dst, [a, b, keep1], _seed(rng), size + 3, BASE_MTIME)
        dst[c] = reg(_seed(rng), size + 4, BASE_MTIME + 1)
        dst[d] = reg(_seed(rng), size + 5, BASE_MTIME + 2)
        _set_group(dst, [e, keep2], old_e, size + 6, BASE_MTIME + 3)
        _set_group(src, [a, b], _seed(rng), size + 30, mtime)
        _set_group(src, [c, d], _seed(rng), size + 31, mtime + 1)
        if i == 7:
            src[e] = reg(old_e, size + 6, BASE_MTIME + 3)
            desc = "nested split/merge with extras linked to a and unchanged e"
        else:
            src[e] = reg(_seed(rng), size + 32, mtime + 2)
            desc = "nested split/merge with extras linked to a and changed e"
    elif template == 3:
        a, b, c, d = [f"{prefix}m/{name}" for name in ("a", "b", "c", "d")]
        c1, c2 = _seed(rng), 7700 + i * 13
        src[a] = reg(c1, size + 50, mtime)
        src[b] = reg(c1, size + 50, mtime)
        _set_group(src, [c, d], c2, size + 60, mtime + 1)
        _set_group(dst, [a, b], c1, size + 50, mtime)
        dst[c] = reg(c2, size + 60, mtime + 1)
        dst[d] = reg(c2, size + 60, mtime + 1)
        dst[f"{prefix}m/note.txt"] = reg(_seed(rng), 500, BASE_MTIME + 8)
        if i == 8:
            dst[f"{prefix}m/keep.txt"] = ln(f"{prefix}m/note.txt")
            src[f"{prefix}m/new.txt"] = reg(_seed(rng), 750, mtime + 5)
            desc = "combined unchanged-content merge+split with untouched hard-linked notes and a new file"
        else:
            desc = "combined unchanged-content merge (a,b) and split (c,d) in one fixture"
    else:
        a, b = f"{prefix}t/a", f"{prefix}t/b"
        c, d, e = f"{prefix}t/c", f"{prefix}t/d", f"{prefix}t/e"
        f, keep = f"{prefix}t/f", f"{prefix}t/keep"
        old_f = _seed(rng)
        _set_group(dst, [a, c, e], _seed(rng), size + 1, BASE_MTIME)
        _set_group(dst, [b, d], _seed(rng), size + 2, BASE_MTIME + 1)
        dst[f] = reg(old_f, size + 3, BASE_MTIME + 2)
        dst[keep] = ln(f)
        _set_group(src, [a, b], _seed(rng), size + 70, mtime)
        _set_group(src, [c, d, e], _seed(rng), size + 71, mtime + 1)
        if i == 9:
            src[f] = reg(old_f, size + 3, BASE_MTIME + 2)
            desc = "nested re-pair {a,c,e}/{b,d} -> {a,b}/{c,d,e} with unchanged f and stale extra keep link"
        else:
            src[f] = reg(_seed(rng), size + 72, mtime + 2)
            desc = "nested re-pair {a,c,e}/{b,d} -> {a,b}/{c,d,e} with extra keep link to changed f"
    return make_fixture("mixed_nested", i, desc, _seed(rng), src, dst)


_BUILDERS = {
    "split_links": _split_links,
    "merge_links": _merge_links,
    "unchanged_topology": _unchanged_topology,
    "unchanged_timestamps": _unchanged_timestamps,
    "partial_change": _partial_change,
    "untouched_extras": _untouched_extras,
    "split_with_extra_link": _split_with_extra_link,
    "group_transforms": _group_transforms,
    "content_swap": _content_swap,
    "mixed_nested": _mixed_nested,
}


def generate_corpus(seed: int = CORPUS_SEED) -> list[Fixture]:
    fixtures: list[Fixture] = []
    for cat_index, category in enumerate(CATEGORIES):
        builder = _BUILDERS[category]
        for i in range(FIXTURES_PER_CATEGORY):
            rng = random.Random(seed * 1000 + cat_index * 100 + i)
            fixture = builder(i, rng)
            if fixture.category != category or fixture.id != f"{category}-{i + 1:02d}":
                raise AssertionError(f"builder produced unexpected id {fixture.id}")
            fixtures.append(fixture)
    return fixtures


def corpus_document(seed: int = CORPUS_SEED) -> str:
    fixtures = generate_corpus(seed)
    return dump_corpus_document(fixtures, corpus_seed=seed)
