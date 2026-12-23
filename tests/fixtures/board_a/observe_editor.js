// lceda-pro invoke code body; use only on a CLI session opened by path to B01.
// Pass the CLI-opened .eprj3 path as projectPath. Read-only unless rebuild is true.
const pcb = "8549831a35e597f3";
const expected = {
    TX_P: { line: "aaddcabf4ddb2e20", y: 5.127 },
    TX_N: { line: "b47df379c1f5d6b7", y: 4.873 },
};
const requireB01 = (condition, detail) => {
    if (!condition) throw new Error(`B01: ${detail}`);
};
const mm = mil => mil * 0.0254;
const matchesMm = (mil, designMm) => typeof mil === "number" && Math.abs(mm(mil) - designMm) < 1e-6;
// Component pad getters round their returned coordinates and pad dimensions to 0.1 mil.
const matchesPadMm = (mil, designMm) => typeof mil === "number"
    && Math.abs(mil - designMm / 0.0254) <= 0.050001;

const projectPath = __CLI__.args?.projectPath;
requireB01(typeof projectPath === "string" && projectPath.endsWith("/SIPI_A_Uniform.eprj3"),
    "expected the explicit B01 folder project path");
const ready = await eda.dmt_Project.waitForReady(projectPath, 12000);
requireB01(ready, ready ? "" : `project not ready (${await eda.dmt_Project.getReadyState(projectPath)})`);
const tab = await eda.dmt_EditorControl.openDocument(pcb);
requireB01(tab && await eda.dmt_EditorControl.waitForDocumentReady(tab, 8000), "PCB not ready");
const active = await eda.dmt_SelectControl.getCurrentDocumentInfo();
requireB01(active?.uuid === pcb && active.documentType === 3, "wrong active document");

const lines = [];
for (const line of await eda.pcb_PrimitiveLine.getAll()) {
    const row = {
        id: await line.getState_PrimitiveId(), net: await line.getState_Net(),
        layer: await line.getState_Layer(), width: await line.getState_LineWidth(),
        start: [await line.getState_StartX(), await line.getState_StartY()],
        end: [await line.getState_EndX(), await line.getState_EndY()],
    };
    const spec = expected[row.net];
    requireB01(spec?.line === row.id && row.layer === 1 && matchesMm(row.width, 0.127)
        && matchesMm(row.start[0], 5) && matchesMm(row.end[0], 65)
        && matchesMm(row.start[1], spec.y) && matchesMm(row.end[1], spec.y),
    `unexpected line ${row.id}`);
    lines.push(row);
}
requireB01(lines.length === 2 && new Set(lines.map(line => line.net)).size === 2,
    "expected exactly two straight signal lines");

const pads = [];
for (const component of await eda.pcb_PrimitiveComponent.getAll()) {
    const componentId = await component.getState_PrimitiveId();
    const designator = await component.getState_Designator();
    const x = { J1: 5, J2: 65 }[designator];
    requireB01(x !== undefined, "unexpected component");
    for (const pad of await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(componentId)) {
        const number = await pad.getState_PadNumber();
        const row = {
            endpoint: `${designator}.${number}`, componentId,
            id: await pad.getState_PrimitiveId(), net: await pad.getState_Net(),
            layer: await pad.getState_Layer(), x: await pad.getState_X(), y: await pad.getState_Y(),
            shape: await pad.getState_Pad(),
        };
        const net = { "1": "TX_P", "2": "TX_N" }[number];
        requireB01(row.id && net && row.net === net && row.layer === 1
            && matchesPadMm(row.x, x) && matchesPadMm(row.y, expected[net].y)
            && row.shape[0] === "RECT" && matchesPadMm(row.shape[1], 0.500)
            && matchesPadMm(row.shape[2], 0.150) && row.shape[3] === 0,
        `invalid endpoint ${row.endpoint}`);
        pads.push(row);
    }
}
requireB01(pads.length === 4 && new Set(pads.map(pad => pad.endpoint)).size === 4,
    "expected four named endpoint pads");

const stackup = await eda.pcb_Layer.getStackup();
requireB01(stackup?.unit === "mil", "unrecognized physical stackup unit");
const stack = [5, 1, 361, 2].map(layerId => stackup.layers.find(layer => layer.layerId === layerId));
for (const [i, thickness] of [0.02032, 0.03556, 0.10160, 0.03556].entries()) {
    requireB01(matchesMm(stack[i]?.thickness, thickness), `stack row ${i} thickness mismatch`);
}
requireB01(stack[0].permittivity === 3.4 && stack[2].permittivity === 3.4
    && stack.every((layer, i) => i === 0 || stack[i - 1].zIndex < layer.zIndex),
"invalid stackup Dk or order");

const boundaries = await eda.pcb_PrimitivePour.getAll();
requireB01(boundaries.length === 1, "expected one L2 GND pour boundary");
const boundary = boundaries[0];
const parent = await boundary.getState_PrimitiveId();
requireB01(await boundary.getState_PourName() === "A_L2_GND" && await boundary.getState_Net() === "GND"
    && await boundary.getState_Layer() === 2, "unexpected reference boundary");

let saved = null;
const before = (await eda.pcb_PrimitivePoured.getAll()).length;
if (__CLI__.args?.rebuild === true) {
    const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    requireB01(doc?.uuid === pcb && doc.documentType === 3, "document changed before rebuilding");
    const rebuilt = await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
    requireB01(rebuilt.length === 1 && await rebuilt[0].getState_PourPrimitiveId() === parent,
        "editor did not rebuild the fixture parent");
    const after = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    requireB01(after?.uuid === pcb && after.documentType === 3, "document changed before saving");
    saved = await eda.pcb_Document.save();
    requireB01(saved === true, "editor reported a save failure");
}

const poured = [];
for (const item of await eda.pcb_PrimitivePoured.getAll()) {
    poured.push({
        id: await item.getState_PrimitiveId(), parent: await item.getState_PourPrimitiveId(),
        layer: await item.getState_Layer(), fills: await item.getState_PourFills(),
    });
}
return { pcb, geometryUnit: "mil", lines, pads, stackupUnit: stackup.unit, stack,
    boundary: { id: parent, net: "GND", layer: 2 }, before, saved, poured };
