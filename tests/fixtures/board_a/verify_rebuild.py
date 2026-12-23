"""Offline B01 kit verifier. No editor, network, user identity or measurement input."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re


NAME = "SIPI_A_Uniform"
INDEX = f"{NAME}.eprj3"
PCB_FILE = f"pcb/{NAME}.epcb2"


def expect(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def project_files(root):
    index, pcb = root / INDEX, root / PCB_FILE
    expect(all(p.is_file() and p.resolve().is_relative_to(root.resolve()) for p in (index, pcb)),
           "missing B01 files or external file link")
    expect(len(list(root.glob("*.eprj3"))) == len(list(pcb.parent.glob("*.epcb2"))) == 1,
           "ambiguous B01 project identity")
    return index.read_bytes(), pcb.read_bytes()


def records(data):
    """Resolve the latest record and tombstones within each native document."""
    doc = None
    docs = set()
    latest = {}
    for line in data.decode("utf-8-sig").splitlines():
        if not line.strip():
            continue
        head, payload = line.split("||", 1)
        head = json.loads(head)
        kind = head["type"]
        content = payload.removesuffix("|")
        value = json.loads(content) if content else None
        if kind == "DOCHEAD":
            doc = (value["docType"], value["uuid"])
            expect(doc not in docs, "ambiguous document identity")
            docs.add(doc)
            continue
        expect(doc is not None and type(head["ticket"]) is int, "invalid record or missing document")
        key = (*doc, kind, head["id"])
        if key in latest and head["ticket"] == latest[key][0]:
            expect(latest[key][1] == value, "conflicting records with the same ticket")
        if key not in latest or head["ticket"] > latest[key][0]:
            latest[key] = (head["ticket"], value)
    return docs, {k: v for k, (_, v) in latest.items() if v is not None}


def layout_digest(board, uid, docs, live):
    """Ignore only the fill (checked separately) and known editor display records."""
    design = []
    for key, value in sorted(live.items()):
        kind = key[2]
        if kind in ("POURED", "ACTIVE_LAYER"):
            continue
        if kind == "PRIMITIVE" and set(value) in ({"color"}, {"color", "display"}):
            continue
        if kind == "LAYER":
            # Viewing L2 alone to inspect the copper does not change the stack.
            value = {k: v for k, v in value.items() if k != "show"}
        design.append((key, value))
    return digest([board, uid, sorted(docs), design])


def fingerprint(index, pcb):
    """Keep the board identity, original design state and actual fill separate."""
    project = json.loads(index)
    profile = project["profile"]
    boards, pcbs = profile["boards"], profile["pcbs"]
    expect(project["name"] == NAME and project["format"] == "folder"
           and len(boards) == len(pcbs) == 1, "unexpected B01 project identity")
    board, = boards
    uid, = pcbs
    docs, live = records(pcb)
    expect(boards[board]["uuid"] == board and pcbs[uid]["uuid"] == uid
           and pcbs[uid]["board"] == board and pcbs[uid]["title"] == NAME
           and ("PCB", uid) in docs, "project / PCB identity mismatch")
    fills = [key for key in live if key[2] == "POURED"]
    expect(len(fills) == 1 and fills[0][:2] == ("PCB", uid), "need a saved B01 POURED record")
    key, = fills
    cache = live[key]
    expect(set(cache) == {"pourFill"}, "unexpected POURED fields")
    paths = []
    for item in cache["pourFill"]:
        expect(re.fullmatch(r"[0-9a-f]{16}", item["id"]), "invalid saved fill ID")
        paths.append({k: v for k, v in item.items() if k != "id"})
    return {
        "layout_sha256": layout_digest(board, uid, docs, live),
        "fill_sha256": digest([key, paths]),
        "index_sha256": sha256(index).hexdigest(),
        "pcb_sha256": sha256(pcb).hexdigest(),
    }


def compare(saved, reference):
    expect(saved["pcb_sha256"] != reference["pcb_sha256"],
           "unchanged published PCB; no independent rebuild evidence")
    expect(saved["layout_sha256"] == reference["layout_sha256"], "B01 layout or project identity changed")
    expect(saved["fill_sha256"] == reference["fill_sha256"], "rebuilt fill paths or stroke widths differ")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", action="store_true", help="check the unopened, cache-free project only")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    source = (root / "reference.json").read_bytes()
    reference = json.loads(source)
    index, pcb = project_files(root / NAME)
    if args.before:
        expect([sha256(data).hexdigest() for data in (index, pcb)] == reference["initial_sha256"],
               "initial project changed; extract the kit in a fresh directory")
        print("B01 initial no-cache project matches the kit.")
        return
    saved = fingerprint(index, pcb)
    compare(saved, reference["published"])
    result = {"status": "CONTENT_MATCH_ONLY", "reference_sha256": sha256(source).hexdigest(), **saved}
    with (root / "rebuild-result.json").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(result, indent=2) + "\n")
    print("B01 content matches; not independent verification or manual measurement. See rebuild-result.json.")


if __name__ == "__main__":
    try:
        main()
    except FileExistsError:
        raise SystemExit("B01 result already exists; use a fresh extraction for another run.") from None
    except (OSError, TypeError, KeyError, ValueError, AttributeError, IndexError) as exc:
        detail = str(exc) if type(exc) is ValueError else "missing or unreadable B01 project data"
        raise SystemExit(f"B01 check stopped: {detail}") from None
