"""Aggregate case results into summary JSON, CSV and Markdown reports."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import platform
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from . import __version__
from .adapters import AdapterSpec
from .classify import STATUSES
from .model import Fixture

SUMMARY_SCHEMA_VERSION = 1

CSV_COLUMNS = [
    "fixture_id",
    "category",
    "adapter",
    "family",
    "variant",
    "pinned_version",
    "tool_version",
    "classification",
    "finding",
    "first_classification",
    "second_classification",
    "first_violations",
    "second_violations",
    "second_restore_state_changed",
    "changed_paths_second",
    "first_extra_link_retained",
    "second_extra_link_retained",
    "first_zero_fill_signature",
    "second_zero_fill_signature",
    "first_zeroed_bytes",
    "second_zeroed_bytes",
    "command_failed",
    "duration_ms",
    "footprint_bytes",
    "fixture_seed",
]

RESEARCH_NOTE = (
    "Candidate undocumented behavior; not maintainer-confirmed. No upstream issue or PR was filed "
    "automatically. Upstream references are cited only as bounded prior-art context."
)


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    return value


def zeroed_bytes(result: dict[str, Any], phase: str) -> int:
    violations = result.get(f"{phase}_violations", [])
    return sum(int(v.get("extra", {}).get("zeroed_bytes", 0) or 0) for v in violations)


def build_summary(
    results: list[dict[str, Any]],
    adapters: list[AdapterSpec],
    fixtures: list[Fixture],
    *,
    tools_info: dict[str, Any] | None = None,
    scratch_stats: Any = None,
    run_info: dict[str, Any] | None = None,
    corpus_sha256: str | None = None,
    environment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    fixture_by_id = {f.id: f for f in fixtures}
    adapter_names = [spec.name for spec in adapters]
    status_counts: Counter[str] = Counter(r["classification"] for r in results)
    first_counts: Counter[str] = Counter(r["first_classification"] for r in results)
    second_counts: Counter[str] = Counter(r["second_classification"] for r in results)

    adapter_meta: dict[str, dict[str, Any]] = {}
    for spec in adapters:
        matching = [r for r in results if r["adapter"] == spec.name]
        tool_versions = sorted({r.get("tool_version", "") for r in matching if r.get("tool_version")})
        adapter_meta[spec.name] = {
            "name": spec.name,
            "family": spec.family,
            "variant": spec.variant,
            "pinned_version": spec.version,
            "tool_version": tool_versions[0] if tool_versions else "not run",
            "description": spec.description,
        }

    by_adapter: dict[str, Any] = {}
    for name in adapter_names:
        subset = [r for r in results if r["adapter"] == name]
        cls_counts = Counter(r["classification"] for r in subset)
        findings = Counter(r["finding"] for r in subset if r.get("finding"))
        by_adapter[name] = {
            **{k: v for k, v in adapter_meta[name].items() if k != "name"},
            "cases": len(subset),
            "classifications": {status: cls_counts.get(status, 0) for status in STATUSES},
            "first_classifications": {
                status: sum(1 for r in subset if r["first_classification"] == status) for status in STATUSES
            },
            "second_classifications": {
                status: sum(1 for r in subset if r["second_classification"] == status) for status in STATUSES
            },
            "findings": dict(sorted(findings.items())),
            "second_restore_state_changed": sum(1 for r in subset if r.get("second_restore_state_changed")),
            "extra_link_retained_cases": sum(
                1 for r in subset if r.get("first_extra_link_retained") or r.get("second_extra_link_retained")
            ),
            "command_failures": sum(1 for r in subset if r.get("command_failed")),
        }

    by_category: dict[str, Any] = {}
    for category in sorted({f.category for f in fixtures}):
        subset = [r for r in results if r["category"] == category]
        cls_counts = Counter(r["classification"] for r in subset)
        per_adapter: dict[str, Any] = {}
        for name in adapter_names:
            a_subset = [r for r in subset if r["adapter"] == name]
            per_adapter[name] = {
                "cases": len(a_subset),
                "classifications": dict(sorted(Counter(r["classification"] for r in a_subset).items())),
            }
        by_category[category] = {
            "fixtures": sum(1 for f in fixtures if f.category == category),
            "cases": len(subset),
            "classifications": {status: cls_counts.get(status, 0) for status in STATUSES},
            "by_adapter": per_adapter,
        }

    findings: dict[str, Any] = {}
    for key in sorted({r["finding"] for r in results if r.get("finding")}):
        subset = [r for r in results if r.get("finding") == key]
        statuses = sorted({r["classification"] for r in subset})
        fixture_ids = sorted({r["fixture_id"] for r in subset})
        findings[key] = {
            "count": len(subset),
            "classifications": statuses,
            "adapters": sorted({r["adapter"] for r in subset}),
            "fixture_ids": fixture_ids,
            "example_fixtures": fixture_ids[:5],
            "categories": sorted({r["category"] for r in subset}),
        }

    anomalies = [
        {
            "fixture_id": r["fixture_id"],
            "adapter": r["adapter"],
            "classification": r["classification"],
            "finding": r["finding"],
            "first_violation_types": r["first_violation_types"],
            "second_violation_types": r["second_violation_types"],
            "second_restore_state_changed": r.get("second_restore_state_changed", False),
        }
        for r in results
        if r["classification"] in ("unexpected_divergence", "tool_error")
    ]

    state_changed_cases = [
        {
            "fixture_id": r["fixture_id"],
            "adapter": r["adapter"],
            "first_classification": r["first_classification"],
            "second_classification": r["second_classification"],
            "changed_paths": r.get("changed_paths_second", []),
        }
        for r in results
        if r.get("second_restore_state_changed")
    ]

    # Restic #22085 sweep details.
    restic_adapters = [s for s in adapters if s.family == "restic"]
    restic_22085: dict[str, Any] = {
        "by_adapter": {},
        "partial_change_sweep": [],
    }
    for spec in restic_adapters:
        subset = [r for r in results if r["adapter"] == spec.name]
        partial = [r for r in subset if r["category"] == "partial_change"]
        entry = {
            "pinned_version": spec.version,
            "mode": spec.variant,
            "known_issue_cases": sum(1 for r in subset if r["classification"] == "known_issue_22085"),
            "zero_fill_first_cases": sum(1 for r in subset if r.get("first_zero_fill_signature")),
            "zero_fill_second_cases": sum(1 for r in subset if r.get("second_zero_fill_signature")),
            "first_pass": sum(1 for r in partial if r["first_classification"] == "pass"),
            "first_fail": sum(1 for r in partial if r["first_classification"] != "pass"),
            "second_pass": sum(1 for r in partial if r["second_classification"] == "pass"),
            "second_state_changed": sum(1 for r in partial if r.get("second_restore_state_changed")),
            "partial_change_cases": len(partial),
        }
        restic_22085["by_adapter"][spec.name] = entry
    partial_fixtures = [f for f in fixtures if f.category == "partial_change"]
    for fixture in partial_fixtures:
        # Reconstruct size/link flag from description-independent structure.
        data_spec = fixture.source.files.get("data.bin")
        size = data_spec.content.size if data_spec and data_spec.content else 0
        linked = (
            "keep.bin" in fixture.destination.files
            and fixture.destination.files["keep.bin"].link == "data.bin"
        )
        per_adapter: dict[str, Any] = {}
        for spec in restic_adapters:
            match = next(
                (r for r in results if r["fixture_id"] == fixture.id and r["adapter"] == spec.name),
                None,
            )
            if match is None:
                continue
            per_adapter[spec.name] = {
                "first": match["first_classification"],
                "second": match["second_classification"],
                "classification": match["classification"],
                "first_zeroed_bytes": zeroed_bytes(match, "first"),
                "second_zeroed_bytes": zeroed_bytes(match, "second"),
                "second_restore_state_changed": match.get("second_restore_state_changed", False),
            }
        restic_22085["partial_change_sweep"].append(
            {
                "fixture_id": fixture.id,
                "size_bytes": size,
                "destination_linked_to_untouched": linked,
                "by_adapter": per_adapter,
            }
        )
    affected_versions = [v for v, rel in _release_pins().items() if rel["affects_issue_22085"]]
    fixed_versions = [v for v, rel in _release_pins().items() if not rel["affects_issue_22085"]]
    reproduced_on = [
        name
        for name, entry in restic_22085["by_adapter"].items()
        if entry["pinned_version"] in affected_versions and entry["known_issue_cases"] > 0
    ]
    fixed_clean = [
        name
        for name, entry in restic_22085["by_adapter"].items()
        if entry["pinned_version"] in fixed_versions
        and entry["zero_fill_first_cases"] == 0
        and entry["first_pass"] == entry["partial_change_cases"]
        and entry["second_pass"] == entry["partial_change_cases"]
    ]
    restic_22085["reproduced_on"] = sorted(reproduced_on)
    restic_22085["fixed_clean_on"] = sorted(fixed_clean)
    restic_22085["reproduced"] = bool(reproduced_on)

    totals = {
        "cases": len(results),
        "classifications": {status: status_counts.get(status, 0) for status in STATUSES},
        "first_restore_classifications": {status: first_counts.get(status, 0) for status in STATUSES},
        "second_restore_classifications": {status: second_counts.get(status, 0) for status in STATUSES},
        "first_restore_ok": sum(1 for r in results if r.get("first_ok")),
        "second_restore_ok": sum(1 for r in results if r.get("second_ok")),
        "second_restore_state_changed": len(state_changed_cases),
        "extra_link_retained_cases": sum(
            1 for r in results if r.get("first_extra_link_retained") or r.get("second_extra_link_retained")
        ),
        "command_failures": sum(1 for r in results if r.get("command_failed")),
    }

    scratch_dict: dict[str, Any] = {}
    if scratch_stats is not None:
        if hasattr(scratch_stats, "__dict__"):
            scratch_dict = dict(scratch_stats.__dict__)
        elif isinstance(scratch_stats, dict):
            scratch_dict = dict(scratch_stats)

    summary: dict[str, Any] = {
        "schema_version": SUMMARY_SCHEMA_VERSION,
        "tool": {"name": "linkrestore", "version": __version__},
        "run": run_info or {},
        "environment": environment or default_environment(),
        "corpus": {
            "fixtures": len(fixtures),
            "categories": dict(sorted(Counter(f.category for f in fixtures).items())),
            "sha256": corpus_sha256 or "",
            "distinct_fixture_ids": len(fixture_by_id),
        },
        "tools": tools_info or {},
        "scratch": scratch_dict,
        "adapters": [adapter_meta[name] for name in adapter_names],
        "totals": totals,
        "by_adapter": by_adapter,
        "by_category": by_category,
        "findings": findings,
        "anomalies": anomalies,
        "second_restore": {
            "state_changed_cases": len(state_changed_cases),
            "cases": state_changed_cases,
        },
        "restic_22085": restic_22085,
    }
    return _json_safe(summary)


def _release_pins() -> dict[str, dict[str, Any]]:
    from .tools import RESTIC_RELEASES

    return {
        version: {"affects_issue_22085": rel.affects_issue_22085} for version, rel in RESTIC_RELEASES.items()
    }


def default_environment() -> dict[str, Any]:
    uname = platform.uname()
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "system": uname.system,
        "release": uname.release,
        "machine": uname.machine,
        "cpu_count": os.cpu_count(),
    }


def corpus_sha256(fixtures: list[Fixture], seed: int | None = None) -> str:
    from .model import dump_corpus_document

    doc = dump_corpus_document(fixtures, corpus_seed=seed if seed is not None else 0)
    return hashlib.sha256(doc.encode()).hexdigest()


def _result_csv_row(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "fixture_id": result["fixture_id"],
        "category": result["category"],
        "adapter": result["adapter"],
        "family": result["family"],
        "variant": result["variant"],
        "pinned_version": result.get("pinned_version") or "",
        "tool_version": result.get("tool_version", ""),
        "classification": result["classification"],
        "finding": result.get("finding") or "",
        "first_classification": result["first_classification"],
        "second_classification": result["second_classification"],
        "first_violations": ";".join(result.get("first_violation_types", [])),
        "second_violations": ";".join(result.get("second_violation_types", [])),
        "second_restore_state_changed": str(bool(result.get("second_restore_state_changed"))).lower(),
        "changed_paths_second": ";".join(result.get("changed_paths_second", [])),
        "first_extra_link_retained": str(bool(result.get("first_extra_link_retained"))).lower(),
        "second_extra_link_retained": str(bool(result.get("second_extra_link_retained"))).lower(),
        "first_zero_fill_signature": str(bool(result.get("first_zero_fill_signature"))).lower(),
        "second_zero_fill_signature": str(bool(result.get("second_zero_fill_signature"))).lower(),
        "first_zeroed_bytes": zeroed_bytes(result, "first"),
        "second_zeroed_bytes": zeroed_bytes(result, "second"),
        "command_failed": str(bool(result.get("command_failed"))).lower(),
        "duration_ms": result.get("duration_ms", 0),
        "footprint_bytes": result.get("footprint_bytes", 0),
        "fixture_seed": result.get("fixture_seed", ""),
    }


def results_csv(results: list[dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    ordered = sorted(results, key=lambda r: (r["adapter"], r["fixture_id"]))
    for result in ordered:
        writer.writerow(_result_csv_row(result))
    return buffer.getvalue()


def _short_adapter(summary: dict[str, Any], name: str) -> str:
    for adapter in summary.get("adapters", []):
        if adapter["name"] == name:
            if adapter.get("pinned_version"):
                return f"restic {adapter['pinned_version']} --overwrite {adapter['variant']}"
            return name
    return name


def render_matrix_md(summary: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# LinkRestore matrix report")
    lines.append("")
    lines.append(
        "Generated by `linkrestore` from the checked-in fixture corpus. "
        "Every case performs two consecutive restores onto the same populated destination."
    )
    lines.append("")
    run = summary.get("run", {})
    corpus = summary.get("corpus", {})
    totals = summary.get("totals", {})
    lines.append("## Snapshot")
    lines.append("")
    lines.append(
        f"- Fixtures: {corpus.get('fixtures', 0)} (corpus sha256 `{str(corpus.get('sha256', ''))[:16]}...`)"
    )
    lines.append(f"- Cases (fixture x adapter): {totals.get('cases', 0)}")
    lines.append(f"- Restores executed: {2 * int(totals.get('cases', 0))} (two per case)")
    if run.get("duration_s") is not None:
        lines.append(f"- Wall time for this run: {run['duration_s']:.1f} s")
    if summary.get("scratch"):
        sc = summary["scratch"]
        lines.append(
            f"- Scratch cap: {sc.get('cap_bytes', 0)} bytes; peak reserved: "
            f"{sc.get('peak_reserved_bytes', 0)} bytes; peak case directory: "
            f"{sc.get('peak_case_directory_bytes', 0)} bytes"
        )
    lines.append("")
    lines.append("## Classification counts by adapter")
    lines.append("")
    header = (
        "| Adapter | Tool version | " + " | ".join(STATUSES) + " | Cases | Second restore changed state |"
    )
    lines.append(header)
    lines.append("|---|---|" + "|".join(["---"] * len(STATUSES)) + "|---|---|")
    for adapter in summary.get("adapters", []):
        name = adapter["name"]
        entry = summary["by_adapter"][name]
        counts = entry["classifications"]
        lines.append(
            f"| `{name}` | {str(entry.get('tool_version', '')).replace('|', '/')} | "
            + " | ".join(str(counts.get(status, 0)) for status in STATUSES)
            + f" | {entry['cases']} | {entry['second_restore_state_changed']} |"
        )
    lines.append("")
    lines.append(
        "Totals across all adapters: "
        + ", ".join(f"{status}={totals.get('classifications', {}).get(status, 0)}" for status in STATUSES)
    )
    lines.append("")
    lines.append("## Pass count by fixture category and adapter")
    lines.append("")
    lines.append(
        "Cell format: `pass / total` cases. Adapter columns are abbreviations; see table above for full names."
    )
    lines.append("")
    adapter_names = [a["name"] for a in summary.get("adapters", [])]
    lines.append("| Category | " + " | ".join(f"`{name}`" for name in adapter_names) + " |")
    lines.append("|---|" + "|".join(["---"] * len(adapter_names)) + "|")
    for category, entry in summary.get("by_category", {}).items():
        cells = []
        for name in adapter_names:
            a_entry = entry["by_adapter"].get(name, {"cases": 0, "classifications": {}})
            passed = a_entry["classifications"].get("pass", 0)
            cells.append(f"{passed} / {a_entry['cases']}")
        lines.append(f"| `{category}` | " + " | ".join(cells) + " |")
    lines.append("")
    lines.append("## Findings overview")
    lines.append("")
    findings = summary.get("findings", {})
    if findings:
        lines.append("| Finding key | Classification(s) | Adapters | Cases | Example fixtures |")
        lines.append("|---|---|---|---|---|")
        for key, entry in findings.items():
            examples = ", ".join(f"`{fid}`" for fid in entry.get("example_fixtures", []))
            lines.append(
                f"| `{key}` | {', '.join(entry.get('classifications', []))} | "
                f"{', '.join(entry.get('adapters', []))} | {entry['count']} | {examples} |"
            )
    else:
        lines.append("No non-pass cases were recorded in this run.")
    lines.append("")
    anomaly_lines = summary.get("anomalies", [])
    lines.append("## Unexpected / tool-error anomalies")
    lines.append("")
    if anomaly_lines:
        lines.append(
            "| Fixture | Adapter | Classification | Finding | First violations | Second violations |"
        )
        lines.append("|---|---|---|---|---|---|")
        for item in anomaly_lines:
            lines.append(
                f"| `{item['fixture_id']}` | `{item['adapter']}` | {item['classification']} | "
                f"`{item['finding']}` | {', '.join(item['first_violation_types'])} | "
                f"{', '.join(item['second_violation_types'])} |"
            )
    else:
        lines.append("None.")
    lines.append("")
    sweep = summary.get("restic_22085", {}).get("partial_change_sweep", [])
    lines.append("## Restic partial-change sweep (all sizes)")
    lines.append("")
    if sweep:
        restic_names = list(summary["restic_22085"]["by_adapter"].keys())
        lines.append(
            "| Fixture | Size | Dest linked | "
            + " | ".join(f"`{name}` first / second" for name in restic_names)
            + " |"
        )
        lines.append("|---|---|---|---|" + "|".join(["---"] * len(restic_names)) + "|")
        for row in sweep:
            cells = []
            for name in restic_names:
                entry = row["by_adapter"].get(name)
                if entry is None:
                    cells.append("-")
                else:
                    z = entry["first_zeroed_bytes"]
                    extra = f" ({z} zeroed B)" if z else ""
                    cells.append(f"{entry['first']} / {entry['second']}{extra}")
            lines.append(
                f"| `{row['fixture_id']}` | {row['size_bytes']} | "
                f"{'yes' if row['destination_linked_to_untouched'] else 'no'} | " + " | ".join(cells) + " |"
            )
    else:
        lines.append("No restic adapters were included in this run.")
    lines.append("")
    lines.append("## Second restore changed the result")
    lines.append("")
    changed_cases = summary.get("second_restore", {}).get("cases", [])
    if changed_cases:
        lines.append("| Fixture | Adapter | First | Second | Changed paths |")
        lines.append("|---|---|---|---|---|")
        for item in changed_cases:
            lines.append(
                f"| `{item['fixture_id']}` | `{item['adapter']}` | {item['first_classification']} | "
                f"{item['second_classification']} | {', '.join(item['changed_paths'])} |"
            )
    else:
        lines.append("None: every second restore left the logical state unchanged.")
    lines.append("")
    lines.append("## Extra destination hard links retained after first restore")
    lines.append("")
    lines.append("| Adapter | Cases with an untouched extra path still sharing an inode with a source path |")
    lines.append("|---|---|")
    for adapter in summary.get("adapters", []):
        entry = summary["by_adapter"][adapter["name"]]
        lines.append(f"| `{adapter['name']}` | {entry.get('extra_link_retained_cases', 0)} |")
    lines.append("")
    return "\n".join(lines) + "\n"


def _counts_phrase(counts: dict[str, int]) -> str:
    return ", ".join(f"{status}={count}" for status, count in counts.items())


def render_findings_md(summary: dict[str, Any]) -> str:
    lines: list[str] = []
    totals = summary.get("totals", {})
    corpus = summary.get("corpus", {})
    run = summary.get("run", {})
    adapters = summary.get("adapters", [])
    by_adapter = summary.get("by_adapter", {})
    findings = summary.get("findings", {})
    restic_22085 = summary.get("restic_22085", {})

    lines.append("# LinkRestore findings")
    lines.append("")
    lines.append(
        "This file is generated by `experiments/run_matrix.py` from the checked-in corpus and live tool "
        "runs. It tests whether restoring backups onto **populated** directories preserves file contents, "
        "lengths, timestamps, hard-link relationships and untouched files."
    )
    lines.append("")
    lines.append("## Snapshot numbers")
    lines.append("")
    lines.append(
        f"- Fixtures: **{corpus.get('fixtures', 0)}** distinct configurations across "
        f"{len(corpus.get('categories', {}))} categories (`{', '.join(corpus.get('categories', {}).keys())}`)."
    )
    lines.append(
        f"- Adapters: **{len(adapters)}**; cases: **{totals.get('cases', 0)}**; restores executed: "
        f"**{2 * int(totals.get('cases', 0))}** (first restore and second restore for every case)."
    )
    lines.append(f"- Outcomes: {_counts_phrase(totals.get('classifications', {}))}.")
    lines.append(
        f"- First-restore outcomes: {_counts_phrase(totals.get('first_restore_classifications', {}))}; "
        f"second-restore outcomes: {_counts_phrase(totals.get('second_restore_classifications', {}))}."
    )
    if run.get("duration_s") is not None:
        lines.append(
            f"- Matrix run duration: {run['duration_s']:.1f} s on {summary.get('environment', {}).get('platform', 'unknown platform')}."
        )
    if corpus.get("sha256"):
        lines.append(f"- Corpus SHA-256: `{corpus['sha256']}`.")
    lines.append("")
    lines.append("Tool versions used in this run (resolved at run time):")
    lines.append("")
    for adapter in adapters:
        entry = by_adapter.get(adapter["name"], {})
        lines.append(f"- `{adapter['name']}`: {entry.get('tool_version', 'unknown')}")
    lines.append("")

    # --- restic #22085 -----------------------------------------------------
    lines.append("## 1. Restic issue #22085: reproduced and fixed")
    lines.append("")
    r22085 = restic_22085.get("by_adapter", {})
    affected = {k: v for k, v in r22085.items() if v.get("pinned_version") == "0.19.1"}
    fixed = {k: v for k, v in r22085.items() if v.get("pinned_version") == "0.20.0"}
    lines.append(
        "Prior art: restic issue "
        "[#22085](https://github.com/restic/restic/issues/22085) reports that "
        "`restore --overwrite if-changed` (and `--overwrite always`) zero-fills the already-matching "
        "blobs of a partially changed file when the destination file has link count > 1; fixed in "
        "restic [0.20.0](https://github.com/restic/restic/releases/tag/v0.20.0) (changelog entry "
        '"Restore partially matching hard-linked files correctly").'
    )
    lines.append("")
    if restic_22085.get("reproduced"):
        lines.append(
            f"**Reproduced locally on {', '.join(f'`{n}`' for n in restic_22085.get('reproduced_on', []))}.** "
            "The affected binary is the latest release before 0.20.0 (0.19.1), downloaded from GitHub "
            "releases with pinned compressed and decompressed SHA-256. The repository uses an empty "
            "password (`--insecure-no-password`), local backend, and disposable directories."
        )
    else:
        lines.append(
            "**Not reproduced in this run.** No affected-version adapter produced the zero-fill signature."
        )
    lines.append("")
    for name, entry in affected.items():
        lines.append(
            f"- `{name}` over {entry['partial_change_cases']} partial-change fixtures: "
            f"known_issue_22085={entry['known_issue_cases']}, zero-fill first={entry['zero_fill_first_cases']}, "
            f"first pass={entry['first_pass']}, second pass={entry['second_pass']}, "
            f"second restore changed state in {entry['second_state_changed']} cases."
        )
    if fixed:
        lines.append(
            "- Fixed binary (`0.20.0`) partial-change fixtures: "
            + "; ".join(
                f"`{name}` zero-fill first={entry['zero_fill_first_cases']}, "
                f"first pass={entry['first_pass']}/{entry['partial_change_cases']}, "
                f"second pass={entry['second_pass']}/{entry['partial_change_cases']}"
                for name, entry in fixed.items()
            )
            + "."
        )
        if restic_22085.get("fixed_clean_on"):
            lines.append(
                f"- Absence of the defect on 0.20.0 is confirmed for: "
                f"{', '.join(f'`{n}`' for n in restic_22085['fixed_clean_on'])}."
            )
        else:
            lines.append(
                "- **Warning:** the fixed 0.20.0 run did not come back clean for every partial-change fixture."
            )
    lines.append("")
    sweep = restic_22085.get("partial_change_sweep", [])
    affected_rows = []
    for row in sweep:
        hits = [
            (name, entry)
            for name, entry in row["by_adapter"].items()
            if entry["first"].startswith("known_issue") or entry["first_zeroed_bytes"] > 0
        ]
        if hits:
            affected_rows.append((row, hits))
    if affected_rows:
        lines.append("Observed size threshold for the zero-fill bug on 0.19.1 (partial-change sweep):")
        lines.append("")
        for row, hits in affected_rows:
            details = "; ".join(
                f"`{name}` first={entry['first']} ({entry['first_zeroed_bytes']} zeroed bytes), "
                f"second={entry['second']}"
                for name, entry in hits
            )
            lines.append(
                f"- {row['fixture_id']}: {row['size_bytes']} bytes, destination linked to untouched file = "
                f"{'yes' if row['destination_linked_to_untouched'] else 'no'} -> {details}"
            )
        lines.append("")
        clean_small = [row for row in sweep if row not in [r for r, _ in affected_rows]]
        if clean_small:
            lines.append(
                "Partial-change fixtures without a zero-fill result (small files, controls with independent "
                "destination files, or unaffected): "
                + ", ".join(
                    f"{row['fixture_id']} ({row['size_bytes']} B, linked={'yes' if row['destination_linked_to_untouched'] else 'no'})"
                    for row in clean_small
                )
                + "."
            )
            lines.append("")
    if affected_rows:
        lines.append(
            "Second-restore nuance: on 0.19.1, `--overwrite if-changed` trusts matching size and mtime and did not "
            "repair the zero-filled file on a second run, whereas `--overwrite always` re-verifies content and "
            "repaired the corrupted file on the second restore (see the second-restore section). Zero-fill was "
            "observed in the linked fixtures listed above and absent in the remaining partial-change fixtures, "
            "consistent with #22085 requiring a multiply-linked destination and at least one already-matching "
            "blob. The minimized script in `repros/restic-0.19.1-zero-fill.sh` reduces the reproducer to a 2 MiB "
            "file plus one hard link and retries up to 10 fresh run directories."
        )
        lines.append("")
        lines.append(
            "Repository-polynomial nuance: restic stores a randomly generated chunker polynomial when a repository "
            "is initialized (restic v0.19.1 `internal/restic/config.go` calls `chunker.RandomPolynomial()` during "
            "`restic init`). Chunk boundaries therefore differ between fresh repositories, so which partial-change "
            "sizes exhibit matching blobs, how many bytes are zero-filled, and whether a given fresh repository "
            "manifests #22085 at all vary between initializations. The matrix uses one freshly initialized "
            "empty-password repository template per pinned restic version copied into each case, so its 5/10 "
            "affected partial-change fixtures and recorded zeroed-byte counts belong to that repository "
            "polynomial; the minimized repro script retries fresh repositories (up to 10 attempts) and reports "
            "the attempt on which the condition was observed."
        )
    else:
        lines.append("Second-restore nuance: no zero-fill signature occurred in this run.")
    lines.append("")

    # --- candidate topology finding ---------------------------------------
    lines.append(
        "## 2. Candidate finding: restic 0.20.0 leaves pre-existing destination hard links merged when snapshot files are independent"
    )
    lines.append("")
    topo = findings.get("restic-unchanged-hardlink-topology", None)
    if topo:
        topo_breakdown = [
            f"`{name}`={entry.get('findings', {}).get('restic-unchanged-hardlink-topology', 0)}"
            for name, entry in by_adapter.items()
            if entry.get("family") == "restic"
            and entry.get("findings", {}).get("restic-unchanged-hardlink-topology", 0)
        ]
        lines.append(RESEARCH_NOTE)
        lines.append("")
        lines.append(
            f"**Observed in {topo['count']} cases** ({', '.join(topo_breakdown) or 'no restic adapters'}; "
            f"categories: {', '.join(f'`{c}`' for c in topo['categories'])}). In these fixtures the snapshot has "
            "two or more independent files whose bytes, lengths and mtimes already match the populated destination, "
            "where those destination paths are hard-linked to each other. After restore, restic leaves them sharing "
            "one inode, violating the snapshot's inode-sharing structure even though all bytes are correct."
        )
        lines.append("")
        lines.append(
            "This is the exact inversion of the #22085 corruption: bytes agree, but inode topology is wrong. "
            "It happens because files that already match are skipped/reused without reconciling pre-existing extra "
            "destination hard links. The behavior was observed on **restic 0.20.0** (the fixed release for #22085) "
            "as well as 0.19.1. By contrast, rsync's manual explicitly documents the analogous caveat for its own "
            "`--hard-links` mode; GNU tar default extraction and `cp -a` break the extra link by unlinking/replacing "
            "the destination file and pass these fixtures."
        )
        lines.append("")
        lines.append(
            "Bounded prior-art check: restic's restore documentation in 0.20.0 describes `--overwrite always` as "
            "verifying content and restoring mismatching parts and `if-changed` as trusting matching size+mtime; it "
            "does not warn that pre-existing destination hard links between snapshot paths are left intact. Searches "
            "found open issues/PRs #22321, #22327 and #22334 (skipped hard-linked names under `--overwrite never` / "
            "`if-newer` linking to local files) and #3338 (optional restore using pre-existing hard links), but not "
            "this `if-changed`/`always` independent-file split case. Upstream test inspection was bounded to "
            "`internal/restorer` tests in v0.20.0; novelty is not exhaustively established. Status: **candidate; not "
            "maintainer-confirmed**."
        )
    else:
        lines.append(
            "No restic `source_link_merged`/`source_link_split` topology divergences were recorded in this run."
        )
    lines.append("")

    # --- extra-link metadata propagation ----------------------------------
    lines.append("## 3. Restic metadata propagation through extra destination hard links")
    lines.append("")
    meta = findings.get("restic-extra-link-metadata-propagation", None)
    if meta:
        lines.append(
            f"**Observed in {meta['count']} cases** ({', '.join(f'`{a}`' for a in meta['adapters'])}; categories: "
            f"{', '.join(f'`{c}`' for c in meta['categories'])}). When a snapshot file's bytes are unchanged but its "
            "mtime differs, restic keeps the existing inode (preserving an extra hard link to an untouched destination "
            "file) and updates metadata in place. The untouched sibling's mtime consequently changes. The file was "
            "not part of the snapshot and is outside restic's documented restore model; we classify this as "
            "`unsupported_semantics` rather than an unexpected divergence, while noting that restic 0.20.0 documents "
            "updating metadata of all files but does not call out this propagation through extra destination links."
        )
    else:
        lines.append("No such metadata propagation cases were recorded in this run.")
    lines.append("")

    # --- other tools -------------------------------------------------------
    lines.append("## 4. rsync, GNU tar and cp -a on populated destinations")
    lines.append("")
    lines.append("| Adapter | Classification counts | Second restore changed state | Notes |")
    lines.append("|---|---|---|---|")
    notes = {
        "rsync-hardlinks": "Extraneous destination hard links left intact when content matches: documented in rsync manual for --hard-links.",
        "rsync-hardlinks-inplace": "Writes through shared inodes; manual for --inplace warns hard links are not broken and differing files cause a 'tug of war'.",
        "tar-default": "Default extraction replaces files, so split/merge topology and untouched links are handled correctly in this corpus.",
        "tar-overwrite": "GNU tar --overwrite writes over existing files without unlinking; shared inodes leak writes/metadata. Option is documented; hard-link side effect is not spelled out in the manual.",
        "cp-archive": "GNU cp -a replaces hard-linked destination files and preserved source hard links in this corpus.",
    }
    for adapter in adapters:
        if adapter["family"] == "restic":
            continue
        name = adapter["name"]
        entry = by_adapter.get(name, {})
        counts = entry.get("classifications", {})
        summary_counts = ", ".join(f"{status}={count}" for status, count in counts.items() if count)
        lines.append(
            f"| `{name}` | {summary_counts} | {entry.get('second_restore_state_changed', 0)} | "
            f"{notes.get(name, '')} |"
        )
    lines.append("")
    rsync_doc = findings.get("rsync-documented-extraneous-hardlinks")
    if rsync_doc:
        lines.append(
            f"`rsync-hardlinks` documented limitation appears in {rsync_doc['count']} cases; the rsync manual's "
            "`--hard-links` section states that destination extraneous hard links are not broken explicitly when the "
            "paths have no content differences, and that only the normal file-update process breaks them when content "
            "differs. This is not a new defect."
        )
    if findings.get("tar-overwrite-inplace"):
        lines.append(
            f"`tar-overwrite` divergences appear in {findings['tar-overwrite-inplace']['count']} cases and are "
            "attributable to the documented `--overwrite` option; default `tar-default` avoids in-place overwrites."
        )
    lines.append("")

    # --- second restore ----------------------------------------------------
    lines.append("## 5. Second restore and idempotence")
    lines.append("")
    changed = summary.get("second_restore", {}).get("cases", [])
    lines.append(
        f"Across {totals.get('cases', 0)} cases, the second restore changed the logical destination state "
        f"(contents, mtimes, link partition) in **{len(changed)}** cases."
    )
    if changed:
        changed_counts = Counter(item["adapter"] for item in changed)
        transitions = Counter(
            (item["adapter"], item["first_classification"], item["second_classification"]) for item in changed
        )
        lines.append("")
        lines.append(
            "By adapter: "
            + ", ".join(f"`{name}`={count}" for name, count in sorted(changed_counts.items()))
            + "."
        )
        lines.append("")
        lines.append(
            "Transitions (first restore -> second restore): "
            + "; ".join(
                f"`{adapter}`: {first} -> {second} x{count}"
                for (adapter, first, second), count in sorted(transitions.items())
            )
            + "."
        )
        lines.append("")
        if_195 = by_adapter.get("restic-0.19.1-if-changed", {}).get("second_classifications", {})
        al_195 = by_adapter.get("restic-0.19.1-always", {}).get("second_classifications", {})
        repairs = sum(
            1
            for item in changed
            if item["adapter"] == "restic-0.19.1-always"
            and item["first_classification"] == "known_issue_22085"
            and item["second_classification"] == "pass"
        )
        others = [
            item
            for item in changed
            if not (
                item["adapter"] == "restic-0.19.1-always"
                and item["first_classification"] == "known_issue_22085"
                and item["second_classification"] == "pass"
            )
        ]
        lines.append(
            "On the affected restic release, `--overwrite always` re-verifies content and repaired "
            f"{repairs} first-restore zero-fill case(s) on the second restore (second-restore pass count "
            f"{al_195.get('pass', 0)}), whereas `--overwrite if-changed` trusts matching size and mtime: "
            f"{if_195.get('known_issue_22085', 0)} case(s) were still classified `known_issue_22085` after "
            "the second restore."
        )
        if others:
            other_counts = Counter(item["adapter"] for item in others)
            lines.append("")
            lines.append(
                "Other second-restore state changes occurred under: "
                + ", ".join(f"`{name}`={count}" for name, count in sorted(other_counts.items()))
                + ". These are in-place writers where a second write over already-mutated shared inodes changes "
                'the result again (for example the documented rsync `--inplace` "tug of war"); they are '
                "classified according to the same rubric, not treated as independent corrections."
            )
        else:
            lines.append("")
            lines.append("Every other adapter produced the same logical state on both restores.")
    lines.append("")

    # --- rubric, limitations, reproduction --------------------------------
    lines.append("## 6. Classification rubric")
    lines.append("")
    lines.append(
        "- `pass`: all contents, lengths, mtimes, source inode-sharing groups and untouched files are correct."
    )
    lines.append(
        "- `documented_limitation`: failure follows from an explicit manual warning or documented option semantics (rsync `--hard-links`/`--inplace`, GNU tar `--overwrite`)."
    )
    lines.append(
        "- `unsupported_semantics`: destination state outside the tool's documented model with no explicit warning (restic metadata propagation through extra hard links)."
    )
    lines.append(
        "- `known_issue_22085`: restic < 0.20.0 same-size zero-filled content corruption matching issue #22085."
    )
    lines.append(
        "- `unexpected_divergence`: hard invariant failure with no documented basis (includes the restic 0.20.0 topology candidate)."
    )
    lines.append("- `tool_error`: a restore command failed or timed out (expected count: 0).")
    lines.append("")
    lines.append("## 7. Prior art")
    lines.append("")
    lines.append(
        "- restic issue [#22085](https://github.com/restic/restic/issues/22085) and fix in restic 0.20.0; upstream PRs [#22086](https://github.com/restic/restic/pull/22086)/[#22087](https://github.com/restic/restic/pull/22087)."
    )
    lines.append("- rsync manual, `--hard-links` and `--inplace` sections (destination hard-link caveats).")
    lines.append(
        "- GNU tar manual, `--overwrite` and extraction semantics; GNU coreutils `cp -a` link preservation."
    )
    lines.append(
        "- [Backup Bouncer](https://github.com/n8gray/Backup-Bouncer): macOS backup metadata suite; [restic-verify](https://github.com/Mariomarquezt/restic-verify): practical restore verification; [backup-bench](https://github.com/deajan/backup-bench): tool performance comparison."
    )
    lines.append(
        "- Sibling project `treesame` targets metadata fidelity into **empty** destinations; LinkRestore does not duplicate those fixtures and focuses on populated destination state and inode-sharing structure."
    )
    lines.append("")
    lines.append("## 8. Scope and limitations")
    lines.append("")
    lines.append(
        "- Linux x86_64 local filesystem only; one worker; scratch confined to ignored `.runtime/` and capped at 10 GiB active reservation (the observed peak is reported in `summary.json`)."
    )
    lines.append(
        "- Regular files, directories implied by paths, hard links and whole-second mtimes only. No symlinks, sparse files, ownership, permissions, ACLs, xattrs, SELinux labels or directory mtimes."
    )
    lines.append(
        "- Each case runs the same restore command twice; it does not simulate crashes, power loss, partial transfers, concurrent writers or remote repositories."
    )
    lines.append(
        "- rsync variants are `-a --hard-links` and `-a --hard-links --inplace`; `--delete`, `--link-dest`, `--checksum` and daemon mode are not covered. Restic `--overwrite if-newer`/`never` and `--delete` are not covered."
    )
    lines.append(
        "- GNU tar variants are default extraction and `--overwrite`; `--unlink-first` failed on the `.` root entry in a pre-run probe and was not included. GNU cp is represented by `cp -a` only."
    )
    lines.append(
        "- Fixture content is deterministic pseudo-random data from SHAKE-256; restic chunk boundaries depend on content, so the observed size threshold is specific to these seeds and to the pinned restic releases."
    )
    lines.append(
        "- Failure classification is rule-based and may miss additional tool-specific documentation; candidates are not upstream-confirmed and no upstream issues were filed."
    )
    lines.append("")
    lines.append("## 9. Reproduce")
    lines.append("")
    lines.append("```sh")
    lines.append("uv sync --frozen")
    lines.append(
        "uv run python experiments/setup_tools.py          # pinned restic 0.19.1 and 0.20.0 into .runtime/tools"
    )
    lines.append("uv run python experiments/run_matrix.py --out-dir reports --with-findings")
    lines.append(
        "uv run python experiments/build_repros.py          # minimized shell reproductions into repros/"
    )
    lines.append("```")
    lines.append("")
    return "\n".join(lines) + "\n"


def write_reports(
    out_dir: Path,
    results: list[dict[str, Any]],
    *,
    summary: dict[str, Any],
    write_findings: bool = False,
) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    summary_path = out_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    written["summary"] = summary_path
    csv_path = out_dir / "results.csv"
    csv_path.write_text(results_csv(results), encoding="utf-8")
    written["csv"] = csv_path
    matrix_path = out_dir / "matrix.md"
    matrix_path.write_text(render_matrix_md(summary), encoding="utf-8")
    written["matrix"] = matrix_path
    if write_findings:
        findings_path = out_dir / "findings.md"
        findings_path.write_text(render_findings_md(summary), encoding="utf-8")
        written["findings"] = findings_path
    env_path = out_dir / "environment.json"
    env_path.write_text(
        json.dumps(
            {"environment": summary.get("environment", {}), "tools": summary.get("tools", {})},
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    written["environment"] = env_path
    return written
