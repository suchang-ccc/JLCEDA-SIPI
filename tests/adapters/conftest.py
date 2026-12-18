"""Invented offline samples only; no editor or real project is accessed."""

import pytest


@pytest.fixture
def project(tmp_path):
    pcb = tmp_path / "pcb"
    pcb.mkdir()
    index = tmp_path / "sample.eprj3"
    index.write_text('{"boards":[],"pcb_count":0}', encoding="utf-8")
    for name in ("a", "b"):
        (pcb / f"{name}.epcb2").write_text(
            '{"type":"DOCHEAD"}||{"docType":"FOOTPRINT","uuid":"lib"}|\n'
            '{"type":"META","id":"META"}||{"title":"not a board"}|\n'
            '{"type":"LINE","id":"lib-line"}||{"x":123}|\n'
            '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"doc-' + name + '"}|\n'
            '{"type":"META","id":"META"}||{"title":"PCB-' + name + '||v1"}|\n'
            '{"type":"LINE","id":"P1"}||{"netName":"TX_P","width":42}|\n'
            '{"type":"LINE","id":"P1"}|||\n'
            '{"type":"LINE","id":"N1"}||{"netName":"TX_N","width":5,"layerId":1,'
            '"startX":0,"startY":-5,"endX":100,"endY":-5,"locked":false}|\n'
            '{"type":"LINE","id":"P1"}||{"netName":"TX_P","width":5,"layerId":1,'
            '"startX":0,"startY":5,"endX":100,"endY":5,"locked":false}',
            encoding="utf-8",
        )
    return index
