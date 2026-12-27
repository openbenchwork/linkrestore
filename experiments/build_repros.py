#!/usr/bin/env python3
"""Build minimized standalone shell reproductions into repros/.

Each target selects a representative failing fixture, minimizes it by running
the real adapter (bounded evaluation budget), and emits a self-contained POSIX
shell script that materializes the fixture, runs the real tool, and verifies
the target condition.  Running a script exits 0 when the condition is
observed and 1 when it is not.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from linkrestore.adapters import AdapterSpec, AdapterTools, build_adapters  # noqa: E402
from linkrestore.corpus import generate_corpus  # noqa: E402
from linkrestore.minimize import emit_repro_script, minimize_fixture  # noqa: E402
from linkrestore.model import Fixture  # noqa: E402
from linkrestore.runner import (  # noqa: E402
    ScratchManager,
    prepare_restic_templates,
    resolve_adapter_versions,
    run_case,
)
from linkrestore.tools import ToolMissing  # noqa: E402


@dataclass(frozen=True)
class ReproTarget:
    name: str
    adapter: str
    candidate_fixtures: tuple[str, ...]
    condition: str
    predicate: Callable[[dict[str, Any]], bool]
    max_evals: int = 10
    attempts: int = 1


def _first(status: str, finding: str) -> Callable[[dict[str, Any]], bool]:
    return lambda r: r["first_classification"] == status and r.get("first_finding") == finding


TARGETS = [
    ReproTarget(
        name="restic-0.19.1-zero-fill",
        adapter="restic-0.19.1-if-changed",
        candidate_fixtures=(
            "partial_change-08",
            "partial_change-09",
            "partial_change-10",
            "partial_change-07",
        ),
        condition="content_mismatch_zero_fill",
        predicate=_first("known_issue_22085", "restic-issue-22085-zero-fill"),
        max_evals=12,
        attempts=10,
    ),
    ReproTarget(
        name="restic-0.20.0-unchanged-hardlink-topology",
        adapter="restic-0.20.0-if-changed",
        candidate_fixtures=("unchanged_topology-10", "group_transforms-03", "mixed_nested-04"),
        condition="source_link_merged",
        predicate=_first("unexpected_divergence", "restic-unchanged-hardlink-topology"),
        max_evals=10,
    ),
    ReproTarget(
        name="restic-0.20.0-extra-link-mtime",
        adapter="restic-0.20.0-if-changed",
        candidate_fixtures=("unchanged_timestamps-04", "unchanged_timestamps-06"),
        condition="untouched_mtime_changed",
        predicate=_first("unsupported_semantics", "restic-extra-link-metadata-propagation"),
        max_evals=8,
    ),
    ReproTarget(
        name="rsync-documented-extra-link",
        adapter="rsync-hardlinks",
        candidate_fixtures=("unchanged_topology-10", "group_transforms-03"),
        condition="source_link_merged",
        predicate=_first("documented_limitation", "rsync-documented-extraneous-hardlinks"),
        max_evals=10,
    ),
    ReproTarget(
        name="rsync-inplace-untouched-corruption",
        adapter="rsync-hardlinks-inplace",
        candidate_fixtures=("untouched_extras-02", "untouched_extras-04", "split_with_extra_link-02"),
        condition="untouched_content_changed",
        predicate=lambda r: (
            r["first_classification"] == "documented_limitation"
            and "untouched_content_changed" in r.get("first_violation_types", [])
        ),
        max_evals=8,
    ),
    ReproTarget(
        name="tar-overwrite-inplace-hardlink",
        adapter="tar-overwrite",
        candidate_fixtures=("split_links-01", "content_swap-01"),
        condition="any_violation",
        predicate=_first("documented_limitation", "tar-overwrite-inplace"),
        max_evals=8,
    ),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=str(ROOT / "repros"))
    parser.add_argument("--runtime-dir", default=str(ROOT / ".runtime"))
    args = parser.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    fixtures = {f.id: f for f in generate_corpus()}
    specs = {s.name: s for s in build_adapters()}
    tools = AdapterTools(runtime_dir=Path(args.runtime_dir))
    targets = TARGETS
    needed_specs: list[AdapterSpec] = []
    for target in targets:
        spec = specs[target.adapter]
        if spec not in needed_specs:
            needed_specs.append(spec)
    try:
        for spec in needed_specs:
            if spec.family == "restic":
                tools.restic(spec.version or "")
            else:
                tools.system({"rsync": "rsync", "tar": "tar", "cp": "cp"}[spec.family])
    except ToolMissing as exc:
        print(f"missing tool: {exc}", file=sys.stderr)
        return 2
    versions = resolve_adapter_versions(needed_specs, tools)
    index_rows: list[str] = []
    try:
        with ScratchManager(Path(args.runtime_dir)) as scratch:
            prepare_restic_templates(needed_specs, tools, scratch)
            for target in targets:
                spec = specs[target.adapter]
                origin: Fixture | None = None
                origin_result: dict[str, Any] | None = None
                for candidate_id in target.candidate_fixtures:
                    fixture = fixtures[candidate_id]
                    result = run_case(
                        fixture,
                        spec,
                        tools,
                        scratch,
                        tool_version=versions[spec.name],
                        case_name=f"repro-probe--{spec.name}--{candidate_id}",
                    )
                    if target.predicate(result):
                        origin = fixture
                        origin_result = result
                        break
                if origin is None or origin_result is None:
                    print(f"target {target.name}: no candidate reproduced the predicate", file=sys.stderr)
                    return 1
                minimized = minimize_fixture(
                    origin,
                    spec,
                    tools,
                    scratch,
                    target.predicate,
                    max_evals=target.max_evals,
                    tool_version=versions[spec.name],
                )
                script = emit_repro_script(
                    minimized.fixture,
                    spec,
                    target.condition,
                    finding=origin_result.get("first_finding") or "",
                    classification=origin_result["first_classification"],
                    origin_fixture_id=origin.id,
                    minimization={
                        "evaluations": minimized.evaluations,
                        "initial_metric": minimized.initial_metric,
                        "final_metric": minimized.final_metric,
                    },
                    attempts=target.attempts,
                )
                script_path = out_dir / f"{target.name}.sh"
                script_path.write_text(script, encoding="utf-8")
                script_path.chmod(0o755)
                metadata = {
                    "name": target.name,
                    "adapter": spec.name,
                    "tool_version": versions[spec.name],
                    "condition": target.condition,
                    "origin_fixture_id": origin.id,
                    "origin_classification": origin_result["first_classification"],
                    "origin_finding": origin_result.get("first_finding"),
                    "origin_violations": origin_result.get("first_violation_types", []),
                    "attempts": target.attempts,
                    "minimization": minimized.to_dict(),
                }
                (out_dir / f"{target.name}.json").write_text(
                    json.dumps(metadata, indent=2, sort_keys=True) + "\n", encoding="utf-8"
                )
                accepted = len(minimized.accepted)
                print(
                    f"{target.name}: origin={origin.id} evals={minimized.evaluations} "
                    f"metric {minimized.initial_metric} -> {minimized.final_metric} "
                    f"({accepted} accepted changes)"
                )
                for change in minimized.accepted:
                    print(f"    {change['candidate']}")
                index_rows.append(
                    f"| `{target.name}.sh` | `{spec.name}` | `{origin.id}` | "
                    f"{minimized.evaluations} | {minimized.final_metric} | `{target.condition}` | "
                    f"{origin_result['first_classification']} / `{origin_result.get('first_finding')}` |"
                )
    except ToolMissing as exc:
        print(f"missing tool: {exc}", file=sys.stderr)
        return 2
    readme = [
        "# Minimized shell reproductions",
        "",
        "Generated by `uv run python experiments/build_repros.py` using the real tools through the",
        "linkrestore minimizer (greedy path removal and file-size reduction with a bounded evaluation",
        "budget). Each script is standalone POSIX sh plus `python3` (used only to materialize",
        "deterministic byte content and verify results), runs the real tool over a populated",
        "destination, and exits 0 when its target condition is observed.",
        "",
        "`restic-0.19.1-zero-fill.sh` tries up to 10 fresh run directories: restic chooses a",
        "random chunker polynomial at repository initialization, so chunk boundaries and the",
        "zero-fill manifestation vary between fresh repositories. The other scripts are",
        "deterministic single attempts.",
        "",
        "| Script | Adapter | Origin fixture | Minimizer evals | Final metric | Condition | Observed |",
        "|---|---|---|---|---|---|---|",
        *index_rows,
        "",
        "Run a script with the tool binary on `PATH`, or point at a pinned restic binary:",
        "",
        "```sh",
        "RESTIC_BIN=.runtime/tools/restic-0.19.1/restic sh repros/restic-0.19.1-zero-fill.sh",
        "RESTIC_BIN=.runtime/tools/restic-0.20.0/restic sh repros/restic-0.20.0-unchanged-hardlink-topology.sh",
        "sh repros/rsync-documented-extra-link.sh",
        "```",
        "",
        "Each script writes all state to a fresh `mktemp -d` directory and removes it on exit.",
        "The `*.json` files record the minimized fixture and minimization metrics.",
        "",
    ]
    (out_dir / "README.md").write_text("\n".join(readme), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
