"""Opt-in local smoke check; opens and closes a new headless public B01 copy only."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
import time
from zipfile import ZipFile

from jlceda_sipi.adapters.jlceda import Session, capture, discover
from jlceda_sipi.contracts import Selection, loads


COMMIT = "0322560"


def cli(command, *args):
    result = subprocess.run(["lceda-pro", command, *args], capture_output=True, timeout=50)
    envelope = json.loads(result.stdout)
    if result.returncode or envelope.get("ok") is not True:
        # Don't include full CLI responses: they may contain paths or identities.
        if "notLoaded" in json.dumps(envelope):
            raise RuntimeError("notLoaded")
        raise RuntimeError(f"Public B01 smoke CLI {command} failed")
    return envelope["value"]


def observe(copy, index, session_id):
    script = copy / "tests/fixtures/board_a/observe_editor.js"
    for attempt in range(3):
        try:
            return cli("invoke", "--session", session_id, "--timeout", "30000",
                       "--code-file", str(script), "--args",
                       json.dumps({"projectPath": index.as_posix()}))
        except RuntimeError as error:
            if str(error) != "notLoaded" or attempt == 2:
                raise
            time.sleep(3)


def check(copy):
    archive = copy / "b01.zip"
    subprocess.run(["git", "archive", "--format=zip", f"--output={archive}", COMMIT,
                    "examples/boards/A", "tests/fixtures/board_a"], check=True)
    with ZipFile(archive) as bundle:
        bundle.extractall(copy)
    fixture = copy / "examples/boards/A"
    index = (fixture / "SIPI_A_Uniform/SIPI_A_Uniform.eprj3").resolve(strict=True)
    assert index.is_relative_to(copy)
    pcb = index.parent / "pcb/SIPI_A_Uniform.epcb2"
    selection = loads(Selection, (fixture / "selection.v1.json").read_bytes())

    def hashes():
        return tuple(sha256(file.read_bytes()).hexdigest() for file in (index, pcb))

    archive_hashes = hashes()
    opened = cli("open", "--headless", "true", "--path", index.as_posix())
    # No closing unless we can first bind the returned session to this fresh copy.
    assert Path(opened["path"]).resolve() == index and opened["headless"] is True
    assert opened["sessionId"]
    sid = str(opened["sessionId"])
    ready_hashes = None
    try:
        time.sleep(3)
        observed = observe(copy, index, sid)
        assert observed["saved"] is None
        ready_hashes = hashes()
        board, = discover(index)
        session = Session(sid, board)
        first = capture(session, selection)
        second = capture(session, selection)
        assert first == second
        assert first.selection == selection
        assert len(first.lines) == 2 and not first.arcs and not first.vias
        assert len(first.pads) == 4
        assert {x.id for x in first.lines} == {x["id"] for x in observed["lines"]}
        assert {(x.id, x.endpoint, x.net) for x in first.pads} == {
            (x["id"], x["endpoint"], x["net"]) for x in observed["pads"]
        }
        assert first.coordinates_unit == first.stack_unit == observed["stackupUnit"] == "mil"
        assert all(pour.fill_status == "unknown" for pour in first.pours)
        assert {pour.parent_id for pour in first.pours} == {observed["boundary"]["id"]}
        assert hashes() == ready_hashes
        print(f"B01 {COMMIT}, editor {first.editor_version}, two identical captures")
        print(f"line / pad / pour counts: {len(first.lines)} / {len(first.pads)} / {len(first.pours)}")
        print("stack:", [(row.id, row.kind, row.thickness, row.er) for row in first.layers])
        print("diagnostics:", [item.code for item in first.diagnostics.items])
        print("input_sha256:", first.input_sha256)
        print("archive SHA-256 (index, PCB):", *archive_hashes)
        print("capture SHA-256 (index, PCB):", *ready_hashes)
    finally:
        cli("session", "close", "--session", sid, "--destroy", "true")
        if ready_hashes is not None:
            assert hashes() == ready_hashes
            print("Both source files stayed byte-identical after loading, capture and close.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="sipi-d01-a-") as tmp:
        check(Path(tmp).resolve())
