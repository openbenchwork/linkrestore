from __future__ import annotations

import os
from pathlib import Path

import pytest

from linkrestore.adapters import AdapterTools, build_adapters
from linkrestore.corpus import generate_corpus
from linkrestore.model import load_corpus
from linkrestore.runner import ScratchManager

ROOT = Path(__file__).resolve().parents[1]


def selected_restic_versions() -> list[str]:
    raw = os.environ.get("LINKRESTORE_RESTIC_VERSIONS", "0.19.1,0.20.0")
    return [v.strip() for v in raw.split(",") if v.strip()]


RESTIC_VERSIONS = selected_restic_versions()


@pytest.fixture(scope="session")
def project_root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def corpus():
    return load_corpus(str(ROOT / "fixtures" / "corpus.json"))


@pytest.fixture(scope="session")
def fixtures_by_id(corpus):
    return {f.id: f for f in corpus}


@pytest.fixture(scope="session")
def generated_corpus():
    return generate_corpus()


@pytest.fixture
def adapter_specs():
    return build_adapters()


@pytest.fixture
def adapter_map(adapter_specs):
    return {spec.name: spec for spec in adapter_specs}


@pytest.fixture(scope="session")
def live_tools(project_root):
    return AdapterTools(runtime_dir=project_root / ".runtime")


@pytest.fixture
def live_scratch(project_root):
    manager = ScratchManager(project_root / ".runtime" / "pytest-scratch")
    with manager:
        yield manager
