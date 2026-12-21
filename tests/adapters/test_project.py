from hashlib import sha256
from io import BytesIO
from math import copysign
from shutil import copytree

import pytest

from jlceda_sipi.adapters.jlceda import discover
from jlceda_sipi.adapters.jlceda._project import documents
from jlceda_sipi.contracts import ContractError


_SYNTHETIC_BAD_VALUES = [
    b"1e-9999", b"-2.0E-9999", b"1e9999", b"Infinity", b"-Infinity", b"NaN",
    str(10**400).encode("ascii"), rb'"\ud800"', rb'{ "\udfff": true }',
    rb'{"\u79c1":1,"\u79c1":2}', b"invalid", b'"\xff"',
]


@pytest.mark.parametrize("value", _SYNTHETIC_BAD_VALUES)
def test_bad_index_never_exposes_json_or_parser_error(project, value):
    project.write_bytes(b'{"synthetic-sealed-field":' + value + b'}')
    with pytest.raises(ContractError) as caught:
        discover(project)
    diagnostic, = caught.value.diagnostics.items
    assert (diagnostic.code, diagnostic.message) == ("BAD_INDEX", "Invalid .eprj3 index")
    assert caught.value.__context__ is None and caught.value.__cause__ is None


@pytest.mark.parametrize("value", _SYNTHETIC_BAD_VALUES)
def test_bad_record_never_becomes_a_logical_revision(project, value):
    path = project.parent / "pcb/a.epcb2"
    path.write_bytes(path.read_bytes() + b'\n{"type":"LINE","id":"P1"}||'
                     b'{"synthetic-sealed-field":' + value + b'}')
    with pytest.raises(ContractError) as caught:
        discover(project)
    diagnostic, = caught.value.diagnostics.items
    assert (diagnostic.code, diagnostic.message) == ("BAD_RECORD", "pcb/a.epcb2:10: malformed record")
    assert caught.value.__context__ is None and caught.value.__cause__ is None


@pytest.mark.parametrize(("old", "new", "line"), [
    (b'"doc-a"', rb'"\ud800"', 4),
    (b'"type":"DOCHEAD"', rb'"type":"DOCHEAD","\udfff":"synthetic-sealed-value"', 1),
])
def test_bad_record_identity_and_header_members_are_rejected(project, old, new, line):
    path = project.parent / "pcb/a.epcb2"
    path.write_bytes(path.read_bytes().replace(old, new, 1))
    with pytest.raises(ContractError, match=rf"BAD_RECORD.*pcb/a.epcb2:{line}") as caught:
        discover(project)
    assert caught.value.__context__ is None and caught.value.__cause__ is None


def test_synthetic_valid_record_values_are_not_reencoded_or_narrowed():
    large = 10**300 + 1
    prefix = (
        b'{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"synthetic-doc"}|\n'
        b'{"type":"META","id":"META"}||{"title":"synthetic board"}|\n'
        b'{"type":"LINE","id":"synthetic-line"}||'
    )
    escaped = (
        rb'{"\u7ebf":["\ud83d\ude00",5e-324,-0.0e-9999,' + str(large).encode("ascii") + b']}'
    )
    literal = ('{"线":["😀",5e-324,-0.0,' + str(large) + ']}').encode("utf-8")
    states = {}
    first, = documents(BytesIO(prefix + escaped), "synthetic source", state_records=states)
    second, = documents(BytesIO(prefix + literal), "synthetic source")
    assert first.state_sha256 == second.state_sha256
    text, subnormal, zero, integer = states["synthetic-doc"]["LINE", "synthetic-line"]["线"]
    assert text == "😀" and subnormal == float.fromhex("0x0.0000000000001p-1022")
    assert type(zero) is float and zero == 0 and copysign(1, zero) == -1
    assert type(integer) is int and integer == large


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
