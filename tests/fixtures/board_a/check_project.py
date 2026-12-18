"""Verify the native B01 fixture or prepare its reviewed public copy from an editor save."""

import argparse
import copy
from hashlib import sha256
import json
from math import hypot, isfinite, radians, sin
from pathlib import Path
import re

from generate_project import (
    BOTTOM, NAME, PCB, encode, generate, load_spec, native_records, original_id, project_index,
)


POUR_ID = original_id("ground.pour")
POURED_KEY = encode(["POURED", POUR_ID])
FILL_MM_PER_UNIT = 0.254  # Saved POURED paths on 4.1.128, unlike LINE/PAD/POUR (mil).


def expect(condition, message):
    if not condition:
        raise ValueError(message)


def number(value):
    expect(type(value) in (int, float) and isfinite(value), "expected finite path number")
    return float(value)


def outline_rect(path):
    expect(len(path) == 11 and path[2] == "L", "expected one four-edge exterior rectangle")
    xy = path[:2] + path[3:]
    points = [(round(number(x), 9), round(number(y), 9)) for x, y in zip(xy[::2], xy[1::2], strict=True)]
    expect(points[0] == points[-1] and len(set(points[:-1])) == 4
           and all((x0 == x1) != (y0 == y1) for (x0, y0), (x1, y1) in zip(points, points[1:])),
           "exterior does not form a closed rectangle")
    xs, ys = zip(*points, strict=True)
    return tuple(v * FILL_MM_PER_UNIT for v in (min(xs), min(ys), max(xs), max(ys)))


def path_bounds(path, *, closed=False):
    x, y = map(number, path[:2])
    first = (x, y)
    low_x = high_x = x
    low_y = high_y = y
    i = 2
    while i < len(path):
        command = path[i]
        i += 1
        if command == "L":
            expect(i + 1 < len(path), "truncated line")
            while i < len(path) and not isinstance(path[i], str):
                x, y = map(number, path[i:i + 2])
                low_x, low_y = min(low_x, x), min(low_y, y)
                high_x, high_y = max(high_x, x), max(high_y, y)
                i += 2
        elif command == "ARC":
            angle, end_x, end_y = map(number, path[i:i + 3])
            expect(0 < abs(angle) < 360, "invalid thermal arc")
            radius = hypot(end_x - x, end_y - y) / (2 * sin(radians(abs(angle)) / 2))
            # The entire supporting circle lies within two radii of the start.
            # A conservative bound is sufficient to prove a void cannot reach the band.
            extent = 2 * radius
            expect(isfinite(extent) and extent > 0, "invalid thermal arc extent")
            low_x, low_y = min(low_x, x - extent), min(low_y, y - extent)
            high_x, high_y = max(high_x, x + extent), max(high_y, y + extent)
            x, y = end_x, end_y
            i += 3
        else:
            raise ValueError(f"unsupported B01 fill command {command!r}")
    if closed:
        expect(hypot(x - first[0], y - first[1]) < 1e-7, "unclosed fill contour")
    return tuple(v * FILL_MM_PER_UNIT for v in (low_x, low_y, high_x, high_y))


def check_fill(cache, spec):
    fills = cache["pourFill"]
    solid = [item for item in fills if item["fill"] is True]
    expect(len(solid) == 1 and solid[0]["strokeWidth"] == 0, "need solid copper, not just strokes")
    for item in fills:
        expect(set(item) == {"id", "strokeWidth", "fill", "path"}
               and re.fullmatch(r"[0-9a-f]{16}", item["id"]) is not None
               and type(item["fill"]) is bool and number(item["strokeWidth"]) >= 0,
               "unexpected pour cache fields")
        for path in item["path"]:
            path_bounds(path, closed=item["fill"])
    exterior, *holes = solid[0]["path"]
    copper = outline_rect(exterior)
    left, bottom, right, top = (float(spec[key]) for key in
                                ("CHECK_X_MIN", "CHECK_Y_MIN", "CHECK_X_MAX", "CHECK_Y_MAX"))
    expect(copper[0] < left < right < copper[2] and copper[1] < bottom < top < copper[3],
           "solid exterior does not cover the declared check band")
    for hole in holes:
        x0, y0, x1, y1 = path_bounds(hole, closed=True)
        expect(x1 < left or x0 > right or y1 < bottom or y0 > top,
               "a thermal void may intersect the check band")
    return copper, len(holes), len(fills) - len(solid)


def read_cache(pcb_path):
    document = None
    data = {}
    for line in pcb_path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        head, payload = line.split("||", 1)
        head = json.loads(head)
        value = payload.removesuffix("|")
        if head["type"] == "DOCHEAD":
            document = json.loads(value)
        elif (head["type"] in ("POUR", "POURED") and document
              and (document["docType"], document["uuid"]) == ("PCB", PCB)):
            key = (head["type"], head["id"])
            if key not in data or data[key][0] <= head["ticket"]:
                data[key] = (head["ticket"], json.loads(value) if value else None)
    _, parent = data.get(("POUR", POUR_ID), (None, None))
    expect(parent and (parent["layerId"], parent["netName"], parent["name"]) == (BOTTOM, "GND", "A_L2_GND"),
           "no verified B01 L2 GND parent")
    _, cache = data.get(("POURED", POURED_KEY), (None, None))
    expect(cache and set(cache) == {"pourFill"}, "no editor-computed POURED record for B01")
    return cache


