"""Offline integration probe for the pinned A witness, with D01+K02 installed."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from jlceda_sipi.adapters.jlceda import verify_copper_source
from jlceda_sipi.contracts import RawBoard, copper, loads


HERE = Path(__file__).resolve().parent
D02 = "8193831bde793c80b5f176837707344fd2bbd63a:examples/captures/A"


def blob(ref):
    return subprocess.check_output(["git", "--no-lazy-fetch", "show", ref], cwd=HERE)


def main():
    archive = json.loads(blob(f"{D02}/capture.json"))
    raw_bytes = blob(f"{D02}/raw.json")
    if sha256(raw_bytes).hexdigest() != archive["raw_file_sha256"]:
        raise SystemExit("Invalid archived raw.json")
    pcb_path = archive["relative_pcb"]
    pcb_bytes = blob(f'{archive["fixture_commit"]}:examples/boards/A/SIPI_A_Uniform/{pcb_path}')
    raw = loads(RawBoard, raw_bytes)
    witness = verify_copper_source(
        pcb_bytes, raw, pcb_uuid=archive["pcb_uuid"], pcb_sha256=archive["source_sha256"]["stable"][pcb_path],
        raw_sha256=copper.raw_sha256(raw),
    )
    encoded = copper.dumps(witness)

    with TemporaryDirectory() as directory:
        raw_path, sidecar_path = (Path(directory) / name for name in ("raw.json", "witness.json"))
        raw_path.write_bytes(raw_bytes)
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(HERE / "check_capture.py")]

        def run(label, marker, *, args=(), stdin=b"", status=0):
            result = subprocess.run(cmd + list(args), input=stdin, capture_output=True, timeout=30)
            output = (result.stdout + result.stderr).decode("utf-8")
            if result.returncode != status or marker not in output or (status != 0 and result.stdout):
                raise SystemExit(f"{label}: expected exit {status} and {marker!r}; got {result.returncode}\n{output}")
            if status != 0 and ("Traceback" in output or directory in output):
                raise SystemExit(f"{label}: error exposed a path or traceback")
            print(f"{label}: exit {status}, {marker}")

        legacy_marker = "A: D03 candidate s1; D04 UNKNOWN_PLANE at /pours/0/fill_status. No Snapshot or G01 sign-off."
        witness_marker = "coverage UNKNOWN; two frozen D04 blockers unchanged."
        args = ("--raw", str(raw_path), "--source-pcb-stdin")
        attached = (*args, "--witness", str(sidecar_path))

        run("legacy", legacy_marker)
        run("derived", witness_marker, args=args, stdin=pcb_bytes)
        sidecar_path.write_bytes(encoded.encode("utf-8"))
        run("attached", witness_marker, args=attached, stdin=pcb_bytes)
        run("missing --raw", "requires --raw", args=("--source-pcb-stdin",), status=2)
        run("witness without PCB", "requires --source-pcb-stdin", args=("--witness", str(sidecar_path)), status=2)
        missing = str(Path(directory) / "missing.json")
        run("unreadable raw", "Could not read the explicit D02 raw.json", args=("--raw", missing), status=1)
        run("unreadable witness", "Could not read", args=(*args, "--witness", missing), stdin=pcb_bytes, status=1)
        run("wrong PCB bytes", "PCB_BINDING_MISMATCH", args=attached, stdin=pcb_bytes + b"\n", status=1)
        raw_path.write_bytes(raw_bytes + b"\n")
        run("wrong raw bytes", "Not the pinned D02 public capture", args=attached, stdin=pcb_bytes, status=1)
        raw_path.write_bytes(raw_bytes)

        changed = json.loads(encoded)
        changed["pcb_uuid"] = "not-the-pinned-pcb"
        sidecar_path.write_bytes(json.dumps(changed).encode("utf-8"))
        run("wrong witness binding", "COPPER_WITNESS_MISMATCH", args=attached, stdin=pcb_bytes, status=1)
        changed = json.loads(encoded)
        tokens = next(path for row in changed["pours"][0]["regions"] for path in row["path"] if "ARC" in path)
        tokens[tokens.index("ARC") + 1] = 91.0
        sidecar_path.write_bytes(json.dumps(changed).encode("utf-8"))
        run("changed ARC angle", "COPPER_WITNESS_MISMATCH", args=attached, stdin=pcb_bytes, status=1)
        sidecar_path.write_bytes(blob(f"{D02}/poured-source.json"))
        run("D02-only witness is not migrated", "Copper witness rejected:", args=attached, stdin=pcb_bytes, status=1)
        sidecar_path.write_bytes(encoded.encode("utf-8") + b" " * (64 * 1024))
        run("oversize witness", "exceeds the 64 KiB limit", args=attached, stdin=pcb_bytes, status=1)


if __name__ == "__main__":
    main()
