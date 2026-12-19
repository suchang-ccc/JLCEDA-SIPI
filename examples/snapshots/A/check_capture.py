"""Replay the published A capture as a negative D04 control. No editor or network."""

import argparse
from hashlib import sha256
from pathlib import Path
import subprocess

from jlceda_sipi.contracts import Diagnostics, RawBoard, dumps, loads
from jlceda_sipi.geometry import normalize
from jlceda_sipi.geometry.pairing import pair_routes


D02 = "9b98fb286e0747e64995231304d5a0004575fb29"
SHA256 = "b27aba4d79a3ee83056a1f2cf493f435e27368b7bfa8eaf8b5ee1bc317178aba"
HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, help="exact D02 raw.json from a separate public checkout")
    args = parser.parse_args()
    if args.raw is not None:
        data = args.raw.read_bytes()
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
    print("A: D03 candidate s1; D04 UNKNOWN_PLANE at /pours/0/fill_status. No Snapshot or G01 sign-off.")


if __name__ == "__main__":
    main()
