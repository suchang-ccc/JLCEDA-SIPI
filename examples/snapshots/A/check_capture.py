"""Replay the published A capture as a negative D04 control. No editor or network."""

import argparse
from decimal import Decimal
from hashlib import sha256
from inspect import Parameter, signature
import json
from pathlib import Path
import subprocess
import sys

from jlceda_sipi.contracts import Diagnostics, RawBoard, dumps, loads
from jlceda_sipi.geometry import normalize
from jlceda_sipi.geometry.pairing import pair_routes


D02 = "9b98fb286e0747e64995231304d5a0004575fb29"
SHA256 = "b27aba4d79a3ee83056a1f2cf493f435e27368b7bfa8eaf8b5ee1bc317178aba"
# Independently pinned to D02 8193831:examples/captures/A/capture.json and
# its exact raw.json. The raw object digest is K02's v1 canonical digest,
# distinct from the file digest above and the D01 input_sha256.
PCB_UUID = "8549831a35e597f3"
PCB_SHA256 = "7050016bff60bb08b6f359a6f0662d7b4e560a39bc9e5191611bca82b74d7937"
PCB_SIZE = 12453
RAW_SHA256 = "00f9b93b717e3fa74cf5551f4afb5719d2e453a6dddca0eb731391584d5a0017"
MAX_WITNESS_BYTES = 64 * 1024
HERE = Path(__file__).resolve().parent


def check_witness_numbers(witness_bytes):
    """After K02 validation, reject attachment decimals that lose digits."""
    def roundtrip_float(token):
        value = float(token)
        if Decimal(str(value)) != Decimal(token):
            raise ValueError
        return value

    try:
        json.loads(witness_bytes, parse_float=roundtrip_float)
    except (ValueError, ArithmeticError, RecursionError):
        raise SystemExit("Copper witness rejected: COPPER_WITNESS_PRECISION_LOSS.") from None


def check_copper_witness(raw, witness_path):
    """Verify native cache provenance, without feeding it into normalization."""
    try:
        from jlceda_sipi.adapters.jlceda import verify_copper_source
        from jlceda_sipi.contracts import ContractError, copper
    except ImportError:
        raise SystemExit("Copper witness mode requires the D01 verifier and K02 copper-witness/1; no fallback.") from None

    source_kwargs = dict(pcb_uuid=PCB_UUID, pcb_sha256=PCB_SHA256, raw_sha256=RAW_SHA256,
                         expected=None, require_exact_numbers=True)
    try:
        verifier_signature = signature(verify_copper_source, follow_wrapped=False)
        exact_numbers = verifier_signature.parameters.get("require_exact_numbers")
        if exact_numbers is None or exact_numbers.kind is not Parameter.KEYWORD_ONLY:
            raise TypeError
        verifier_signature.bind(b"", raw, **source_kwargs)
    except (TypeError, ValueError):
        raise SystemExit("Copper witness mode requires explicit D01 require_exact_numbers support; no fallback.") from None

    try:
        # One extra byte ensures a longer input cannot pass by sharing a prefix.
        pcb_bytes = sys.stdin.buffer.read(PCB_SIZE + 1)
        if witness_path is not None:
            with witness_path.open("rb") as source:
                witness_bytes = source.read(MAX_WITNESS_BYTES + 1)
            if len(witness_bytes) > MAX_WITNESS_BYTES:
                raise SystemExit("Copper witness exceeds the 64 KiB limit for this A example.")
            source_kwargs["expected"] = copper.loads(witness_bytes)
            check_witness_numbers(witness_bytes)
        witness = verify_copper_source(pcb_bytes, raw, **source_kwargs)
        encoded = copper.dumps(witness, indent=None)
        decoded = copper.loads(encoded)
        if copper.dumps(decoded, indent=None) != encoded or decoded.coverage != "UNKNOWN":
            raise SystemExit("Expected unchanged native witness and coverage UNKNOWN; no promotion is allowed.")
    except OSError:
        raise SystemExit("Could not read the original PCB stdin bytes, witness file or installed schema.") from None
    except ContractError as exc:
        raise SystemExit(f"Copper witness rejected: {exc.diagnostics.items[0].code}.") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, help="exact D02 raw.json from a separate public checkout")
    parser.add_argument("--source-pcb-stdin", action="store_true",
                        help="verify the exact public B01 PCB blob from binary stdin (requires --raw)")
    parser.add_argument("--witness", type=Path,
                        help="verify an existing copper-witness/1 instead of deriving it (requires --source-pcb-stdin)")
    args = parser.parse_args()
    if args.source_pcb_stdin and args.raw is None:
        parser.error("--source-pcb-stdin requires --raw with the paired D02 A capture")
    if args.witness is not None and not args.source_pcb_stdin:
        parser.error("--witness requires --source-pcb-stdin with the original PCB bytes")
    if args.raw is not None:
        try:
            data = args.raw.read_bytes()
        except OSError:
            raise SystemExit("Could not read the explicit D02 raw.json.") from None
    else:
        try:
            result = subprocess.run(
                ["git", "--no-lazy-fetch", "show", f"{D02}:examples/captures/A/raw.json"],
                cwd=HERE, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            raise SystemExit("D02 Git object unavailable offline; pass --raw with the public A capture.") from None
        data = result.stdout
    if sha256(data).hexdigest() != SHA256:
        raise SystemExit("Not the pinned D02 public capture; do not mix revisions.")

    raw = loads(RawBoard, data)
    if args.source_pcb_stdin:
        check_copper_witness(raw, args.witness)

    pairing = pair_routes(raw)
    if not pairing.full_geometry_supported or len(pairing.runs[0]) != 1:
        raise SystemExit("Expected one D03 interval before checking copper; verify the geometry extra.")
    actual = normalize(raw, {"reference_net": "GND", "return_margin_m": 0,
                             "return_band_m": (0.004, 0.004, 0.066, 0.006)})
    if not isinstance(actual, Diagnostics) or not actual.blocking:
        raise SystemExit("Unverified A reference incorrectly produced a usable snapshot.")
    expected = (HERE / "diagnostics.json").read_bytes()
    if loads(Diagnostics, expected) != actual or (dumps(actual) + "\n").encode("utf-8") != expected:
        raise SystemExit("D04 diagnostics differ from the frozen negative control; review the difference.")
    if args.source_pcb_stdin:
        print("A: copper-witness/1 matches saved POURED; coverage UNKNOWN; two frozen D04 blockers unchanged.")
    print("A: D03 candidate s1; D04 UNKNOWN_PLANE at /pours/0/fill_status. No Snapshot or G01 sign-off.")


if __name__ == "__main__":
    main()
