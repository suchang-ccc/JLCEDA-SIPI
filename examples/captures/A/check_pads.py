"""Compare the fixed A saved-placement centers with the unchanged API projection."""

from decimal import Context, Decimal, localcontext
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import sys


# Resolve only the shipped sibling, including under python -I -S.
HERE = Path(__file__).resolve().parent
_spec = spec_from_file_location("d02_a_saved_pcb", HERE / "check_poured.py")
_poured = module_from_spec(_spec)
_spec.loader.exec_module(_poured)
require = _poured.require

DOCUMENTS = {"PCB", "DEVICE", "FOOTPRINT"}
ATTRIBUTES = {"Device", "Footprint", "Designator"}
COMPONENT_FIELDS = {"groupId", "layerId", "locked", "zIndex", "x", "y", "angle", "attrs", "footprintPrimitives"}
TOP = ("LAYER", '["LAYER",1]')


def decode(text):
    def object_pairs(pairs):
        obj = {}
        for key, value in pairs:
            require(key not in obj, "Duplicate JSON member")
            obj[key] = value
        return obj

    def reject_constant(_):
        raise ValueError("Non-finite JSON number")

    return json.loads(text, parse_float=Decimal, parse_constant=reject_constant, object_pairs_hook=object_pairs)


def parse_documents(content):
    """Read the supported record layout only after the complete public blob is pinned."""
    docs, uuids, records = {}, set(), None
    for line in content.decode("utf-8").splitlines():
        header, sep, data = line.partition("||")
        require(sep and data.endswith("|"), "Malformed saved record")
        header, row = decode(header), decode(data[:-1])
        require(isinstance(header, dict) and isinstance(row, dict), "Malformed saved record")
        kind = header["type"]
        if kind == "DOCHEAD":
            scope, uuid = row["docType"], row["uuid"]
            require(scope in DOCUMENTS and scope not in docs and row["version"] == "1"
                    and isinstance(uuid, str) and uuid and uuid not in uuids, "Unsupported saved document identity")
            records = {}
            docs[scope] = uuid, records
            uuids.add(uuid)
        else:
            atom = (kind, header["id"])
            require(records is not None and all(isinstance(v, str) and v for v in atom)
                    and atom not in records, "Unscoped, malformed or duplicate saved record")
            records[atom] = row
    require(set(docs) == DOCUMENTS, "Missing saved PCB, device or footprint document")
    return docs


def number(value):
    require(type(value) in (int, Decimal) and Decimal(value).is_finite(), "Not a finite coordinate or angle")
    return Decimal(value)


def records_of(records, kind):
    return {identity: row for (type_, identity), row in records.items() if type_ == kind}


def footprint_pads(footprint):
    pads = {}
    for identity, row in records_of(footprint, "PAD").items():
        pin = row["num"]
        require(isinstance(pin, str) and pin and pin not in pads, "Missing or ambiguous footprint pin number")
        require(type(row["layerId"]) is int and row["layerId"] == 1
                and row["defaultPad"]["padType"] == "RECT" and row["hole"] is None
                and row["plated"] is False and row["specialPad"] == []
                and all(number(row[key]) == 0 for key in ("padAngle", "relativeAngle", "padOffsetX", "padOffsetY")),
                "Unsupported saved footprint pad geometry")
        pads[pin] = identity, (number(row["centerX"]), number(row["centerY"]))
    require(len(pads) == 2, "Expected two saved footprint pads")
    return pads


def placements(pcb, device_id, footprint_id):
    components = records_of(pcb, "COMPONENT")
    attrs = {identity: {} for identity in components}
    for row in records_of(pcb, "ATTR").values():
        key, parent = row["key"], row["parentId"]
        if key in ATTRIBUTES:
            require(parent in attrs and key not in attrs[parent], "Orphaned or duplicate placement attribute")
            attrs[parent][key] = row["value"]
    placed = {}
    for identity, row in components.items():
        # Exact supported field set has no explicit component mirror or offset.
        # The position and angle/reverse/mirror of ATTR text are not placement inputs.
        require(set(row) == COMPONENT_FIELDS and type(row["layerId"]) is int and row["layerId"] == 1
                and row["footprintPrimitives"] is True and number(row["angle"]) == 0,
                "Unsupported saved component placement (layer, angle or fields)")
        links = attrs[identity]
        device = decode(row["attrs"]["DeviceName"])
        require(set(links) == ATTRIBUTES and links["Device"] == device["uuid"] == device_id
                and links["Footprint"] == footprint_id, "Unbound component device or footprint")
        designator = links["Designator"]
        require(isinstance(designator, str) and designator and designator not in placed,
                "Missing or ambiguous placement designator")
        placed[designator] = identity, (number(row["x"]), number(row["y"]))
    require(len(placed) == 2, "Expected two saved placements")
    return placed


def pad_nets(pcb, component_ids, pads):
    nets = {}
    for identity, row in records_of(pcb, "PAD_NET").items():
        key = decode(identity)
        require(isinstance(key, list) and len(key) == 4 and key[0] == "PAD_NET"
                and all(isinstance(value, str) for value in key), "Malformed saved PAD_NET identity")
        _, component, number_, local_id = key
        binding = component, number_
        net = row["padNet"]
        require(component in component_ids and number_ in pads and local_id == pads[number_][0]
                and binding not in nets and isinstance(net, str) and net, "Wrong or duplicate saved PAD_NET binding")
        nets[binding] = net
    require(len(nets) == 4, "Missing saved PAD_NET binding")
    return nets


