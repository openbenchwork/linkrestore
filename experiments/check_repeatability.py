#!/usr/bin/env python3
"""Run a representative subset twice with real tools and record repeatability.

Writes ``reports/repeatability.json`` with an outcome signature comparison for
each fixture/adapter pair across two independent runs (fresh scratch, fresh
repositories). Restic outcomes use fixtures whose result is independent of the
per-repository random chunker polynomial; the #22085 partial-change fixture is
kept in the system-tool subset only. Numeric zero-filled byte counts are
deliberately excluded from the signature; classifications, violation types,
inode-topology findings and state-change flags are included.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from linkrestore.adapters import AdapterTools, build_adapters, select_adapters  # noqa: E402
from linkrestore.corpus import generate_corpus  # noqa: E402
from linkrestore.runner import ScratchManager, run_suite  # noqa: E402

# Deterministic restic outcomes are compared here. partial_change-08 is kept
# in the system subset only, because restic's random per-repository chunker
# polynomial makes #22085 expression depend on fresh repository initialization.
RESTIC_FIXTURES = [
    "split_links-01",
    "unchanged_topology-10",
    "unchanged_timestamps-04",
    "untouched_extras-02",
]
SYSTEM_FIXTURES = [
    "split_links-01",
    "unchanged_topology-10",
    "unchanged_timestamps-04",
    "partial_change-08",
    "untouched_extras-02",
    "mixed_nested-04",
]
RESTIC_ADAPTERS = "restic-0.19.1-if-changed,restic-0.19.1-always,restic-0.20.0-if-changed"
SYSTEM_ADAPTERS = "system"


def outcome_signature(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "classification": result["classification"],
        "finding": result["finding"],
        "first_classification": result["first_classification"],
        "second_classification": result["second_classification"],
        "first_violation_types": result["first_violation_types"],
        "second_violation_types": result["second_violation_types"],
        "second_restore_state_changed": result["second_restore_state_changed"],
        "changed_paths_second": result["changed_paths_second"],
        "first_zero_fill_signature": result["first_zero_fill_signature"],
        "second_zero_fill_signature": result["second_zero_fill_signature"],
        "first_extra_link_retained": result["first_extra_link_retained"],
        "second_extra_link_retained": result["second_extra_link_retained"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", default=str(ROOT / ".runtime"))
    parser.add_argument("--out", default=str(ROOT / "reports" / "repeatability.json"))
    args = parser.parse_args()
    fixtures = {f.id: f for f in generate_corpus()}
    all_specs = build_adapters()
    restic_adapters = select_adapters(all_specs, RESTIC_ADAPTERS)
    system_adapters = select_adapters(all_specs, SYSTEM_ADAPTERS)
    tools = AdapterTools(runtime_dir=Path(args.runtime_dir))
    plan = [
        (restic_adapters, [fixtures[fid] for fid in RESTIC_FIXTURES]),
        (system_adapters, [fixtures[fid] for fid in SYSTEM_FIXTURES]),
    ]
    started = time.monotonic()
    rounds: list[dict[tuple[str, str], dict[str, Any]]] = []
    tool_versions: dict[str, str] = {}
    for round_index in (1, 2):
        round_signatures: dict[tuple[str, str], dict[str, Any]] = {}
        with ScratchManager(Path(args.runtime_dir)) as scratch:
            for adapters, selected_fixtures in plan:
                results = run_suite(selected_fixtures, adapters, tools, scratch, timeout=120.0)
                for result in results:
                    key = (result["fixture_id"], result["adapter"])
                    round_signatures[key] = outcome_signature(result)
                    tool_versions[result["adapter"]] = result["tool_version"]
        rounds.append(round_signatures)
        print(
            f"round {round_index}: {len(round_signatures)} cases in {time.monotonic() - started:.1f}s so far",
            flush=True,
        )
    keys = sorted(set(rounds[0]) | set(rounds[1]))
    adapter_family = {spec.name: spec.family for spec in (*restic_adapters, *system_adapters)}
    differences: list[dict[str, Any]] = []
    by_family_cases: dict[str, int] = defaultdict(int)
    by_family_identical: dict[str, int] = defaultdict(int)
    compared: list[dict[str, Any]] = []
    for key in keys:
        fixture_id, adapter_name = key
        family = adapter_family[adapter_name]
        by_family_cases[family] += 1
        first = rounds[0].get(key)
        second = rounds[1].get(key)
        identical = first == second and first is not None
        if identical:
            by_family_identical[family] += 1
        else:
            differences.append(
                {
                    "fixture_id": fixture_id,
                    "adapter": adapter_name,
                    "round_1": first,
                    "round_2": second,
                }
            )
        compared.append({"fixture_id": fixture_id, "adapter": adapter_name, "identical": identical})
    by_family = {
        family: {
            "cases_compared": by_family_cases[family],
            "identical": by_family_identical.get(family, 0),
            "differences": by_family_cases[family] - by_family_identical.get(family, 0),
            "repeatable": by_family_identical.get(family, 0) == by_family_cases[family] > 0,
        }
        for family in sorted(by_family_cases)
    }
    families_with_repeatable_cases = [f for f, entry in by_family.items() if entry["repeatable"]]
    document = {
        "schema_version": 1,
        "generated_by": "experiments/check_repeatability.py",
        "rounds": 2,
        "cases_per_round": len(rounds[0]),
        "cases_compared": len(keys),
        "restic_fixtures": RESTIC_FIXTURES,
        "system_fixtures": SYSTEM_FIXTURES,
        "adapters": sorted(adapter_family),
        "tool_versions": tool_versions,
        "duration_s": round(time.monotonic() - started, 1),
        "comparison_scope": "outcome signature: classifications, finding, violation types, zero-fill flag, second-restore state-change/changed paths, extra-link-retained flags; excludes numeric zero-filled byte counts",
        "all_identical": not differences and len(keys) == len(rounds[0]) == len(rounds[1]),
        "identical_cases": sum(1 for item in compared if item["identical"]),
        "differences": differences,
        "by_family": by_family,
        "families_with_repeatable_cases": families_with_repeatable_cases,
        "cases": compared,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"wrote {out}: cases_compared={document['cases_compared']} identical={document['identical_cases']} "
        f"families_repeatable={families_with_repeatable_cases}"
    )
    return 0 if document["families_with_repeatable_cases"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
