from __future__ import annotations

import hashlib
import os

import pytest
from support import ln, make_fixture, reg

from linkrestore.materialize import fingerprint_tree, materialize_tree
from linkrestore.model import ContentSpec, Fixture, FixtureError, TreeSpec, parse_corpus_document


def test_content_spec_is_deterministic_and_applies_patches():
    spec = ContentSpec(seed=42, size=4096, patches=((100, b"HELLO"),))
    first = spec.render()
    second = ContentSpec.from_dict(spec.to_dict()).render()
    assert first == second
    assert len(first) == 4096
    assert first[100:105] == b"HELLO"
    plain = ContentSpec(seed=42, size=4096).render()
    assert plain[:100] == first[:100]
    assert plain[105:] == first[105:]
    assert first != plain
    assert ContentSpec(seed=43, size=4096).render()[:105] != first[:105]


def test_content_spec_rejects_overlapping_or_out_of_range_patches():
    with pytest.raises(FixtureError):
        ContentSpec.from_dict({"seed": 1, "size": 100, "patches": [{"offset": 95, "hex": "001122334455"}]})
    with pytest.raises(FixtureError):
        ContentSpec.from_dict(
            {
                "seed": 1,
                "size": 100,
                "patches": [
                    {"offset": 10, "hex": "00112233"},
                    {"offset": 12, "hex": "aabb"},
                ],
            }
        )
    with pytest.raises(FixtureError):
        ContentSpec.from_dict({"seed": 1, "size": 100, "patches": [{"offset": 0, "hex": "zz"}]})
    with pytest.raises(FixtureError):
        ContentSpec.from_dict({"seed": True, "size": 100})
    with pytest.raises(FixtureError):
        ContentSpec(seed=1, size=10, patches=((8, b"abcdef"),)).render()


def test_fixture_validation_rejects_bad_paths_links_and_untouched():
    with pytest.raises(FixtureError):
        make_fixture(source={"../escape": reg(1, 10, 1700000000)}, destination={})
    with pytest.raises(FixtureError):
        make_fixture(source={"a": ln("missing")}, destination={})
    with pytest.raises(FixtureError):
        make_fixture(source={"a": reg(1, 10, 1), "b": ln("a"), "c": ln("b")}, destination={})
    with pytest.raises(FixtureError):
        make_fixture(
            source={"a": reg(1, 10, 1)},
            destination={"a": reg(1, 10, 1), "extra": reg(2, 10, 1)},
            untouched=(),
        )
    with pytest.raises(FixtureError):
        make_fixture(
            source={"a": reg(1, 10, 1)},
            destination={"a": reg(1, 10, 1), "extra": reg(2, 10, 1)},
            untouched=("a", "extra"),
        )
    with pytest.raises(FixtureError):
        make_fixture(source={"a/b": reg(1, 10, 1), "a": reg(2, 10, 1)}, destination={})


def test_materialize_tree_preserves_links_and_mtimes(tmp_path):
    tree = TreeSpec(
        files={
            "a.bin": reg(1, 100, 1700000000),
            "b.bin": ln("a.bin"),
            "d/c.bin": reg(2, 50, 1700000005),
        }
    )
    root = tmp_path / "tree"
    materialize_tree(root, tree)
    assert (root / "a.bin").read_bytes() == tree.files["a.bin"].content.render()
    assert (root / "b.bin").read_bytes() == (root / "a.bin").read_bytes()
    state = fingerprint_tree(root)
    assert state.nontrivial_groups() == [("a.bin", "b.bin")]
    assert state.entries["a.bin"].inode_key == state.entries["b.bin"].inode_key
    assert state.entries["a.bin"].mtime_ns == 1700000000 * 1_000_000_000
    assert state.entries["d/c.bin"].mtime_ns == 1700000005 * 1_000_000_000
    assert state.entries["a.bin"].sha256 == hashlib.sha256((root / "a.bin").read_bytes()).hexdigest()
    assert state.total_bytes() == 150
    # Hard links really share one inode with nlink == 2.
    assert os.stat(root / "a.bin").st_nlink == 2


def test_materialize_fixture_and_corpus_document_roundtrip(tmp_path):
    fixture = make_fixture(
        fixture_id="split_links-99",
        source={"a": reg(1, 30, 1700000010), "b": reg(2, 40, 1700000011)},
        destination={"a": reg(3, 30, 1700000000), "b": ln("a"), "keep": ln("a")},
    )
    from linkrestore.materialize import materialize_fixture

    materialize_fixture(fixture, tmp_path / "src", tmp_path / "dst")
    assert not (tmp_path / "dst" / "keep").is_symlink()
    assert os.stat(tmp_path / "dst" / "keep").st_nlink == 3
    with pytest.raises(FileExistsError):
        materialize_fixture(fixture, tmp_path / "src2", tmp_path / "dst")

    from linkrestore.model import dump_corpus_document

    doc = dump_corpus_document([fixture], corpus_seed=5)
    parsed = parse_corpus_document(doc)
    assert parsed == [fixture]


def test_fixture_from_dict_rejects_unknown_fields_and_wrong_schema():
    fixture = make_fixture(
        fixture_id="merge_links-99", source={"a": reg(1, 10, 1)}, destination={"a": reg(2, 10, 1)}
    )
    data = fixture.to_dict()
    data["schema_version"] = 99
    with pytest.raises(FixtureError):
        Fixture.from_dict(data)
    data = fixture.to_dict()
    data["extra"] = True
    with pytest.raises(FixtureError):
        Fixture.from_dict(data)
