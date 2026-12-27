"""Command-line interface for linkrestore."""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import __version__
from .adapters import (
    SYSTEM_ADAPTER_NAMES,
    AdapterSpec,
    AdapterTools,
    build_adapters,
    select_adapters,
)
from .classify import STATUSES
from .corpus import CORPUS_SEED, corpus_document
from .model import Fixture, load_corpus
from .report import build_summary, default_environment, write_reports
from .runner import DEFAULT_SCRATCH_CAP_BYTES, ScratchManager, run_suite
from .tools import (
    DEFAULT_RESTIC_VERSIONS,
    RESTIC_RELEASES,
    ToolMissing,
    collect_tool_versions,
    install_restic,
)


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _select_fixtures(fixtures: list[Fixture], selector: str | None, limit: int | None) -> list[Fixture]:
    if selector and selector.strip().lower() != "all":
        tokens = [t.strip() for t in selector.split(",") if t.strip()]
        chosen: list[Fixture] = []
        for token in tokens:
            matches = [f for f in fixtures if f.id == token or f.category == token]
            if not matches:
                categories = sorted({f.category for f in fixtures})
                raise ValueError(
                    f"unknown fixture selector {token!r}; use a fixture id, category ({', '.join(categories)}) or 'all'"
                )
            chosen.extend(matches)
        seen: set[str] = set()
        fixtures = [f for f in chosen if not (f.id in seen or seen.add(f.id))]
    if limit is not None:
        fixtures = fixtures[:limit]
    return fixtures


def _check_tools(adapters: list[AdapterSpec], tools: AdapterTools) -> None:
    needed_restic = sorted({spec.version for spec in adapters if spec.family == "restic" and spec.version})
    for version in needed_restic:
        tools.restic(version)
    families = {spec.family for spec in adapters}
    for name in ("rsync", "tar", "cp"):
        if name in families:
            tools.system(name)


