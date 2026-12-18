"""Explicit-session capture. CLI output and document source stay in memory only."""

from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess

from jlceda_sipi.contracts import (
    ContractError, RawBoard, Selection, from_document, to_document,
)

from ._geometry import project_geometry
from ._project import Board, decode, digest, discover, documents, reject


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
    live_fills, routes = {}, {}
    live = documents(BytesIO(result["source"].encode("utf-8")), "session",
                     live_fills=live_fills, live_routes=routes)
    matching = [doc for doc in live if doc.uuid == board.document.uuid]
    if matching != [board.document]:
        reject("SOURCE_CHANGED", "Editor and selected PCB differ; verify unsaved edits")
    nets = {leg["net"] for leg in pair.values()}
    for group, kind in (("lines", "LINE"), ("arcs", "ARC"), ("vias", "VIA")):
        expected = {(key, net) for (uuid, category, key), net in routes.items()
                    if uuid == before[1] and category == kind and net in nets}
        observed = {(row["id"], row["net"]) for row in result[group]}
        if expected != observed or len(expected) != len(result[group]):
            reject("INCOMPLETE_ROUTES", "Primitive IDs or nets differ from live source", "/" + group)
    return {key: value for (uuid, key), value in live_fills.items() if uuid == before[1]}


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
