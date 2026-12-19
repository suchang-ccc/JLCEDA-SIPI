"""Explicit-session capture. CLI output and document source stay in memory only."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess

from jlceda_sipi.contracts import (
    ContractError, RawBoard, Selection, from_document, to_document,
)
from jlceda_sipi.contracts.copper import CopperWitness, raw_sha256

from ._copper import verify_copper_source
from ._geometry import project_geometry
from ._project import Board, decode, digest, discover, reject, saved_bytes
from ._source import verify_sources


@dataclass(frozen=True, slots=True)
class Session:
    session_id: str
    board: Board | None = None
    timeout_ms: int = 60_000


def _run(session, *args):
    try:
        result = subprocess.run(
            ["lceda-pro", *args], capture_output=True, timeout=session.timeout_ms / 1000 + 2,
            stdin=subprocess.DEVNULL, check=False,
        )
        envelope = decode(result.stdout.decode("utf-8-sig"))
    except subprocess.TimeoutExpired:
        reject("TIMEOUT", "JLCEDA did not respond within the capture budget")
    except OSError:
        reject("CLI_UNAVAILABLE", "Cannot start lceda-pro")
    except (ValueError, RecursionError):
        reject("INVALID_RESPONSE", "Expected a JSON response from lceda-pro")
    if not isinstance(envelope, dict):
        reject("INVALID_RESPONSE", "Expected a CLI envelope")
    if result.returncode or envelope.get("ok") is not True:
        error = envelope.get("error")
        if isinstance(error, dict) and error.get("code") == "REQUEST_TIMEOUT":
            reject("TIMEOUT", "JLCEDA timed out; discard this capture")
        reject("CLI_FAILED", "JLCEDA command failed")
    if not envelope.get("value"):
        reject("EMPTY_RESULT", "No capture result")
    return envelope["value"]


def _verify_session(session):
    listing = _run(session, "session", "list")
    rows = listing.get("sessions") if isinstance(listing, dict) else listing
    if not isinstance(rows, list):
        reject("INVALID_RESPONSE", "Expected a session list")
    matches = [row for row in rows if isinstance(row, dict)
               and str(row.get("sessionId", row.get("id", ""))) == session.session_id]
    if len(matches) != 1:
        reject("SESSION_REQUIRED", "Select exactly one live session")
    path = matches[0].get("projectPath", matches[0].get("path"))
    if not isinstance(path, str) or not Path(path).is_absolute():
        reject("PROJECT_MISMATCH", "Session has no local project path")
    if Path(path).resolve() != session.board.index:
        reject("PROJECT_MISMATCH", "Session does not point to the selected project")


def _safe_name(value):
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", value):
        return value
    return "unknown"


def _check_result(result, board, pair):
    if not isinstance(result, dict) or not isinstance(result.get("errors"), list):
        reject("INVALID_RESPONSE", "Missing invocation status")
    if result["errors"]:
        problem = result["errors"][0]
        code = _safe_name(problem.get("code"))
        method = _safe_name(problem.get("method"))
        version = _safe_name(result.get("version"))
        ids = (problem["id"],) if problem.get("id") else ()
        reject(code, f"JLCEDA {version}: read failed ({method})", ids=ids)
    before = result["before"]
    if (not isinstance(before, list) or len(before) != 3 or before[1] != board.document.uuid
            or not all(isinstance(x, str) and x.strip() for x in before)):
        reject("WRONG_BOARD", "Expected an active PCB with project, document and tab identity")
    if result["after"] != before:
        reject("BOARD_CHANGED", "Active PCB changed during capture")
    if result["pair"] != pair:
        reject("SELECTION_MISMATCH", "Returned selection differs from requested endpoints")
    if (result["coordinates_unit"], result["x_positive"], result["y_positive"]) != ("mil", "right", "up"):
        reject("UNKNOWN_UNITS", "Unexpected editor coordinates or axes")
    return verify_sources(result, board, pair)


def capture(session: Session, selection: Selection) -> RawBoard:
    """Read one previously discovered PCB; never open or switch a document."""
    if not isinstance(session, Session) or not isinstance(session.board, Board):
        reject("BOARD_REQUIRED", "Select an explicit discovered PCB")
    if (not isinstance(session.session_id, str)
            or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]*", session.session_id)
            or type(session.timeout_ms) is not int or not 1 <= session.timeout_ms <= 86_400_000):
        reject("SESSION_REQUIRED", "Expected an explicit session ID and valid timeout")
    if not isinstance(selection, Selection):
        reject("SELECTION_REQUIRED", "Expected an explicit P/N selection")
    request = to_document(selection)
    from_document(Selection, request)
    board = session.board
    inventory = discover(board.index)
    if board not in inventory:
        reject("STALE_BOARD", "PCB selection has changed since discovery")
    args = json.dumps({"pair": request["pair"], "uuid": board.document.uuid}, allow_nan=False)
    try:
        _verify_session(session)
        result = _run(
            session, "invoke", "--session", session.session_id, "--code-file",
            str(Path(__file__).with_name("read.js")), "--args", args,
            "--timeout", str(session.timeout_ms),
        )
        fills = _check_result(result, board, request["pair"])
        _verify_session(session)
        if inventory != discover(board.index):
            reject("SOURCE_CHANGED", "Source files changed during capture")
        raw = project_geometry(result, fills)
        raw.update(
            version="1.0", kind="jlceda-cli", selection=request,
            board_id=digest([result["before"][0], board.relative_path, board.document.uuid]),
            revision=board.document.state_sha256, editor_version=result["version"],
            coordinates_unit=result["coordinates_unit"], x_positive=result["x_positive"],
            y_positive=result["y_positive"],
        )
        # Distinct from the byte-for-byte file hash. No tab, path or timing data.
        raw["input_sha256"] = digest(raw)
        return from_document(RawBoard, raw)
    except ContractError:
        raise
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, ArithmeticError, OSError):
        reject("INVALID_RESPONSE", "Incomplete or malformed JLCEDA result")


def capture_with_copper(session: Session, selection: Selection) -> tuple[RawBoard, CopperWitness]:
    """Perform one ordinary capture and opt in to unverified native evidence."""
    raw = capture(session, selection)
    board = session.board  # capture required this exact Board token and verified its sources.
    try:
        content = saved_bytes(board)
    except OSError:
        reject("PROJECT_IO", "Cannot reread the selected PCB for native copper evidence")
    witness = verify_copper_source(content, raw, pcb_uuid=board.document.uuid,
                                   pcb_sha256=board.file_sha256, raw_sha256=raw_sha256(raw))
    return raw, witness
