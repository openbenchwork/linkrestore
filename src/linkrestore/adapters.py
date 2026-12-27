"""Real restore adapters: restic (pinned binaries), rsync, GNU tar and cp.

Every adapter operates on a disposable per-case directory::

    <case>/src/             fixture source tree
    <case>/dst/             restore target (populated with fixture destination)
    <case>/work/            repository, cache, archive, isolated HOME

For restic the backup is made of the relative path ``src`` from ``<case>`` so
the snapshot contains ``src/...``; restoring with ``--target dst`` therefore
restores files under ``<case>/dst/src/...``.  That path is the destination tree
root for restic adapters, while for rsync/tar/cp it is ``<case>/dst``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .tools import (
    DEFAULT_RESTIC_VERSIONS,
    RESTIC_RELEASES,
    ToolMissing,
    resolve_restic_binary,
)

SYSTEM_ADAPTER_NAMES = [
    "rsync-hardlinks",
    "rsync-hardlinks-inplace",
    "tar-default",
    "tar-overwrite",
    "cp-archive",
]
RESTIC_MODES = ["if-changed", "always"]


@dataclass(frozen=True)
class AdapterSpec:
    name: str
    family: str  # restic | rsync | tar | cp
    variant: str  # restic overwrite mode or adapter variant
    version: str | None = None  # pinned restic version; None for system tools
    description: str = ""

    @property
    def overwrite_mode(self) -> str | None:
        return self.variant if self.family == "restic" else None


def build_adapters(
    restic_versions: list[str] | tuple[str, ...] = tuple(DEFAULT_RESTIC_VERSIONS),
    include_system: bool = True,
) -> list[AdapterSpec]:
    specs: list[AdapterSpec] = []
    for version in restic_versions:
        for mode in RESTIC_MODES:
            specs.append(
                AdapterSpec(
                    name=f"restic-{version}-{mode}",
                    family="restic",
                    variant=mode,
                    version=version,
                    description=f"restic {version} restore --target dst --overwrite {mode} over populated dst",
                )
            )
    if include_system:
        specs.extend(
            [
                AdapterSpec(
                    name="rsync-hardlinks",
                    family="rsync",
                    variant="default",
                    description="rsync -a --hard-links src/ dst/ over populated dst",
                ),
                AdapterSpec(
                    name="rsync-hardlinks-inplace",
                    family="rsync",
                    variant="inplace",
                    description="rsync -a --hard-links --inplace src/ dst/ over populated dst",
                ),
                AdapterSpec(
                    name="tar-default",
                    family="tar",
                    variant="default",
                    description="GNU tar -C src -cf archive.tar . ; tar -C dst -xf archive.tar",
                ),
                AdapterSpec(
                    name="tar-overwrite",
                    family="tar",
                    variant="overwrite",
                    description="GNU tar extraction with --overwrite over populated dst",
                ),
                AdapterSpec(
                    name="cp-archive",
                    family="cp",
                    variant="default",
                    description="cp -a src/. dst/ over populated dst",
                ),
            ]
        )
    return specs


def select_adapters(specs: list[AdapterSpec], selector: str | None) -> list[AdapterSpec]:
    """Expand 'all', 'restic', 'system' or comma-separated adapter names."""
    if not selector or selector.strip().lower() == "all":
        return list(specs)
    chosen: list[AdapterSpec] = []
    tokens = [token.strip() for token in selector.split(",") if token.strip()]
    for token in tokens:
        if token == "restic":
            chosen.extend(spec for spec in specs if spec.family == "restic")
        elif token == "system":
            chosen.extend(spec for spec in specs if spec.family != "restic")
        else:
            matches = [spec for spec in specs if spec.name == token]
            if not matches:
                available = ", ".join(spec.name for spec in specs)
                raise ValueError(f"unknown adapter {token!r}; available: {available}")
            chosen.extend(matches)
    # Preserve order and drop duplicates.
    seen: set[str] = set()
    unique: list[AdapterSpec] = []
    for spec in chosen:
        if spec.name not in seen:
            seen.add(spec.name)
            unique.append(spec)
    return unique


@dataclass
class AdapterTools:
    runtime_dir: Path = field(default_factory=lambda: Path(".runtime"))
    restic_binaries: dict[str, Path] = field(default_factory=dict)
    system_binaries: dict[str, Path] = field(default_factory=dict)
    restic_templates: dict[str, Path] = field(default_factory=dict)

    def restic(self, version: str) -> Path:
        if version in self.restic_binaries:
            path = self.restic_binaries[version]
            if not path.is_file():
                raise ToolMissing(f"restic {version} binary not found at {path}")
            return path.resolve()
        if version not in RESTIC_RELEASES:
            raise ToolMissing(f"unknown pinned restic version {version!r}")
        return resolve_restic_binary(version, self.runtime_dir)

    def system(self, name: str) -> Path:
        if name in self.system_binaries:
            return self.system_binaries[name]
        found = shutil.which(name)
        if not found:
            raise ToolMissing(f"system tool {name!r} not found on PATH")
        return Path(found)


@dataclass(frozen=True)
class CommandRecord:
    argv: list[str]
    cwd: str
    returncode: int
    duration_ms: int
    timed_out: bool = False
    stdout_tail: str = ""
    stderr_tail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "argv": self.argv,
            "cwd": self.cwd,
            "returncode": self.returncode,
            "duration_ms": self.duration_ms,
            "timed_out": self.timed_out,
            "stdout_tail": self.stdout_tail,
            "stderr_tail": self.stderr_tail,
        }


def _tail(text: str | None, limit: int = 600) -> str:
    if not text:
        return ""
    text = text.strip()
    return text if len(text) <= limit else "..." + text[-limit:]


def run_command(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: float = 120.0) -> CommandRecord:
    started = time.monotonic()
    try:
        result = subprocess.run(
            argv,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        duration_ms = int((time.monotonic() - started) * 1000)
        return CommandRecord(
            argv=argv,
            cwd=str(cwd),
            returncode=result.returncode,
            duration_ms=duration_ms,
            stdout_tail=_tail(result.stdout),
            stderr_tail=_tail(result.stderr),
        )
    except subprocess.TimeoutExpired as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr
        return CommandRecord(
            argv=argv,
            cwd=str(cwd),
            returncode=-1,
            duration_ms=duration_ms,
            timed_out=True,
            stdout_tail=_tail(stdout),
            stderr_tail=_tail(stderr),
        )


class AdapterRuntime:
    """Per-case adapter execution context."""

    def __init__(
        self,
        spec: AdapterSpec,
        case_dir: Path,
        tools: AdapterTools,
        timeout: float = 120.0,
    ) -> None:
        self.spec = spec
        self.case_dir = case_dir.resolve()
        self.tools = tools
        self.timeout = timeout
        self.src_dir = case_dir / "src"
        self.dst_dir = case_dir / "dst"
        self.work_dir = case_dir / "work"
        self.home_dir = self.work_dir / "home"
        self.tmp_dir = self.work_dir / "tmp"
        self.repo_dir = self.work_dir / "repo"
        self.cache_dir = self.work_dir / "cache"
        self.archive_path = self.work_dir / "archive.tar"

    @property
    def dest_tree_root(self) -> Path:
        if self.spec.family == "restic":
            return self.dst_dir / "src"
        return self.dst_dir

    def prepare_dirs(self) -> None:
        self.dst_dir.mkdir(parents=True, exist_ok=True)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.home_dir.mkdir(parents=True, exist_ok=True)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)

    def env(self) -> dict[str, str]:
        env = {key: value for key, value in os.environ.items() if not key.startswith("RESTIC_")}
        env.update(
            {
                "HOME": str(self.home_dir),
                "TMPDIR": str(self.tmp_dir),
                "TEMP": str(self.tmp_dir),
                "TMP": str(self.tmp_dir),
                "LC_ALL": "C",
                "LANG": "C",
                "TZ": "UTC",
            }
        )
        return env

    def _restic(self, *args: str) -> list[str]:
        binary = self.tools.restic(self.spec.version or "")
        return [str(binary), "--insecure-no-password", "-q", "-r", str(self.repo_dir), *args]

    def _restic_env(self) -> dict[str, str]:
        env = self.env()
        env["RESTIC_CACHE_DIR"] = str(self.cache_dir)
        return env

    def setup(self) -> list[CommandRecord]:
        """Commands needed before the first restore (repository init/backup, archive)."""
        self.prepare_dirs()
        records: list[CommandRecord] = []
        if self.spec.family == "restic":
            template = self.tools.restic_templates.get(self.spec.version or "")
            if template is not None and template.is_dir():
                # Reuse a freshly initialized, credential-free repository
                # skeleton to avoid repeating restic's slow key derivation per
                # case.  Each case still gets its own independent copy.
                shutil.copytree(template, self.repo_dir)
            else:
                records.append(
                    run_command(
                        self._restic("init"),
                        cwd=self.case_dir,
                        env=self._restic_env(),
                        timeout=self.timeout,
                    )
                )
            if not records or records[-1].returncode == 0:
                records.append(
                    run_command(
                        self._restic("backup", "--host", "linkrestore", "src"),
                        cwd=self.case_dir,
                        env=self._restic_env(),
                        timeout=self.timeout,
                    )
                )
        elif self.spec.family == "tar":
            tar = str(self.tools.system("tar"))
            records.append(
                run_command(
                    [tar, "-C", str(self.src_dir), "-cf", str(self.archive_path), "."],
                    cwd=self.case_dir,
                    env=self.env(),
                    timeout=self.timeout,
                )
            )
        return records

    def restore(self) -> list[CommandRecord]:
        """Execute one restore/copy/extract over the populated destination."""
        if self.spec.family == "restic":
            argv = self._restic(
                "restore",
                "latest",
                "--target",
                str(self.dst_dir),
                "--overwrite",
                self.spec.variant,
            )
            record = run_command(argv, cwd=self.case_dir, env=self._restic_env(), timeout=self.timeout)
        elif self.spec.family == "rsync":
            argv = [str(self.tools.system("rsync")), "-a", "--hard-links"]
            if self.spec.variant == "inplace":
                argv.append("--inplace")
            argv.extend([str(self.src_dir) + "/", str(self.dst_dir) + "/"])
            record = run_command(argv, cwd=self.case_dir, env=self.env(), timeout=self.timeout)
        elif self.spec.family == "tar":
            argv = [
                str(self.tools.system("tar")),
                "-C",
                str(self.dst_dir),
                "-xf",
                str(self.archive_path),
            ]
            if self.spec.variant == "overwrite":
                argv.append("--overwrite")
            record = run_command(argv, cwd=self.case_dir, env=self.env(), timeout=self.timeout)
        elif self.spec.family == "cp":
            argv = [
                str(self.tools.system("cp")),
                "-a",
                str(self.src_dir) + "/.",
                str(self.dst_dir) + "/",
            ]
            record = run_command(argv, cwd=self.case_dir, env=self.env(), timeout=self.timeout)
        else:  # pragma: no cover - defensive
            raise ValueError(f"unknown adapter family {self.spec.family!r}")
        return [record]


def probe_adapter_version(spec: AdapterSpec, tools: AdapterTools) -> str:
    """Return a human-readable resolved version for the adapter's tool."""
    try:
        if spec.family == "restic":
            binary = tools.restic(spec.version or "")
            result = subprocess.run(
                [str(binary), "version"], capture_output=True, text=True, timeout=30, check=False
            )
            return (result.stdout or result.stderr).strip().splitlines()[0]
        name = {"rsync": "rsync", "tar": "tar", "cp": "cp"}[spec.family]
        binary = tools.system(name)
        result = subprocess.run(
            [str(binary), "--version"], capture_output=True, text=True, timeout=30, check=False
        )
        return (result.stdout or result.stderr).strip().splitlines()[0]
    except (ToolMissing, OSError, IndexError):
        return "unavailable"
