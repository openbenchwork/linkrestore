# LinkRestore fixture language

A fixture is one JSON object describing a **source** tree and a **destination**
pre-state tree. The checked-in corpus lives in `fixtures/corpus.json`; the JSON
Schema is `fixtures/schema/linkrestore-fixture.schema.json`.

## Corpus document

```json
{
  "schema_version": 1,
  "corpus_seed": 20261119,
  "count": 100,
  "fixtures": [ /* fixture objects */ ]
}
```

Fixture IDs are `<category>-NN` (for example `partial_change-08`) and must be
unique. `experiments/generate_corpus.py` deterministically generates all 100
fixtures from `corpus_seed`; `--check` fails if the checked-in file differs.

## Fixture object

```json
{
  "schema_version": 1,
  "id": "split_links-01",
  "category": "split_links",
  "description": "human-readable summary",
  "seed": 123456,
  "source": { "files": { /* path -> file entry */ } },
  "destination": { "files": { /* path -> file entry */ } },
  "untouched": ["keep.bin"]
}
```

- `source.files` must be non-empty; `destination.files` may be any valid tree.
- `untouched` must list **exactly** the destination paths that are absent from
  the source (`dest paths - source paths`), without duplicates. Those paths are
  expected to survive a restore with identical bytes, length, `mtime_ns` and
  inode. A destination path may share an inode with a source path; that is a
  deliberate extra-link test.
- All paths are relative POSIX paths: no leading or trailing slash, no empty
  component, no `.` or `..`, no backslash, no NUL, length at most 240. A file
  path may not also be a parent directory of another file path.

### File entries

A file entry is either a content file or a hard link.

Content file:

```json
{
  "content": {
    "seed": 1592591043,
    "size": 2097152,
    "patches": [{ "offset": 1048576, "hex": "4348414e474544" }]
  },
  "mtime": 1700000107
}
```

- `content.seed`: non-negative integer.
- `content.size`: integer from 0 to 67,108,864 bytes (64 MiB).
- `content.patches` (optional): list of non-overlapping `{offset, hex}` patches;
  `offset >= 0`, `offset + len(bytes) <= size`, `hex` non-empty lowercase
  even-length hex. Patches are applied in offset order after generating the base
  bytes.
- `mtime`: integer whole seconds since the Unix epoch, `0 <= mtime <= 2^31 - 1`.

Base bytes are defined as:

```python
hashlib.shake_256(f"linkrestore-pattern-v1:{seed}".encode()).digest(size)
```

This is deterministic across platforms and Python versions.

Hard link:

```json
{ "link": "data.bin" }
```

- The target must exist in the same tree and must itself be a content file
  (link chains are rejected).
- The link has no content or mtime of its own; it shares the target's inode,
  bytes and mtime. Link groups are therefore "one content file plus its direct
  links".
- Two independent content files may render identical bytes and mtimes; they are
  separate inodes. This is how `unchanged_topology` fixtures distinguish byte
  equality from inode sharing.

## Validation

`Fixture.from_dict` / `Fixture.validate` enforce the rules above plus:

- `schema_version == 1`; unknown fields are rejected;
- `id` matches `^[a-z][a-z0-9_]*-\d{2}$` and starts with `category + "-"`;
- descriptions are non-empty; seeds are non-negative integers;
- every content recipe renders without error (so patches are in range);
- `untouched` paths are valid relative paths and exactly the destination-only
  paths.

`fixtures/corpus.json` is additionally checked for unique IDs, matching
`count`, and deterministic regeneration in CI.

## Example: source and populated destination

`partial_change-04` (abridged):

```json
{
  "id": "partial_change-04",
  "source": {
    "files": {
      "data.bin": {
        "content": {
          "seed": 1592590639,
          "size": 1048576,
          "patches": [{ "offset": 524288, "hex": "4348414e474544" }]
        },
        "mtime": 1700000103
      }
    }
  },
  "destination": {
    "files": {
      "data.bin": {
        "content": { "seed": 1592590639, "size": 1048576 },
        "mtime": 1700000000
      },
      "keep.bin": { "link": "data.bin" }
    }
  },
  "untouched": ["keep.bin"]
}
```

The destination has `data.bin` and an untouched `keep.bin` sharing one inode,
holding the pre-change bytes. The source holds the patched bytes with a newer
mtime and expects `data.bin` alone. A correct restore replaces `data.bin`
without altering `keep.bin`.

## Using the corpus

```sh
uv run linkrestore generate-corpus --check
uv run linkrestore list --category partial_change
uv run linkrestore run --fixtures partial_change-08 --adapters restic-0.20.0-if-changed --out-dir .runtime/one
```

From Python:

```python
from linkrestore.model import load_corpus
from linkrestore.materialize import materialize_fixture, fingerprint_tree

fixture = next(f for f in load_corpus("fixtures/corpus.json") if f.id == "split_links-01")
materialize_fixture(fixture, "/tmp/lr-src", "/tmp/lr-dst")
state = fingerprint_tree("/tmp/lr-dst")
```

## Adding fixtures

Add a builder or variant to `src/linkrestore/corpus.py` (keeping deterministic
ordering and seeds), regenerate `fixtures/corpus.json`, and run the full matrix
again. Do not hand-edit generated reports; regenerate them with
`experiments/run_matrix.py`.