def compare_saved_pads(docs, raw, source):
    """Match by identity; the saved candidate does not use lines or API centers."""
    pcb_id, pcb = docs["PCB"]
    device_id, device = docs["DEVICE"]
    footprint_id, footprint = docs["FOOTPRINT"]
    require((pcb_id, pcb["META", "META"]["board"]) == (source["pcb_uuid"], source["board_uuid"]),
            "Wrong saved PCB or board UUID")
    require(device["META", "META"]["attributes"]["Footprint"] == footprint_id, "Wrong device footprint link")
    for records in (pcb, footprint):
        layer = records[TOP]
        require(type(layer["layerId"]) is int and (layer["layerId"], layer["layerType"], layer["layerName"])
                == (1, "TOP", "L1"), "Unsupported saved top copper layer")
    require((raw["coordinates_unit"], raw["x_positive"], raw["y_positive"]) == ("mil", "right", "up"),
            "Unsupported API coordinate convention")

    local = footprint_pads(footprint)
    placed = placements(pcb, device_id, footprint_id)
    nets = pad_nets(pcb, {identity for identity, _ in placed.values()}, local)
    observed = {row["endpoint"]: row for row in raw["pads"]}
    pair = raw["selection"]["pair"]
    endpoints = [pair[leg][end] for leg in ("p", "n") for end in ("from_pad", "to_pad")]
    require(len(raw["pads"]) == len(observed) == len(set(endpoints)) == len({r["id"] for r in observed.values()}) == 4
            and set(endpoints) == set(observed),
            "Missing or ambiguous API endpoint")
    require(pair["p"]["net"] != pair["n"]["net"], "P/N networks are not distinct")

    result, centers = [], []
    with localcontext(Context(prec=40)):
        for i, endpoint in enumerate(endpoints):
            leg, port = ("P", "N")[i // 2], ("TX", "RX")[i % 2]
            designator, sep, pin = endpoint.rpartition(".")
            require(sep and designator in placed and pin in local, "API endpoint is not a saved placement pin")
            component, origin = placed[designator]
            pad, point = local[pin]
            api = observed[endpoint]
            net = nets[component, pin]
            require((api["id"], api["net"], api["layers"]) == (component + pad, net, ["1"])
                    and net == pair[leg.lower()]["net"], "API endpoint instance, net or layer does not match saved binding")
            # Fixed top-side, zero-angle case: no rotation, mirror or pad offset
            # is applied. This is not a transform for other files or revisions.
            saved = [a + b for a, b in zip(origin, point, strict=True)]
            api_center = [number(value) for value in api["center"]]
            delta = [(a - b) * Decimal("25.4") for a, b in zip(saved, api_center, strict=True)]
            centers.append(saved)
            result.append({
                "leg": leg, "port": port, "endpoint": endpoint, "net": net, "layer": "1",
                "component_id": component, "footprint_pad_id": pad, "api_pad_id": api["id"],
                "saved_component_xy_mil": list(map(str, origin)), "saved_local_pad_xy_mil": list(map(str, point)),
                "saved_center_mil": list(map(str, saved)), "api_center_mil": list(map(str, api_center)),
                "saved_minus_api_um": list(map(str, delta)),
            })
    p_tx, p_rx, n_tx, n_rx = centers
    require(p_tx[0] < p_rx[0] and n_tx[0] < n_rx[0] and p_tx[1] > n_tx[1] and p_rx[1] > n_rx[1]
            and all(result[i]["component_id"] == result[i + 2]["component_id"] for i in (0, 1)),
            "Saved endpoints do not retain A's directed P/N placement")
    return {"footprint_uuid": footprint_id, "device_uuid": device_id, "pads": result}


def verify(directory, pcb_bytes):
    """The only entry for verifying saved A centers; do not select source by PCB revision alone."""
    require(pcb_bytes is not None, "Supply the pinned public B01 PCB bytes with --source-pcb-stdin")
    witness = _poured.verify(directory, pcb_bytes)
    # The existing verifier checks the full byte digest, selected PCB revision
    # and frozen projection binding. Read the same pinned projection as decimal
    # tokens to preserve the API values for the signed difference.
    raw_bytes = (directory / "raw.json").read_bytes()
    require(sha256(raw_bytes).hexdigest() == _poured.FROZEN["raw.json"], "Frozen raw.json bytes differ")
    values = compare_saved_pads(parse_documents(pcb_bytes), decode(raw_bytes.decode("utf-8")), witness["source"])
    return {
        "status": "SAVED_PAD_EVIDENCE_MATCH", "source_pcb_bytes_verified": True,
        "source": witness["source"], "editor_version": witness["editor_version"],
        "d01_input_sha256": witness["d01_input_sha256"],
        "placement_case": "TOP_ZERO_ANGLE_ZERO_PAD_OFFSET", "explicit_component_mirror_field": "ABSENT",
        "plane_coverage": witness["plane_coverage"], **values,
    }


def main(argv):
    usage = "Usage: python -I -S -B check_pads.py --source-pcb-stdin"
    if argv in (["-h"], ["--help"]):
        print(usage)
        return
    if argv != ["--source-pcb-stdin"]:
        raise SystemExit(usage)
    try:
        print(json.dumps(verify(HERE, sys.stdin.buffer.read(_poured.PCB_BYTES + 1)), indent=2))
    except (OSError, TypeError, KeyError, IndexError, ArithmeticError, RecursionError):
        raise SystemExit("D02 saved pad evidence rejected: unreadable or malformed data") from None
    except ValueError as error:
        raise SystemExit(f"D02 saved pad evidence rejected: {error}") from None


if __name__ == "__main__":
    main(sys.argv[1:])