def pcb_file(root):
    return root / "pcb" / f"{NAME}.epcb2"


def export_public_copy(saved, dest):
    expect(saved.name == NAME, f"expected the dedicated {NAME} editor save")
    cache = read_cache(pcb_file(saved))
    check_fill(cache, load_spec())
    # Rebuild only from original inputs and the allowlisted compiled copper atom;
    # never copy a user's project, app session settings, or raw editor save.
    generate(dest)
    pcb_path = pcb_file(dest)
    seed = pcb_path.read_text(encoding="utf-8")
    ticket = len(seed.splitlines()) + 1
    entry = encode({"type": "POURED", "id": POURED_KEY, "ticket": ticket}) + "||" + encode(cache) + "|"
    pcb_path.write_text(seed + entry + "\n", encoding="utf-8", newline="\n")
    index_path = dest / f"{NAME}.eprj3"
    index_path.write_text(json.dumps(project_index(ticket), indent=2) + "\n", encoding="utf-8", newline="\n")


def verify_public_copy(root):
    expected_files = {f"{NAME}.eprj3", f"pcb/{NAME}.epcb2"}
    actual_paths = tuple(root.rglob("*"))
    expect(not any(path.is_symlink() for path in actual_paths)
           and {path.relative_to(root).as_posix() for path in actual_paths if path.is_file()} == expected_files,
           "unexpected project files or links")
    index_path = root / f"{NAME}.eprj3"
    index = json.loads(index_path.read_bytes())
    pcb_path = pcb_file(root)
    lines = pcb_path.read_text(encoding="utf-8").splitlines()
    expect(index == project_index(len(lines)), "index is not the sanitized project")
    spec = load_spec()
    original = native_records(spec)
    expect(lines[:-1] == original and len(lines) == index["ticket"] == index["g_ticket"],
           "public copy is not the original source with only an editor-computed fill")
    cache = read_cache(pcb_path)
    copper, holes, strokes = check_fill(cache, spec)

    # Proof the fixture check does not accept strokes, a misplaced exterior, or a void in the band.
    bad_strokes = {"pourFill": [item for item in cache["pourFill"] if not item["fill"]]}
    bad_exterior = copy.deepcopy(cache)
    item = next(item for item in bad_exterior["pourFill"] if item["fill"])
    item["path"][0] = [0, 0, "L", 6, 0, 6, 4, 0, 4, 0, 0]
    bad_void = copy.deepcopy(cache)
    item = next(item for item in bad_void["pourFill"] if item["fill"])
    item["path"].append([20, 19, "L", 22, 19, 22, 21, 20, 21, 20, 19])
    for reject, reason in ((bad_strokes, "need solid copper"),
                           (bad_exterior, "solid exterior does not cover"),
                           (bad_void, "thermal void may intersect")):
        try:
            check_fill(reject, spec)
        except ValueError as exc:
            expect(reason in str(exc), f"wrong diagnostic for negative fixture: {exc}")
        else:
            raise ValueError("invalid copper data unexpectedly passed")

    print(f"PASS: B01 solid bounds mm [{', '.join(f'{v:.6f}' for v in copper)}]; "
          f"{holes} void(s) outside band; {strokes} stroke(s) excluded from proof; 3 negative checks")
    for path in (index_path, pcb_path):
        print(f"SHA-256 {path.relative_to(root).as_posix()} {sha256(path.read_bytes()).hexdigest()}")


def compare_rebuilt(public, rebuilt):
    spec = load_spec()
    before, after = (read_cache(pcb_file(root)) for root in (public, rebuilt))
    expect(check_fill(before, spec) == check_fill(after, spec), "rebuilt coverage changed")

    def geometry(cache):
        return [{k: v for k, v in fill.items() if k != "id"} for fill in cache["pourFill"]]

    expect(geometry(before) == geometry(after), "rebuilt shape or stroke widths differ")
    print("PASS: Saved rebuild reproduces published fill paths and stroke widths, ignoring cache IDs.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="the sanitized B01 project directory")
    parser.add_argument("--from-editor", type=Path, help="freshly saved B01 project directory to export")
    parser.add_argument("--rebuilt", type=Path, help="compare a separately rebuilt and saved copy")
    args = parser.parse_args()
    if args.from_editor:
        export_public_copy(args.from_editor.resolve(), args.project.resolve())
    verify_public_copy(args.project.resolve())
    if args.rebuilt:
        compare_rebuilt(args.project.resolve(), args.rebuilt.resolve())


if __name__ == "__main__":
    main()
