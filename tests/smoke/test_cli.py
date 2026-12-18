from importlib.metadata import version
import os
from pathlib import Path
import subprocess
import sys
import sysconfig

import pytest


MODULE = (sys.executable, "-I", "-m", "jlceda_sipi")
CONSOLE = Path(sysconfig.get_path("scripts")) / (
    "jlcsipi.exe" if os.name == "nt" else "jlcsipi"
)


def run(*command, cwd):
    env = {**os.environ, "PATH": "", "PYTHONPATH": ""}
    return subprocess.run(
        command, cwd=cwd, env=env, capture_output=True, text=True, timeout=15
    )


@pytest.mark.parametrize("command", [(CONSOLE, "--help"), MODULE])
def test_help_from_outside_checkout(tmp_path, command):
    result = run(*command, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "usage: jlcsipi" in result.stdout
    assert "--version" in result.stdout
    assert not result.stderr


def test_version_matches_installed_distribution(tmp_path):
    result = run(*MODULE, "--version", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"jlcsipi {version('jlceda-sipi')}"
    assert not result.stderr


@pytest.mark.parametrize("argument", ["analyze", "--vers"])
def test_unknown_command_has_no_result(tmp_path, argument):
    result = run(CONSOLE, argument, cwd=tmp_path)
    assert result.returncode == 2
    assert "error:" in result.stderr
    assert argument in result.stderr
    assert not result.stdout


def test_import_without_editor_or_solver(tmp_path):
    result = run(
        sys.executable,
        "-I",
        "-c",
        "import sys, jlceda_sipi; assert jlceda_sipi.__version__; "
        "assert not {'numpy', 'scipy', 'shapely', 'jsonschema'} & sys.modules.keys()",
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
