# LinkRestore

[![CI](https://github.com/openbenchwork/linkrestore/actions/workflows/ci.yml/badge.svg)](https://github.com/openbenchwork/linkrestore/actions/workflows/ci.yml)

**Does restoring a backup onto a populated directory preserve file contents and hard-link relationships?**

A backup restored into an empty directory can succeed while the same backup restored over an existing filesystem produces wrong bytes, wrong lengths, wrong timestamps or the wrong inode-sharing structure. LinkRestore generates 100 deterministic combinations of source and pre-existing destination hard-link relationships, runs real tools locally in disposable directories, and verifies both restoration results.

It is a standalone Linux CLI/Python package (Apache-2.0). It is distinct from sibling project `treesame` (metadata fidelity into **empty** destinations): LinkRestore's variable is the populated destination state, especially inode-sharing structure and extra hard links to untouched files.

## Snapshot (v0.1.0)

- **100 fixtures** in 10 categories × 10 configurations (`fixtures/corpus.json`), deterministically generated from seed `20261119`.
- **9 adapters**: restic 0.19.1 and 0.20.0 (pinned Linux amd64 binaries, both `--overwrite if-changed` and `--overwrite always`), `rsync -a --hard-links`, `rsync -a --hard-links --inplace`, GNU `tar` default extraction, GNU `tar --overwrite`, and `cp -a`.
- **900 cases**, each restoring **twice** onto the same populated destination (**1,800 restore commands**), in 819.6 s (13.7 min) with a 10 GiB active-scratch cap (observed peak 33,818,624 bytes reserved / 33,562,624 bytes largest case directory).
- **Outcomes:** pass=705, documented_limitation=133, unsupported_semantics=16, known_issue_22085=10, unexpected_divergence=36, tool_error=0.
- **Gate:** `gate_passed: true` — all four pre-registered success criteria pass (S1–S4) and no kill criterion triggers (K1–K3); see [Gate result](#gate-result) and [`reports/gate.json`](reports/gate.json).
- **Checked-in evidence:** [`reports/summary.json`](reports/summary.json), [`reports/results.csv`](reports/results.csv), [`reports/matrix.md`](reports/matrix.md), [`reports/findings.md`](reports/findings.md), [`reports/environment.json`](reports/environment.json), [`reports/repeatability.json`](reports/repeatability.json), [`reports/upstream_survey.json`](reports/upstream_survey.json), [`reports/gate.json`](reports/gate.json), and six minimized scripts in [`repros/`](repros/README.md).

### Key findings

1. **restic #22085 reproduces on 0.19.1 and is absent on 0.20.0.** On 0.19.1, 5 of 10 `partial_change` fixtures (1 MiB–8 MiB, all destination files hard-linked to an untouched extra) produce zero-filled regions under both `--overwrite if-changed` and `--overwrite always`; the 4 KiB–512 KiB linked fixtures and the independent-destination 2 MiB and 8 MiB controls pass. On 0.20.0 all 10 pass under both modes on both restores. `--overwrite if-changed` leaves the damage in place on a second restore (all 5 corrupted fixtures stay corrupt), while `--overwrite always` repairs it on the second restore (5/5). The minimizer reduced the 8 MiB reproducer to **a 2 MiB file plus one hard link** (7 evaluations; `repros/restic-0.19.1-zero-fill.sh`). Note: restic picks a random chunker polynomial at `restic init`, so chunk boundaries and the exact subset/byte count of affected fixtures vary between fresh repositories; the matrix uses one fresh empty-password repository template per pinned restic version, and the repro script retries up to 10 fresh run directories (in local checks reproduction sometimes occurred only on attempt 4/10).
2. **Candidate undocumented behavior in restic 0.20.0 (also 0.19.1): pre-existing destination hard links are left merged when snapshot files are independent.** This occurs in 9 fixtures per restic adapter (36 cases across both versions and both overwrite modes: 9 per mode on 0.20.0), in the `unchanged_topology`, `group_transforms` and `mixed_nested` categories, when content, length and mtime already match. Bytes are correct but inode topology is wrong; rsync documents the analogous caveat for its own `--hard-links` mode, while default GNU tar and `cp -a` pass these fixtures. **Candidate; not maintainer-confirmed; no upstream issue was filed.**
3. **Restic metadata updates propagate through extra destination hard links.** 4 `unchanged_timestamps` fixtures per restic adapter (16 cases across versions and modes) change an untouched sibling's mtime when the destination file's bytes match but the snapshot mtime differs. Classified `unsupported_semantics` because the destination extra link is outside the snapshot model, and restic's docs do not call out this side effect.
4. **rsync and GNU tar caveats match their manuals.** `rsync-hardlinks` leaves extraneous destination links intact in 9 fixtures (documented in its manual); `rsync-hardlinks-inplace` has 63 documented cases (34 of which change the destination state again on a second restore); `tar-overwrite` has 61 documented cases. `tar-default` and `cp-archive` passed all 100 fixtures in every category.
5. **Second restores:** 39 of 900 cases changed logical destination state on the second restore — the 5 restic 0.19.1 `--overwrite always` zero-fill cases were repaired (0 repaired under `if-changed`), and 34 rsync `--inplace` cases changed again under the documented in-place caveat. The other 861 cases were idempotent.

Full narrative, counts, examples and limitations: [`reports/findings.md`](reports/findings.md) and [`docs/methodology.md`](docs/methodology.md).

## Gate result

Criteria were pre-registered in [`GATE.md`](GATE.md) before release and are
checked automatically by `uv run python experiments/check_gate.py` (CI runs
`--check`, which verifies `reports/gate.json` is fresh). Values below come from
[`reports/gate.json`](reports/gate.json):

| Criterion | Threshold (short) | Observed | Result |
|---|---|---|---|
| S1 reproduce #22085 + fixed absence | 0.19.1 adapters ≥1 zero-fill case each; 0.20.0 adapters 0 known/zero-fill and 10/10 partial-change pass; pinned hashes verified | 0.19.1: 5 known/zero-fill cases per mode; 0.20.0: 0 known/zero-fill, 10/10 pass first and second per mode; both pins match | PASS |
| S2 100 distinct configurations | 100 valid, unique fixtures, 10 categories × 10, byte-identical regeneration | 100 fixtures, 100 unique IDs/canonical docs, 10×10, regeneration identical | PASS |
| S3 repeatable on ≥2 tools | 2 independent real-tool runs over ≥20 cases, ≥2 families all identical; ≥2 families with ≥100 matrix cases | 42/42 compared cases identical across two runs; 4 families repeatable (cp, restic, rsync, tar); full matrix has 4 families with ≥100 cases | PASS |
| S4 non-historical undocumented/unsupported behavior on maintained release | ≥1 `unexpected_divergence`/`unsupported_semantics` case with non-#22085 finding on fixed 0.20.0 adapters; candidate caveat in findings | 26 cases on restic 0.20.0 (18 topology, 8 metadata propagation); caveat present | PASS |
| K1 historical bug only after ≥500 cases | triggered iff cases ≥500 and non-historical unexplained/unsupported = 0 | 900 cases; 52 non-historical unexplained/unsupported | not triggered |
| K2 all discrepancies documented limitations | triggered iff no `unexpected_divergence`/`unsupported_semantics` among non-pass cases | 195 non-pass; 52 unexplained/unsupported | not triggered |
| K3 upstream equivalent coverage | triggered iff bounded pinned restic v0.20.0 restorer-test survey finds equivalent topology test | 3 files / 30 tests surveyed (SHA-256 recorded), 0 equivalent topology tests, 1 #22085 regression test (`TestRestorerOverwriteHardlinkedPartial`) | not triggered |

## Quick start

```sh
uv sync --frozen

# Generate/check the deterministic corpus
uv run python experiments/generate_corpus.py --check

# Download pinned restic 0.19.1 and 0.20.0 into ignored .runtime/tools (SHA-256 verified)
uv run python experiments/setup_tools.py

# Offline tests (no external binaries needed)
uv run pytest -q -m "not live"

# Live tests: system tools, then pinned restic
uv run pytest -q -m "live and not restic"
uv run pytest -q -m "live and restic"

# Run one fixture, a category, or the full matrix
uv run linkrestore run --fixtures partial_change-08 \
  --adapters restic-0.19.1-if-changed,restic-0.20.0-if-changed \
  --out-dir .runtime/one

# Full checked-in report (~14 minutes, one worker, 10 GiB scratch cap)
uv run python experiments/run_matrix.py --out-dir reports --with-findings

# Regenerate minimized shell reproductions into repros/ (~1 minute)
uv run python experiments/build_repros.py

# Supporting evidence for the gate: repeatability subset (~1 minute),
# bounded upstream test survey (network), and gate evaluation
uv run python experiments/check_repeatability.py
uv run python experiments/survey_upstream.py
uv run python experiments/check_gate.py
uv run python experiments/check_gate.py --check
```

Requirements: Linux x86_64, Python ≥ 3.12, `uv`, and system `rsync`, GNU `tar`, GNU `cp` for the system adapters. Restic is downloaded from its GitHub releases and verified against pinned compressed and decompressed SHA-256 values. All scratch lives under ignored `.runtime/` (and `mktemp -d` for repro scripts); nothing touches real user data, services, ports or credentials.

## CLI and API

```text
linkrestore generate-corpus [--out fixtures/corpus.json] [--seed 20261119] [--check]
linkrestore list [--corpus fixtures/corpus.json] [--category NAME]
linkrestore tools install [--versions 0.19.1,0.20.0] [--runtime-dir .runtime] [--force]
linkrestore run [--corpus FILE] [--adapters all|restic|system|NAME,...]
                [--restic-versions 0.19.1,0.20.0] [--fixtures all|CATEGORY|ID,...]
                [--limit N] [--out-dir reports] [--runtime-dir .runtime]
                [--scratch-cap-gb 10] [--timeout 120] [--with-findings] [--quiet]
```

- The Python API mirrors the CLI: `linkrestore.model`, `materialize`, `grade`, `classify`, `adapters`, `runner` (`ScratchManager`, `run_case`, `run_suite`), `report`, `minimize`, `tools`.
- `run` exits non-zero on tool/setup failures (or tool errors); research divergences are reported, not treated as harness failures. `tool_error` is expected to be 0 in the checked-in matrix.
- Restic uses local repositories with an empty password (`--insecure-no-password`) in disposable scratch; `RESTIC_*` environment variables are stripped from child processes.

## Fixture language

A fixture is one JSON object with a `source` tree and a `destination` pre-state tree. Both use the same file language:

- **Content file:** deterministic bytes from
  `SHAKE256("linkrestore-pattern-v1:<seed>")` truncated to `size`, optional
  non-overlapping in-place `patches` (`offset` + `hex`), plus a whole-second
  `mtime`.
- **Hard link:** `{"link": "other-file"}` sharing the target's inode, bytes and
  mtime. Two independent content files can hold identical bytes and still be
  different inodes.
- **Untouched:** `untouched` must list exactly the destination paths absent from
  the source. A restore must leave their bytes, length, `mtime_ns` and inode
  unchanged; destination extras may also be hard-linked to source paths, which
  makes write-through corruption observable.

Validation rules, JSON Schema, a worked example and extension notes are in [`docs/fixture-language.md`](docs/fixture-language.md) and [`fixtures/schema/linkrestore-fixture.schema.json`](fixtures/schema/linkrestore-fixture.schema.json). Corpus categories: `split_links`, `merge_links`, `unchanged_topology`, `unchanged_timestamps`, `partial_change`, `untouched_extras`, `split_with_extra_link`, `group_transforms`, `content_swap`, `mixed_nested`.

## What each case verifies

For the first and second restore separately:

- every source path exists as a regular file with the expected length, SHA-256
  and mtime;
- source paths share inodes exactly when the source tree does (missing links are
  `source_link_split`; extra sharing is `source_link_merged`);
- every untouched destination path keeps identical bytes, length, `mtime_ns`
  and inode;
- no unexpected new path appears;
- the second restore's logical state (bytes, sizes, mtimes and canonical inode
  groups) is compared with the first restore.

Classification: `pass`, `documented_limitation` (rsync manual caveats; GNU tar
`--overwrite` in-place semantics), `unsupported_semantics` (destination state
outside the documented model), `known_issue_22085` (zero-fill signature on
restic < 0.20.0), `unexpected_divergence` (no documented basis), `tool_error`.
The full rubric, signature definition, scratch/locking model and minimizer
design are in [`docs/methodology.md`](docs/methodology.md).

## Prior art, success and kill criteria

**Prior art.** restic issue [#22085](https://github.com/restic/restic/issues/22085)
and its fix in restic [0.20.0](https://github.com/restic/restic/releases/tag/v0.20.0);
rsync manual sections for `--hard-links` and `--inplace`; GNU tar manual for
`--overwrite`; [Backup Bouncer](https://github.com/n8gray/Backup-Bouncer)
(macOS metadata suite), [restic-verify](https://github.com/Mariomarquezt/restic-verify),
and [backup-bench](https://github.com/deajan/backup-bench). A bounded check of
restic issues/PRs found #22321/#22327/#22334 (skipped hard-linked names under
`--overwrite never`/`if-newer`) and #3338 (feature request for pre-existing hard
links), but not this `if-changed`/`always` unchanged-content split case.
`treesame` covers empty-destination metadata fidelity; LinkRestore does not
duplicate those fixtures.

**Success criteria (proposal, adapted locally in `GATE.md`):** reproduce #22085
on the affected version and show its absence on the fixed release — met (S1);
publish 100 distinct source/destination configurations — met (S2); repeatable
results on at least two tools — met (S3: 42/42 cases identical across two runs
for cp, restic, rsync and tar); identify at least one previously untested
regression or consequential undocumented behavior in a maintained release —
candidate found (S4: restic 0.20.0 unchanged-content hard-link topology, plus
metadata propagation through extra hard links; bounded upstream survey records
no equivalent test in the three pinned restorer test files; not
maintainer-confirmed; external acceptance not required by the gate).

**Kill criteria (proposal):** the historical bug being the only meaningful
result after 500 configurations, all other discrepancies being documented
limitations, or existing upstream suites already providing equivalent coverage
— not triggered: 900 cases include a distinct candidate behavior in restic
0.20.0 beyond #22085, and no equivalent populated-destination topology suite was
found in the bounded search.

## Limitations

- Linux x86_64 local filesystems only; regular files, directories implied by
  paths, hard links and whole-second mtimes. No symlinks, sparse files,
  ownership, permissions, ACLs, xattrs, SELinux labels or directory mtimes.
- No crash/power-loss/interruption, remote/network repositories, concurrent
  writers or `--delete` restore modes.
- Adapter variants are a deliberate subset: rsync `-a --hard-links` and
  `--inplace`; restic `if-changed` and `always`; GNU tar default and
  `--overwrite`; `cp -a`. GNU tar `--unlink-first` failed on the `.` entry in a
  pre-run probe and was not included.
- Deterministic SHAKE-256 content means restic chunk boundaries are specific to
  these seeds, pinned releases and the repository's random chunker polynomial
  (chosen at `restic init`); the observed affected-size subset and zeroed-byte
  counts are not universal across fresh repositories. Live #22085 tests and the
  repro script retry fresh repositories; the repeatability subset uses restic
  fixtures whose outcomes do not depend on chunk boundaries.
- Classification is rule-based and depends on the documentation inspected;
  `unexpected_divergence` results are candidates, not upstream-confirmed bugs.
  No upstream issue or PR was filed automatically.
- The full checked-in 900-case run was produced on the development host; CI runs
  offline tests, the full 100-fixture matrix for system adapters, and a
  30-fixture (`partial_change`, `unchanged_topology`, `unchanged_timestamps`)
  matrix plus live tests and repro scripts per pinned restic version.

## Development and CI

- Source in `src/linkrestore/`, tests in `tests/` (`-m "not live"` offline;
  `live` and `restic` markers for real tools), experiment drivers in
  `experiments/`.
- CI (`.github/workflows/ci.yml`): `unit` (lint, corpus check, gate freshness
  check `check_gate.py --check`, offline tests, `uv build`), `live-system`
  (real rsync/tar/cp tests + full 100-fixture system matrix), `live-restic`
  matrix over 0.19.1 and 0.20.0 (pinned download with SHA-256 verification,
  live pytest tests, checked-in repro scripts, 30-fixture matrix subset).
- `AGENTS.md` documents project commands, invariants and gotchas; `CHANGELOG.md`
  records v0.1.0.

## License

Apache-2.0. See [`LICENSE`](LICENSE).
