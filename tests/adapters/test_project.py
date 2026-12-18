from hashlib import sha256
from shutil import copytree

import pytest

from jlceda_sipi.adapters.jlceda import discover
from jlceda_sipi.contracts import ContractError


def test_folder_scope_and_last_live_record(project):
    first, second = discover(project.parent)
    assert discover(project) == (first, second)
    assert first.relative_path == "pcb/a.epcb2"
    assert first.document.uuid == "doc-a"
    assert second.document.title == "PCB-b||v1"
    board = project.parent / first.relative_path
    assert first.file_sha256 == sha256(board.read_bytes()).hexdigest()
    other = copytree(project.parent, project.parent / "copy")
    assert discover(other)[0] != first
    # Ignore non-PCB changes, obsolete values and optional final terminator.
    text = board.read_text(encoding="utf-8").replace("123", "456").replace("42", "7")
    board.write_text(text + "|", encoding="utf-8")
    changed = discover(project)[0]
    assert changed.document == first.document
    assert changed.file_sha256 != first.file_sha256
    board.write_text(text + '|\n{"type":"LINE","id":"P1"}||', encoding="utf-8")
    assert discover(project)[0].document.state_sha256 != first.document.state_sha256


@pytest.mark.parametrize("record", [
    b'{"type":"LINE","id":"N1"}||{',
    b'{"type":"LINE","id":"N1"}||null|',
    b'{"type":"LINE","id":"N1"}||{"x":NaN}|',
    b'{"type":"LINE","id":"N1"}||{"x":1,"x":2}|',
    b'{"type":"LINE","id":"N1"}||{"x":1}||',
    b'\xff',
])
def test_bad_record_not_a_deletion(project, record):
    path = project.parent / "pcb/a.epcb2"
    path.write_bytes(path.read_bytes() + b"\n" + record)
    with pytest.raises(ContractError, match="BAD_RECORD.*pcb/a.epcb2:10") as caught:
        discover(project)
    assert str(project.parent) not in str(caught.value)


@pytest.mark.parametrize(("old", "new", "code"), [
    ("doc-b", "doc-a", "AMBIGUOUS_BOARD"),
    ("PCB-b", "PCB-a", "AMBIGUOUS_BOARD"),
    ('{"title":"PCB-b||v1"}', "", "MISSING_META"),
    ('"type":"LINE"', '"type":"RULE"', "EMPTY_BOARD"),
    ('"PCB"', '"DEVICE"', "NO_PCB"),
])
def test_invalid_directory(project, old, new, code):
    path = project.parent / "pcb/b.epcb2"
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    with pytest.raises(ContractError, match=code):
        discover(project)
