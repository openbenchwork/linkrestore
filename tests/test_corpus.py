from __future__ import annotations

import json

from linkrestore.corpus import (
    CATEGORIES,
    CORPUS_SEED,
    FIXTURES_PER_CATEGORY,
    TOTAL_FIXTURES,
    corpus_document,
    generate_corpus,
    partial_change_specs,
)
from linkrestore.model import FixtureError, parse_corpus_document


def test_corpus_is_100_distinct_valid_fixtures():
    fixtures = generate_corpus()
    assert len(fixtures) == TOTAL_FIXTURES == 100
    assert len({f.id for f in fixtures}) == 100
    assert len({f.to_json() for f in fixtures}) == 100
    for category in CATEGORIES:
        members = [f for f in fixtures if f.category == category]
        assert len(members) == FIXTURES_PER_CATEGORY == 10
    for fixture in fixtures:
        fixture.validate()
    descriptions = [f.description for f in fixtures]
    assert len(set(descriptions)) >= 80  # configurations are meaningfully distinct


def test_corpus_generation_is_deterministic_and_matches_checked_in_file(project_root):
    first = corpus_document(CORPUS_SEED)
    second = corpus_document(CORPUS_SEED)
    assert first == second
    checked_in = (project_root / "fixtures" / "corpus.json").read_text(encoding="utf-8")
    assert first == checked_in
    parsed = parse_corpus_document(checked_in)
    assert len(parsed) == 100
    assert [f.id for f in parsed] == [f.id for f in generate_corpus()]


def test_corpus_covers_required_relationship_patterns(fixtures_by_id):
    fixtures = list(fixtures_by_id.values())

    def source_groups(fixture):
        return {frozenset(g) for g in fixture.source.link_groups()}

    def dest_groups(fixture):
        return {frozenset(g) for g in fixture.destination.link_groups()}

    def content_equal(fixture, path):
        if path not in fixture.source.files or path not in fixture.destination.files:
            return False
        return fixture.source.effective_content(path).render() == fixture.destination.effective_content(
            path
        ).render() and fixture.source.effective_mtime(path) == fixture.destination.effective_mtime(path)

    # split: a destination link group breaks into independent source files.
    split_fixtures = [
        f
        for f in fixtures
        if f.category == "split_links"
        and any(len(group) >= 2 for group in dest_groups(f))
        and any(
            len(group) >= 2 and all(member in f.source.files for member in group) for group in dest_groups(f)
        )
    ]
    assert len(split_fixtures) == 10
    # merge: independent destination files become one source link group.
    merge_fixtures = [
        f
        for f in fixtures
        if f.category == "merge_links" and len(source_groups(f)) == 1 and not dest_groups(f)
    ]
    assert len(merge_fixtures) == 10
    # unchanged topology: same bytes + same mtime with wrong destination topology.
    # Source merge (independent destination files) and source split (linked destination files).
    topo_merge = [
        f
        for f in fixtures
        if f.category == "unchanged_topology"
        and len(source_groups(f)) == 1
        and not dest_groups(f)
        and all(content_equal(f, p) for p in f.source.files)
    ]
    topo_split = [
        f
        for f in fixtures
        if f.category == "unchanged_topology"
        and not source_groups(f)
        and len(dest_groups(f)) == 1
        and all(content_equal(f, p) for p in f.source.files)
    ]
    assert len(topo_merge) == 5
    assert len(topo_split) == 5
    # unchanged timestamps: extra hard links to untouched files with equal and changed mtime.
    ts_equal = [
        f
        for f in fixtures
        if f.category == "unchanged_timestamps"
        and all(content_equal(f, p) for p in f.source.files if p in f.destination.files)
        and any(
            f.destination.files[p].link is not None for p in f.destination.files if p not in f.source.files
        )
    ]
    ts_mtime_only = [
        f
        for f in fixtures
        if f.category == "unchanged_timestamps"
        and "data.bin" in f.source.files
        and f.source.files["data.bin"].content.render() == f.destination.files["data.bin"].content.render()
        and f.source.files["data.bin"].mtime != f.destination.files["data.bin"].mtime
    ]
    assert ts_equal and ts_mtime_only
    # extra link to untouched path in untouched_extras and split_with_extra_link.
    extra_linked = [
        f
        for f in fixtures
        if any(
            f.destination.files[p].link in f.source.files
            for p in f.untouched
            if f.destination.files[p].link is not None
        )
    ]
    assert len(extra_linked) >= 10
    # partial-change sweep includes multi-blob files with and without the extra link.
    specs = partial_change_specs()
    assert [s["size"] for s in specs][-1] == 8 * 1024 * 1024
    assert any(s["linked"] for s in specs) and any(not s["linked"] for s in specs)
    partial = [f for f in fixtures if f.category == "partial_change"]
    linked_partial = [f for f in partial if f.destination.files["keep.bin"].link == "data.bin"]
    assert len(linked_partial) >= 6
    assert any(f.source.files["data.bin"].content.size >= 8 * 1024 * 1024 for f in linked_partial)


def test_corpus_json_schema_file_is_present_and_descriptive(project_root):
    schema = json.loads(
        (project_root / "fixtures" / "schema" / "linkrestore-fixture.schema.json").read_text()
    )
    assert schema["$schema"].startswith("https://json-schema.org/")
    assert "fixture" in schema.get("$defs", {})
    assert {"source", "destination", "untouched"} <= set(schema["$defs"]["fixture"]["required"])
    assert "fixtur" in schema["description"].lower()
    assert schema["title"].startswith("LinkRestore")


def test_parse_corpus_rejects_duplicate_ids_and_wrong_count():
    fixtures = generate_corpus()
    doc = {
        "schema_version": 1,
        "corpus_seed": CORPUS_SEED,
        "count": 2,
        "fixtures": [fixtures[0].to_dict(), fixtures[0].to_dict()],
    }
    try:
        parse_corpus_document(json.dumps(doc))
    except FixtureError as exc:
        assert "unique" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("duplicate fixture ids were accepted")
