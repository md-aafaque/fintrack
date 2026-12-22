"""The shell launcher for Linux and macOS. (CI also runs setup.sh and a real PDF print through it.)"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).parents[1]
pytestmark = pytest.mark.skipif(os.name == "nt", reason="needs a POSIX shell; Windows uses fin.bat")


@pytest.fixture
def checkout(tmp_path):
    """A set-up project folder (with a space in its name) whose .venv forwards to the Python running the tests."""
    root = tmp_path / "my project"
    (root / ".venv" / "bin").mkdir(parents=True)
    shutil.copy2(REPO / "fin", root / "fin")
    python = root / ".venv" / "bin" / "python"
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    python.chmod(0o755)
    return root


def run(launcher, *args, cwd):
    return subprocess.run([str(launcher), *args], cwd=cwd, capture_output=True, text=True, timeout=120)


def test_its_own_folder_is_the_project_wherever_you_run_it(checkout, tmp_path):
    r = run(checkout / "fin", "init", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert (checkout / "config.toml").is_file() and not (tmp_path / "config.toml").exists()


def test_it_works_through_a_symlink(checkout, tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "fin").symlink_to(checkout / "fin")
    assert run(tmp_path / "bin" / "fin", "init", cwd=tmp_path).returncode == 0
    assert (checkout / "config.toml").is_file()


def test_failures_reach_the_shell(checkout, tmp_path):
    assert run(checkout / "fin", "import", "no-such-file.csv", cwd=tmp_path).returncode == 1


def test_before_setup_it_says_what_to_do(checkout, tmp_path):
    shutil.rmtree(checkout / ".venv")
    r = run(checkout / "fin", "summary", cwd=tmp_path)
    assert r.returncode == 1 and "./setup.sh" in r.stderr
