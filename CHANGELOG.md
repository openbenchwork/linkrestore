# Changelog

All notable changes to LinkRestore are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## v0.1.0 — 2026-12-27

First public release: populated-destination restore and hard-link test harness.

### Added

- Declarative fixture language for source trees and populated destination
  pre-states: deterministic SHAKE-256 content recipes with in-place patches,
  whole-second mtimes, hard-link groups, designated untouched extras, JSON
  Schema and a validator. See `docs/fixture-language.md`.
- Deterministic 100-fixture corpus (10 categories × 10 configurations):
  `split_links`, `merge_links`, `unchanged_topology`, `unchanged_timestamps`,
  `partial_change` (4 KiB–8 MiB sweep), `untouched_extras`,
  `split_with_extra_link`, `group_transforms`, `content_swap`, `mixed_nested`.
- Real adapters executed in disposable directories under ignored `.runtime/`:
  - restic 0.19.1 and 0.20.0 (`restore --target dst --overwrite if-changed` and
    `--overwrite always`), Linux amd64 binaries pinned by URL and SHA-256;
  - `rsync -a --hard-links` and `rsync -a --hard-links --inplace`;
  - GNU `tar` default extraction and `--overwrite`;
  - GNU `cp -a`.
- Verification of file bytes and lengths, source mtimes, source inode-sharing
  groups, unexpected changes to untouched files (content, mtime, inode),
  unexpected paths, and second-restore idempotence (two restores per case).
- Rule-based classification into `pass`, `documented_limitation`,
  `unsupported_semantics`, `known_issue_22085`, `unexpected_divergence` and
  `tool_error`, with finding keys and citations.
- Scratch manager with `flock` single-worker lock, 10 GiB active reservation
  cap, per-case `TMPDIR`/`HOME`, and cleanup; leftover directories from
  interrupted runs are removed on entry.
- Bounded greedy minimizer and standalone POSIX-sh reproduction emitter;
  six checked-in minimized scripts in `repros/` with JSON metadata.
- JSON/CSV/Markdown reporting (`reports/summary.json`, `reports/results.csv`,
  `reports/matrix.md`, generated `reports/findings.md`,
  `reports/environment.json`) and CLI (`generate-corpus`, `list`, `tools
  install`, `run`).
- Offline and live pytest suites (real rsync/tar/cp and pinned restic), ruff,
  `uv` lockfile, `uv build`, and GitHub Actions CI with unit, full system-tool
  matrix, and per-version restic live jobs.
- Pre-registered gate (`GATE.md`), offline gate evaluator
  `experiments/check_gate.py`, `reports/gate.json` (gate_passed true),
  repeatability evidence (`experiments/check_repeatability.py`,
  `reports/repeatability.json`: 42/42 cases identical across two runs for four
  tool families), and bounded upstream test survey
  (`experiments/survey_upstream.py`, `reports/upstream_survey.json`).

### Findings at v0.1.0 (full 100 × 9 matrix, see `reports/findings.md`)

Outcomes: pass=705, documented_limitation=133, unsupported_semantics=16,
known_issue_22085=10, unexpected_divergence=36, tool_error=0.

- Reproduced restic issue #22085 on 0.19.1 under both `--overwrite if-changed`
  and `--overwrite always` (5 of 10 `partial_change` fixtures per mode, 1 MiB–8
  MiB linked files); confirmed absence on 0.20.0 (10/10 pass on both modes and
  both restores). `if-changed` does not repair the corruption on a second
  restore; `always` repairs all 5 cases. Minimized repro is a 2 MiB file plus one
  hard link. Because restic chooses a random chunker polynomial at repository
  init, the affected subset/zeroed bytes vary between fresh repositories; the
  repro script retries up to 10 fresh run directories and live #22085 tests
  retry fresh initializations.
- Candidate undocumented behavior in restic 0.20.0 (also 0.19.1): pre-existing
  destination hard links between snapshot files that are independent in the
  snapshot are left merged when content and mtime already match (9 fixtures per
  adapter/mode; 36 cases total). Candidate; not maintainer-confirmed; no
  upstream issue filed.
- Restic metadata updates propagate through extra destination hard links and
  change an untouched sibling's mtime (4 fixtures per adapter; 16 cases;
  classified `unsupported_semantics`).
- rsync `--hard-links` leaves extraneous destination hard links intact when
  content is unchanged (9 documented cases); rsync `--inplace` (63 documented
  cases, 34 changing state again on a second restore) and GNU tar `--overwrite`
  (61 documented cases) write through shared destination inodes. Default GNU tar
  extraction and `cp -a` passed all 100 fixtures.
- Gate: S1–S4 passed; K1–K3 not triggered.
