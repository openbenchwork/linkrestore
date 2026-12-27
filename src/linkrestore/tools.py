"""Pinned restic binary downloads and system tool discovery.

Restic release assets are pinned by URL, compressed SHA-256 (from the
upstream ``SHA256SUMS`` file) and decompressed binary SHA-256.  Only Linux
x86_64 is supported, matching the CI runner and development host.
"""

from __future__ import annotations

import bz2
import hashlib
import os
import shutil
import subprocess
import tempfile
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import __version__


class ToolMissing(RuntimeError):
    """A required external tool or pinned binary is unavailable."""


class ToolVerificationError(RuntimeError):
    """A downloaded or installed binary failed pin verification."""


@dataclass(frozen=True)
class ResticRelease:
    version: str
    tag: str
    asset: str
    url: str
    compressed_sha256: str
    binary_sha256: str
    affects_issue_22085: bool


def _release(version: str, compressed_sha256: str, binary_sha256: str, affects: bool) -> ResticRelease:
    tag = f"v{version}"
    asset = f"restic_{version}_linux_amd64.bz2"
    return ResticRelease(
        version=version,
        tag=tag,
        asset=asset,
        url=f"https://github.com/restic/restic/releases/download/{tag}/{asset}",
        compressed_sha256=compressed_sha256,
        binary_sha256=binary_sha256,
        affects_issue_22085=affects,
    )


RESTIC_RELEASES: dict[str, ResticRelease] = {
    "0.19.1": _release(
        "0.19.1",
        "f415415624dcc452f2a02b8c33641791a8c6d6d3b65bbb3543fcf9a25151585c",
        "20d4142678d0d95ec11a4759def1b73fd9190abc9ca19e4b62d067c0b387e639",
        affects=True,
    ),
    "0.20.0": _release(
        "0.20.0",
        "0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7",
        "c109579d3a1a4d26094bef5400ac5645fceb1043414c05f51b8fb48272001c72",
        affects=False,
    ),
}
DEFAULT_RESTIC_VERSIONS = ["0.19.1", "0.20.0"]


def default_runtime_dir() -> Path:
    return Path(os.environ.get("LINKRESTORE_RUNTIME_DIR", ".runtime"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def restic_install_path(version: str, runtime_dir: Path | None = None) -> Path:
    root = runtime_dir if runtime_dir is not None else default_runtime_dir()
    return root / "tools" / f"restic-{version}" / "restic"


def verify_restic_binary(version: str, binary: Path) -> None:
    release = RESTIC_RELEASES[version]
    if not binary.is_file():
        raise ToolMissing(f"restic {version} binary not found at {binary}")
    actual = sha256_file(binary)
    if actual != release.binary_sha256:
        raise ToolVerificationError(
            f"restic {version} at {binary} has sha256 {actual}, expected {release.binary_sha256}"
        )


def resolve_restic_binary(version: str, runtime_dir: Path | None = None) -> Path:
    """Locate and verify a pinned restic binary; never downloads."""
    if version not in RESTIC_RELEASES:
        raise ToolMissing(f"unknown pinned restic version {version!r}")
    binary = restic_install_path(version, runtime_dir)
    verify_restic_binary(version, binary)
    return binary.resolve()


def install_restic(
    version: str,
    runtime_dir: Path | None = None,
    *,
    download_dir: Path | None = None,
    force: bool = False,
) -> Path:
    """Install the pinned restic binary into ``.runtime/tools/restic-<version>/``."""
    if version not in RESTIC_RELEASES:
        raise ToolMissing(f"unknown pinned restic version {version!r}")
    release = RESTIC_RELEASES[version]
    target = restic_install_path(version, runtime_dir)
    if target.is_file() and not force and sha256_file(target) == release.binary_sha256:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    dl_dir = download_dir if download_dir is not None else target.parent
    dl_dir.mkdir(parents=True, exist_ok=True)
    archive = dl_dir / release.asset
    if force or not archive.is_file() or sha256_file(archive) != release.compressed_sha256:
        request = urllib.request.Request(release.url, headers={"User-Agent": f"linkrestore/{__version__}"})
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                data = response.read()
        except OSError as exc:  # pragma: no cover - network failure path
            raise ToolMissing(f"failed to download {release.url}: {exc}") from exc
        archive.write_bytes(data)
    compressed_sha = sha256_file(archive)
    if compressed_sha != release.compressed_sha256:
        archive.unlink(missing_ok=True)
        raise ToolVerificationError(
            f"{release.asset} sha256 {compressed_sha} does not match pinned {release.compressed_sha256}"
        )
    binary_bytes = bz2.decompress(archive.read_bytes())
    binary_sha = hashlib.sha256(binary_bytes).hexdigest()
    if binary_sha != release.binary_sha256:
        raise ToolVerificationError(
            f"decompressed restic {version} sha256 {binary_sha} does not match pinned {release.binary_sha256}"
        )
    fd, tmp_name = tempfile.mkstemp(prefix="restic-", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(binary_bytes)
        tmp_path.chmod(0o755)
        os.replace(tmp_path, target)
    finally:
        tmp_path.unlink(missing_ok=True)
    verify_restic_binary(version, target)
    return target


def first_line(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    text = (result.stdout or result.stderr).strip()
    if result.returncode != 0 or not text:
        raise ToolMissing(f"command failed: {' '.join(command)}")
    return text.splitlines()[0]


def restic_version(binary: Path) -> str:
    return first_line([str(binary), "version"])


def system_tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise ToolMissing(f"system tool {name!r} not found on PATH")
    return found


def collect_system_tool_versions() -> dict[str, str]:
    """Best-effort version strings for rsync/tar/cp used by the system adapters."""
    versions: dict[str, str] = {}
    candidates = [
        ("rsync", [system_tool("rsync"), "--version"]),
        ("tar", [system_tool("tar"), "--version"]),
        ("cp", [system_tool("cp"), "--version"]),
    ]
    for name, command in candidates:
        try:
            versions[name] = first_line(command)
        except ToolMissing:
            versions[name] = "missing"
    return versions


def collect_tool_versions(runtime_dir: Path | None = None) -> dict[str, Any]:
    """Collect versions and hashes for available pinned restic binaries and system tools."""
    restic: dict[str, Any] = {}
    for version, release in RESTIC_RELEASES.items():
        path = restic_install_path(version, runtime_dir)
        entry: dict[str, Any] = {
            "path": str(path),
            "pinned_compressed_sha256": release.compressed_sha256,
            "pinned_binary_sha256": release.binary_sha256,
            "url": release.url,
            "affects_issue_22085": release.affects_issue_22085,
        }
        if path.is_file():
            actual = sha256_file(path)
            entry["installed"] = actual == release.binary_sha256
            entry["actual_sha256"] = actual
            if entry["installed"]:
                entry["version_output"] = restic_version(path)
        else:
            entry["installed"] = False
        restic[version] = entry
    return {"restic": restic, "system": collect_system_tool_versions()}


def release_metadata() -> list[dict[str, Any]]:
    return [asdict(RESTIC_RELEASES[v]) for v in RESTIC_RELEASES]
