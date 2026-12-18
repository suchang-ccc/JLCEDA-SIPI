// Fixed async body for lceda-pro invoke. Never evaluate a selection as JS.
const {uuid, pair} = __CLI__.args;
const nets = new Set([pair.p.net, pair.n.net]);
const endpoints = new Set([pair.p.from_pad, pair.p.to_pad, pair.n.from_pad, pair.n.to_pad]);
let version = "unknown";
let active;

function fail(code, method, id) {
    throw {code, method, id};
}

function read(object, method, ...args) {
    if (typeof object?.[method] !== "function") fail("MISSING_API", method);
    return object[method](...args);
}

async function identity() {
    const doc = await read(eda.dmt_SelectControl, "getCurrentDocumentInfo");
    if (doc?.documentType !== 3 || doc.uuid !== uuid || !doc.parentProjectUuid || !doc.tabId)
        fail("WRONG_BOARD");
    const key = [doc.parentProjectUuid, doc.uuid, doc.tabId];
    if (active && active.some((part, i) => part !== key[i])) fail("BOARD_CHANGED");
    return key;
}

async function query(api, method, ...args) {
    const object = eda[api];
    if (typeof object?.[method] !== "function") fail("MISSING_API", `${api}.${method}`);
    const result = await object[method](...args);
    await identity();
    if (result == null) fail("EMPTY_RESULT", `${api}.${method}`);
    return result;
}

const state = (item, name) => read(item, "getState_" + name);
const id = item => state(item, "PrimitiveId");
const net = item => state(item, "Net");
const layer = item => state(item, "Layer");
const point = (item, prefix = "") => [state(item, prefix + "X"), state(item, prefix + "Y")];
const trace = item => ({
    id: id(item), net: net(item), layer: layer(item),
    start: point(item, "Start"), end: point(item, "End"),
    width: state(item, "LineWidth"), locked: state(item, "PrimitiveLock"),
});

try {
    version = read(eda.sys_Environment, "getEditorCurrentVersion");
    active = await identity();
    const source = await query("sys_FileManager", "getDocumentSource");
    if (!source) fail("EMPTY_RESULT");
    const stack = await query("pcb_Layer", "getStackup");
    const all = api => query("pcb_Primitive" + api, "getAll");
    const selected = item => nets.has(net(item));
    const lines = (await all("Line")).filter(selected).map(trace);
    const arcs = (await all("Arc")).filter(selected).map(item => ({
        ...trace(item), angle: state(item, "ArcAngle"),
    }));
    const vias = (await all("Via")).filter(selected).map(item => ({
        id: id(item), net: net(item), center: point(item), type: state(item, "ViaType"),
        drill: state(item, "HoleDiameter"), diameter: state(item, "Diameter"),
        locked: state(item, "PrimitiveLock"),
    }));
    const pads = [];
    for (const component of await all("Component")) {
        const ref = state(component, "Designator");
        const pins = await query("pcb_PrimitiveComponent", "getAllPinsByPrimitiveId", id(component));
        for (const pin of pins) {
            const number = state(pin, "PadNumber");
            const endpoint = `${ref}.${number}`;
            if (!selected(pin) && !endpoints.has(endpoint)) continue;
            if (!ref || !number || state(pin, "ParentComponentPrimitiveId") !== id(component))
                fail("AMBIGUOUS_PAD", undefined, id(pin));
            pads.push({
                id: id(pin), endpoint, net: net(pin), center: point(pin), layer: layer(pin),
                shape: state(pin, "Pad"), rotation: state(pin, "Rotation"),
                hole: state(pin, "Hole"), special: state(pin, "SpecialPad"),
            });
        }
    }
    // A free pad has no stable designator.pin. Never silently drop an extra branch.
    for (const pad of await all("Pad")) {
        if (selected(pad) && !pads.some(p => p.id === id(pad))) fail("UNSUPPORTED_PAD", undefined, id(pad));
    }
    const parents = new Map((await all("Pour")).map(item => [id(item), item]));
    const pours = (await all("Poured")).map(item => {
        const parent_id = state(item, "PourPrimitiveId");
        const parent = parents.get(parent_id);
        if (!parent || layer(parent) !== layer(item)) fail("INVALID_PARENT", undefined, id(item));
        return {
            id: id(item), parent_id, layer: layer(item), net: net(parent),
            fills: state(item, "PourFills").map(region => ({
                id: region.id, solid: region.fill, width: region.lineWidth,
                paths: read(region.path, "getSourceStrictComplex"),
            })),
        };
    });
    const source_after = await query("sys_FileManager", "getDocumentSource");
    if (!source_after) fail("EMPTY_RESULT");
    return {
        version, before: active, after: await identity(), source, source_after, pair, stack,
        coordinates_unit: "mil", x_positive: "right", y_positive: "up",
        pads, lines, arcs, vias, pours, errors: [],
    };
} catch (error) {
    return {version, errors: [{code: error?.code ?? "API_FAILED", method: error?.method, id: error?.id}]};
}
