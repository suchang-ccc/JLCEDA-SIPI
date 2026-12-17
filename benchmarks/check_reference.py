"""Local Cadence preflight for the development split only; never a product dependency."""
import argparse
import csv
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import tempfile


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def section(lib, row):
    def mil(name):
        return float(row[name + "_mm"]) / 0.0254

    params = dict(width_mil=mil("width"), gap_mil=mil("gap"), n=2,
                  er=float(row["er"]), t_cu_mil=mil("trace"), tand=0.0)
    if row["kind"] == "microstrip":
        return lib.microstrip(plane_mil=mil("lower"), coat_mil=mil("coat"),
                              sigma=3.43e7, **params)
    if row["kind"] == "stripline":
        return lib.stripline(below_mil=mil("lower"), above_mil=mil("upper"),
                             t_plane_mil=0.6, sigma=5.959e7, **params)
    raise ValueError(row["kind"])


def evaluate(raw):
    # Odd-mode projection only applies to matrices in the conductor basis.
    def odd(key):
        (a, b), (c, d) = raw[key]
        if not (math.isclose(a, d, rel_tol=1e-3) and math.isclose(b, c, rel_tol=1e-3)):
            raise ValueError(f"asymmetric {key}")
        return (a + d - b - c) / 2

    lo, co = odd("L"), odd("C")
    if min(lo, co) <= 0:
        raise ValueError("nonpositive odd-mode parameter")
    z = 2 * odd("Zc")
    z_lc = 2 * math.sqrt(lo / co)
    td = 1e9 * math.sqrt(lo * co)
    modes = [raw["Td"][i][i] * 1e9 for i in range(2)]
    if not math.isclose(z, z_lc, rel_tol=1e-3):
        raise ValueError("Zc and LC disagree")
    if not any(math.isclose(td, value, rel_tol=1e-3) for value in modes):
        raise ValueError("odd delay not found in Td")
    return dict(zdiff_ohm=z, zdiff_from_lc_ohm=z_lc, td_ps_mm=td, modes_ps_mm=modes)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--adapter", required=True, type=Path, help="local cadence-autosim bem2d_solve.py")
    ap.add_argument("--exe", required=True, type=Path, help="local licensed bem2d executable")
    args = ap.parse_args()
    spec = importlib.util.spec_from_file_location("local_bem2d", args.adapter)
    lib = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lib)
    bench = Path(__file__).with_name("sections-v1.csv")
    with bench.open(encoding="utf-8", newline="") as fd:
        rows = list(csv.DictReader(fd))
    dev = [r for r in rows if r["split"] == "dev"]
    if sorted(r["id"] for r in dev) != [f"{k}0{i}" for k in "MS" for i in range(1, 5)]:
        raise ValueError("unexpected development split")
    root = Path(tempfile.mkdtemp(prefix="jlcsipi_ref_"))
    print("Local evidence:", root)
    record = dict(matrix_sha256=digest(bench), adapter_sha256=digest(args.adapter),
                  executable_sha256=digest(args.exe), mesh=0.00127, results={})
    for row in dev:
        case = row["id"]
        raw = lib.solve(section(lib, row), mesh=record["mesh"], bem2d=args.exe.resolve(),
                        workdir=root / case, timeout=30)
        if "error" in raw:
            raise RuntimeError(f"{case}: {raw['error']}")
        values = evaluate(raw)
        if case.startswith("S") and not raw["kc_kl_consistent"]:
            raise ValueError(f"{case}: inconsistent homogeneous coupling")
        inp = Path(raw["input"])
        record["results"][case] = dict(**values, input_sha256=digest(inp),
                                       output_sha256=digest(inp.with_suffix(".OUT")))
        print(f"{case}  {values['zdiff_ohm']:.4f} ohm  {values['td_ps_mm']:.6f} ps/mm")
    with (root / "summary.json").open("x", encoding="utf-8") as fd:
        json.dump(record, fd, allow_nan=False, indent=2)


if __name__ == "__main__":
    main()
