import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
PROBE = Path(__file__).with_name("probe_offline_report.mjs")
BUILD_REPORT = ROOT / "tests" / "fixtures" / "report" / "build_synthetic_report.py"


def _browser():
    requested = os.environ.get("H01_BROWSER")
    candidates = [requested] if requested else []
    if os.name == "nt":
        for root in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"),
                     os.environ.get("LOCALAPPDATA")):
            if root:
                candidates.extend((
                    str(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                    str(Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                ))
    elif os.name == "posix":
        candidates.extend((
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ))
        candidates.extend(shutil.which(name) for name in
                          ("chromium", "chromium-browser", "google-chrome", "microsoft-edge"))
    return next((Path(item) for item in candidates if item and Path(item).is_file()), None)


def _node24():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node 24 is not available")
    version = subprocess.run([node, "--version"], check=True, text=True, capture_output=True).stdout.strip()
    if not version.startswith("v24."):
        pytest.skip(f"Node 24 is required; found {version}")
    return node


def _build_report(destination, *, failure=False):
    command = [sys.executable, "-B", str(BUILD_REPORT), str(destination)]
    if failure:
        command.append("--failure")
    subprocess.run(command, cwd=ROOT, check=True, text=True, capture_output=True, timeout=30)
    return destination / "report.html"


def test_offline_browser_probe_checks_synthetic_normal_and_failure_reports(tmp_path):
    node = _node24()
    browser = _browser()
    if browser is None:
        pytest.skip("A system Chromium/Edge executable is not available")

    normal = _build_report(tmp_path / "normal")
    failed = _build_report(tmp_path / "failed", failure=True)
    output = tmp_path / "probe"
    result = subprocess.run(
        [node, str(PROBE), "--normal", str(normal), "--failed", str(failed),
         "--out", str(output), "--browser", str(browser)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads((output / "probe.json").read_text(encoding="utf-8"))
    assert evidence["passed"] is True
    assert {item["name"] for item in evidence["cases"]} == {"normal", "failed"}
    assert all(item["network"]["external_count"] == 0 for item in evidence["cases"])
    assert all(assertion["passed"] for assertion in evidence["assertions"])
    screenshots = [item for case in evidence["cases"] for item in case["screenshots"]]
    assert {item["name"] for item in screenshots} == {
        "normal-full.png", "normal-segment.png", "normal-p.png", "normal-n.png", "failed-full.png",
    }
    for screenshot in screenshots:
        content = (output / screenshot["name"]).read_bytes()
        assert content.startswith(b"\x89PNG\r\n\x1a\n")
        assert len(content) == screenshot["bytes"]


@pytest.mark.parametrize(("arguments", "message"), [
    (["--normal", "missing.html", "--failed", "other.html"], "--normal must name a report file"),
    (["--normal", "same.html", "--failed", "same.html"], "--normal and --failed must name different files"),
])
def test_probe_rejects_invalid_inputs_before_starting_a_browser(tmp_path, arguments, message):
    node = _node24()
    if "same.html" in arguments:
        (tmp_path / "same.html").write_text("not used", encoding="utf-8")
    result = subprocess.run(
        [node, str(PROBE), *arguments, "--out", str(tmp_path / "probe")],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert message in result.stderr
    assert not (tmp_path / "probe").exists()


def test_probe_refuses_to_overwrite_an_existing_output_directory(tmp_path):
    node = _node24()
    browser = _browser()
    if browser is None:
        pytest.skip("A system Chromium/Edge executable is not available")
    normal = _build_report(tmp_path / "normal")
    failed = _build_report(tmp_path / "failed", failure=True)
    output = tmp_path / "existing"
    output.mkdir()
    marker = output / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    result = subprocess.run(
        [node, str(PROBE), "--normal", str(normal), "--failed", str(failed),
         "--out", str(output), "--browser", str(browser)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert marker.read_text(encoding="utf-8") == "keep"
    assert not (output / "probe.json").exists()