def cmd_generate_corpus(args: argparse.Namespace) -> int:
    document = corpus_document(args.seed)
    out = Path(args.out)
    if args.check:
        if not out.is_file() or out.read_text(encoding="utf-8") != document:
            print(f"{out} is out of date; run `linkrestore generate-corpus`", file=sys.stderr)
            return 1
        print(f"{out}: up to date")
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(document, encoding="utf-8")
    print(f"wrote {out}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    fixtures = load_corpus(args.corpus)
    for fixture in fixtures:
        if args.category and fixture.category != args.category:
            continue
        print(f"{fixture.id}\t{fixture.description}")
    return 0


def cmd_tools_install(args: argparse.Namespace) -> int:
    versions = [v.strip() for v in args.versions.split(",") if v.strip()]
    for version in versions:
        if version not in RESTIC_RELEASES:
            print(f"unknown pinned restic version {version!r}", file=sys.stderr)
            return 2
        target = install_restic(version, Path(args.runtime_dir), force=args.force)
        print(f"restic {version}: {target}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    fixtures = load_corpus(args.corpus)
    try:
        selected_fixtures = _select_fixtures(fixtures, args.fixtures, args.limit)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    restic_versions = [v.strip() for v in args.restic_versions.split(",") if v.strip()]
    all_specs = build_adapters(restic_versions=restic_versions)
    try:
        adapters = select_adapters(all_specs, args.adapters)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not adapters:
        print("no adapters selected", file=sys.stderr)
        return 2
    cap_gb = float(args.scratch_cap_gb)
    if cap_gb <= 0 or cap_gb > 10:
        print("--scratch-cap-gb must be > 0 and <= 10", file=sys.stderr)
        return 2
    cap_bytes = int(cap_gb * 1024**3)
    runtime_dir = Path(args.runtime_dir)
    tools = AdapterTools(runtime_dir=runtime_dir)
    try:
        _check_tools(adapters, tools)
    except (ToolMissing, RuntimeError) as exc:
        print(f"tool error: {exc}", file=sys.stderr)
        return 2
    out_dir = Path(args.out_dir)
    started_at = _utc_now()
    started = time.monotonic()
    counter = {"n": 0}
    total = len(selected_fixtures) * len(adapters)

    def progress(result: dict[str, Any]) -> None:
        counter["n"] += 1
        if not args.quiet:
            detail = result["finding"] or ""
            print(
                f"[{counter['n']:>4}/{total}] {result['fixture_id']:<24} {result['adapter']:<28} "
                f"{result['classification']:<24} {detail} ({result['duration_ms']} ms)",
                flush=True,
            )

    with ScratchManager(runtime_dir, cap_bytes=cap_bytes) as scratch:
        results = run_suite(
            selected_fixtures,
            adapters,
            tools,
            scratch,
            timeout=args.timeout,
            progress=progress,
        )
        scratch_stats = scratch.stats()
    finished_at = _utc_now()
    duration_s = time.monotonic() - started
    corpus_bytes = Path(args.corpus).read_bytes() if Path(args.corpus).is_file() else b""
    summary = build_summary(
        results,
        adapters,
        selected_fixtures,
        tools_info=collect_tool_versions(runtime_dir),
        scratch_stats=scratch_stats,
        run_info={
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_s": round(duration_s, 2),
            "runtime_dir": str(runtime_dir),
            "scratch_cap_gb": cap_gb,
        },
        corpus_sha256=hashlib.sha256(corpus_bytes).hexdigest(),
        environment=default_environment(),
    )
    written = write_reports(out_dir, results, summary=summary, write_findings=args.with_findings)
    print(f"cases: {total}; outputs: " + ", ".join(str(p) for p in written.values()))
    print(
        "outcomes: "
        + ", ".join(f"{status}={summary['totals']['classifications'][status]}" for status in STATUSES)
    )
    if summary["totals"]["command_failures"]:
        print(f"error: {summary['totals']['command_failures']} restore command failure(s)", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="linkrestore",
        description="Test restores onto populated directories for contents and hard-link structure.",
    )
    parser.add_argument("--version", action="version", version=f"linkrestore {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("generate-corpus", help="write or check the deterministic fixture corpus")
    p_gen.add_argument("--out", default="fixtures/corpus.json")
    p_gen.add_argument("--seed", type=int, default=CORPUS_SEED)
    p_gen.add_argument("--check", action="store_true")
    p_gen.set_defaults(func=cmd_generate_corpus)

    p_list = sub.add_parser("list", help="list fixtures in a corpus")
    p_list.add_argument("--corpus", default="fixtures/corpus.json")
    p_list.add_argument("--category")
    p_list.set_defaults(func=cmd_list)

    p_tools = sub.add_parser("tools", help="pinned tool management")
    tools_sub = p_tools.add_subparsers(dest="tools_command", required=True)
    p_install = tools_sub.add_parser("install", help="download and verify pinned restic binaries")
    p_install.add_argument("--versions", default=",".join(DEFAULT_RESTIC_VERSIONS))
    p_install.add_argument("--runtime-dir", default=".runtime")
    p_install.add_argument("--force", action="store_true")
    p_install.set_defaults(func=cmd_tools_install)

    p_run = sub.add_parser("run", help="run the fixture x adapter matrix")
    p_run.add_argument("--corpus", default="fixtures/corpus.json")
    p_run.add_argument(
        "--adapters", default="all", help="'all', 'restic', 'system', or comma-separated names"
    )
    p_run.add_argument("--restic-versions", default=",".join(DEFAULT_RESTIC_VERSIONS))
    p_run.add_argument("--fixtures", default="all", help="'all', category, or comma-separated fixture ids")
    p_run.add_argument("--limit", type=int, default=None, help="run only the first N selected fixtures")
    p_run.add_argument("--out-dir", default="reports")
    p_run.add_argument("--runtime-dir", default=".runtime")
    p_run.add_argument("--scratch-cap-gb", default="10")
    p_run.add_argument("--timeout", type=float, default=120.0)
    p_run.add_argument("--with-findings", action="store_true", help="also write findings.md narrative")
    p_run.add_argument("--quiet", action="store_true")
    p_run.set_defaults(func=cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = ["DEFAULT_SCRATCH_CAP_BYTES", "SYSTEM_ADAPTER_NAMES", "build_parser", "main"]
