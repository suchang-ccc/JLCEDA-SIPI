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
        raw_sha256=copper.raw_sha256(raw), require_exact_numbers=True,
    )
    encoded = copper.dumps(witness)

    with TemporaryDirectory() as directory:
        raw_path, sidecar_path = (Path(directory) / name for name in ("raw.json", "witness.json"))
        raw_path.write_bytes(raw_bytes)
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(HERE / "check_capture.py")]

        def run(label, marker, *, args=(), stdin=b"", status=0, verifier=None):
            command = cmd
            if verifier is not None:
                # Inject a named test double in a separate interpreter.
                bootstrap = (
                    "import runpy, sys\n"
                    "from jlceda_sipi.adapters import jlceda\n"
                    "strict = jlceda.verify_copper_source\n"
                    f"{verifier}\n"
                    "jlceda.verify_copper_source = substitute\n"
                    "sys.argv = sys.argv[1:]\n"
                    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
                )
                command = [*cmd[:-1], "-c", bootstrap, cmd[-1]]
            result = subprocess.run(command + list(args), input=stdin, capture_output=True, timeout=30)
            output = (result.stdout + result.stderr).decode("utf-8")
            if any(hidden in output for hidden in ("Traceback", directory, "D04-private-probe-marker")):
                raise SystemExit(f"{label}: error exposed a path, input or traceback")
            if result.returncode != status or marker not in output or (status != 0 and result.stdout):
                raise SystemExit(f"{label}: expected exit {status} and {marker!r}; got {result.returncode}\n{output}")
            print(f"{label}: exit {status}, {marker}")

        def replace_token(original, replacement):
            if original not in encoded:
                raise SystemExit("Published A fixture no longer has the targeted witness token.")
            sidecar_path.write_bytes(encoded.replace(original, replacement, 1).encode("utf-8"))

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

        precision_marker = "COPPER_WITNESS_PRECISION_LOSS"
        replace_token("273.37204724", "273.372047240000000001")
        run("lossy coordinate", precision_marker, args=attached, stdin=pcb_bytes, status=1)
        replace_token("89.99999999999994", "89.999999999999940000001")
        run("lossy ARC angle", precision_marker, args=attached, stdin=pcb_bytes, status=1)
        replace_token("273.37204724", "2733720472400e-10")
        run("coordinate with equivalent exponent", witness_marker, args=attached, stdin=pcb_bytes)
        replace_token("89.99999999999994", "89.999999999999940000")
        run("ARC angle with equivalent trailing zeros", witness_marker, args=attached, stdin=pcb_bytes)
        replace_token('"strokeWidth": 0', '"strokeWidth": -0.0')
        run("integer replaced with signed float zero", "COPPER_WITNESS_MISMATCH", args=attached, stdin=pcb_bytes, status=1)
        replace_token("273.37204724", "NaN")
        run("nonfinite coordinate", "NON_FINITE", args=attached, stdin=pcb_bytes, status=1)
        replace_token('"format":', '"format": "D04-private-probe-marker", "format":')
        run("duplicate JSON key", "DUPLICATE_KEY", args=attached, stdin=pcb_bytes, status=1)
        sidecar_path.write_bytes(b"\xff" + encoded.encode("utf-8"))
        run("malformed UTF-8", "INVALID_JSON", args=attached, stdin=pcb_bytes, status=1)

        strict_verifier = """
def substitute(*args, require_exact_numbers, **kwargs):
    if require_exact_numbers is not True:
        raise AssertionError("strict source verification was not requested")
    return strict(*args, require_exact_numbers=require_exact_numbers, **kwargs)
"""
        old_verifier = """
def substitute(pcb_bytes, raw, *, pcb_uuid, pcb_sha256, raw_sha256, expected=None):
    raise AssertionError("old verifier must not be called")
"""
        kwargs_verifier = """
from functools import wraps
@wraps(strict)
def substitute(*args, **require_exact_numbers):
    raise AssertionError("a wrapper with only **kwargs must not be called")
"""
        incomplete_verifier = """
def substitute(pcb_bytes, raw, *, pcb_uuid, pcb_sha256, expected=None, require_exact_numbers=False):
    raise AssertionError("a verifier missing raw_sha256 must not be called")
"""
        positional_verifier = """
def substitute(pcb_bytes, raw, require_exact_numbers=False, *, pcb_uuid, pcb_sha256, raw_sha256, expected=None):
    raise AssertionError("a verifier with a positional precision option must not be called")
"""
        sidecar_path.write_bytes(encoded.encode("utf-8"))
        run("strict D01 source derivation", witness_marker, args=args, stdin=pcb_bytes, verifier=strict_verifier)
        run("strict D01 source and attachment", witness_marker, args=attached, stdin=pcb_bytes, verifier=strict_verifier)
        capability_marker = "requires explicit D01 require_exact_numbers support"
        run("legacy does not need strict D01", legacy_marker, verifier=old_verifier)
        run("old D01 verifier", capability_marker, args=args, stdin=pcb_bytes, status=1, verifier=old_verifier)
        run("kwargs-only D01 verifier", capability_marker, args=attached, stdin=pcb_bytes, status=1,
            verifier=kwargs_verifier)
        run("incomplete D01 binding", capability_marker, args=attached, stdin=pcb_bytes, status=1,
            verifier=incomplete_verifier)
        run("positional D01 precision option", capability_marker, args=attached, stdin=pcb_bytes, status=1,
            verifier=positional_verifier)


if __name__ == "__main__":
    main()
