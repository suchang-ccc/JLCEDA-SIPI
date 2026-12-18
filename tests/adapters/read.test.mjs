// Run with node --test tests/adapters/read.test.mjs. No editor is started.
import {readFileSync} from "node:fs";
import {test} from "node:test";
import assert from "node:assert/strict";

const AsyncFunction = (async function () {}).constructor;
const file = new URL("../../src/jlceda_sipi/adapters/jlceda/read.js", import.meta.url);
const run = new AsyncFunction("eda", "__CLI__", readFileSync(file, "utf8"));
const pair = {
    p: {net: "P'\";throw Error(1);//", from_pad: "J1.1", to_pad: "J2.1"},
    n: {net: "N", from_pad: "J1.2", to_pad: "J2.2"},
};
const request = {args: {uuid: "doc-a", pair}};
const primitive = values => Object.fromEntries(
    Object.entries(values).map(([key, value]) => ["getState_" + key, () => value]),
);
const collection = (...items) => ({getAll: async () => items});

function fakeEditor() {
    const doc = {uuid: "doc-a", documentType: 3, parentProjectUuid: "project", tabId: "tab"};
    const components = ["J1", "J2"].map(ref => primitive({PrimitiveId: ref, Designator: ref}));
    const lines = [pair.p.net, pair.n.net, "other"].map(Net => primitive({
        Net, PrimitiveId: Net, Layer: 1, LineWidth: 5, PrimitiveLock: false,
        StartX: 0, StartY: 5, EndX: 5, EndY: 5,
    }));
    return {
        sys_Environment: {getEditorCurrentVersion: () => "4.1.mock"},
        sys_FileManager: {getDocumentSource: async () => "synthetic source"},
        dmt_SelectControl: {getCurrentDocumentInfo: async () => doc},
        pcb_Layer: {getStackup: async () => ({layers: [], unit: "mm"})},
        pcb_PrimitiveLine: collection(...lines),
        pcb_PrimitiveArc: collection(), pcb_PrimitiveVia: collection(), pcb_PrimitivePad: collection(),
        pcb_PrimitiveComponent: {
            ...collection(...components),
            getAllPinsByPrimitiveId: async ref => [pair.p.net, pair.n.net].map((Net, i) => primitive({
                Net, PadNumber: String(i + 1), ParentComponentPrimitiveId: ref,
                PrimitiveId: ref + "-" + i, Layer: 1, X: 0, Y: 5,
                Pad: ["RECT", 4, 5, 0], Rotation: 0, Hole: null, SpecialPad: [],
            })),
        },
        pcb_PrimitivePour: collection(primitive({PrimitiveId: "parent", Layer: 2, Net: "GND"})),
        pcb_PrimitivePoured: collection(primitive({
            PrimitiveId: "poured", PourPrimitiveId: "parent", Layer: 2,
            PourFills: [{id: "region", fill: true, lineWidth: 0, path: {
                getSourceStrictComplex: () => [["R", 1, 2, 3, 4, 0, 0]],
            }}],
        })),
    };
}

test("read-only surface; arbitrary net names are data", async () => {
    const value = await run(fakeEditor(), request);
    assert.deepEqual(value.errors, []);
    assert.deepEqual(value.lines.map(line => line.net), [pair.p.net, pair.n.net]);
    assert.deepEqual(value.pads.map(pin => pin.endpoint), ["J1.1", "J1.2", "J2.1", "J2.2"]);
    assert.equal(value.pours[0].net, "GND");
    assert.equal(value.pours[0].parent_id, "parent");
    assert.equal(value.pours[0].fills[0].paths[0][0], "R");
});

test("report missing Beta method and version", async () => {
    const eda = fakeEditor();
    delete eda.pcb_Layer;
    const value = await run(eda, request);
    assert.equal(value.errors[0].method, "pcb_Layer.getStackup");
    assert.equal(value.version, "4.1.mock");
});

test("stop on change between primitive queries", async () => {
    const eda = fakeEditor();
    const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    eda.pcb_PrimitiveArc.getAll = async () => {
        doc.uuid = "doc-b";
        return [];
    };
    assert.equal((await run(eda, request)).errors[0].code, "WRONG_BOARD");
});

test("return both source observations for strict Python validation", async () => {
    const eda = fakeEditor();
    let n = 0;
    eda.sys_FileManager.getDocumentSource = async () => String(++n);
    const value = await run(eda, request);
    assert.deepEqual([value.source, value.source_after], ["1", "2"]);
});

test("discard a read that lost its final source", async () => {
    const eda = fakeEditor();
    let n = 0;
    eda.sys_FileManager.getDocumentSource = async () => n++ ? undefined : "first";
    assert.equal((await run(eda, request)).errors[0].code, "EMPTY_RESULT");
});
