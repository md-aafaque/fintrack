from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from fintrack.categorize import default_categories_frame, default_rules_frame
from fintrack.config import load_config
from fintrack.defaults import DEFAULT_CONFIG_TOML
from fintrack.demo import OWNER, write_demo_statements
from fintrack.importer import run_import
from fintrack.util import write_csv_atomic


def make_project(root: Path, self_names: tuple[str, ...] = (OWNER,), llm: bool = False):
    root.mkdir(parents=True, exist_ok=True)
    text = DEFAULT_CONFIG_TOML.replace("self_names = []", f"self_names = {list(self_names)!r}".replace("'", '"'))
    if not llm:
        text = text.replace("enabled = true", "enabled = false")
    (root / "config.toml").write_text(text, encoding="utf-8")
    cfg = load_config(root)
    for d in (cfg.data_dir, cfg.inbox_dir, cfg.archive_dir, cfg.reports_dir):
        d.mkdir(parents=True, exist_ok=True)
    write_csv_atomic(default_categories_frame(), cfg.categories_csv)
    write_csv_atomic(default_rules_frame(), cfg.rules_csv)
    return cfg


@pytest.fixture(scope="session")
def demo_files(tmp_path_factory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("statements")
    paths = write_demo_statements(folder)
    return {p.name.removeprefix("SAMPLE "): p for p in paths}


@pytest.fixture(scope="session")
def imported_project(tmp_path_factory, demo_files):
    """A project with every demo statement imported (read-only for tests; copy before mutating)."""
    root = tmp_path_factory.mktemp("project")
    cfg = make_project(root)
    results, _ = run_import(cfg, list(demo_files.values()))
    assert all(r.status == "imported" for r in results), [(r.path.name, r.status, r.message) for r in results]
    return cfg


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path / "proj")


@pytest.fixture
def project_copy(tmp_path, imported_project):
    dest = tmp_path / "copy"
    shutil.copytree(imported_project.root, dest)
    return load_config(dest)
