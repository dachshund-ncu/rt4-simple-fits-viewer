"use strict";

const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {resolve} = require("node:path");
const {test} = require("node:test");
const {runInThisContext} = require("node:vm");

const source = resolve(__dirname, "../src/rt4_simple_fits_viewer/static/scripts/science_arrays.js");
const {decode} = runInThisContext(readFileSync(source, "utf8") + "\nscienceArrays");
const expected = {kind: "dynamic", datasetId: "dataset", revision: "revision", polarization: "V",
    observationIds: ["a", "b"]};

function packet(change = () => {}) {
    const header = {
        version: 1, kind: "dynamic", dataset_id: "dataset", revision: "revision",
        byte_order: "little", layout: "C", missing: "nonfinite",
        arrays: [
            {name: "velocity", dtype: "<f8", shape: [3], offset: 0},
            {name: "mjd", dtype: "<f8", shape: [2], offset: 24},
            {name: "amplitude", dtype: "<f4", shape: [3, 2], offset: 40},
            {name: "color_rms", dtype: "<f8", shape: [2], offset: 64},
        ],
        data: {dimensions: ["velocity", "observation"], observation_ids: ["a", "b"], polarization: "V"},
    };
    change(header);
    const json = new TextEncoder().encode(JSON.stringify(header));
    const first = Math.ceil((8 + json.length) / 8) * 8;
    const buffer = new ArrayBuffer(first + 80);
    const bytes = new Uint8Array(buffer);
    bytes.set([82, 84, 52, 66]);
    bytes.set(json, 8);
    const view = new DataView(buffer);
    view.setUint32(4, json.length, true);
    [-1, 0, 1, 59701.123456789, 59701.123457789].forEach((value, i) => view.setFloat64(first + i * 8, value, true));
    [1, 2, NaN, 4, -5, 6].forEach((value, i) => view.setFloat32(first + 40 + i * 4, value, true));
    [0.125, 0.375].forEach((value, i) => view.setFloat64(first + 64 + i * 8, value, true));
    return buffer;
}

test("decodes aligned numerical views with the scientific matrix orientation", () => {
    const buffer = packet();
    const decoded = decode(buffer, expected);
    assert.ok(decoded.amplitude instanceof Float32Array);
    assert.ok(decoded.velocity instanceof Float64Array);
    assert.deepEqual([...decoded.velocity], [-1, 0, 1]);
    assert.deepEqual([...decoded.amplitude], [1, 2, NaN, 4, -5, 6]);
    assert.deepEqual([...decoded.mjd], [59701.123456789, 59701.123457789]);
    assert.deepEqual([...decoded.color_rms], [0.125, 0.375]);
    if (new Uint8Array(new Uint16Array([1]).buffer)[0] === 1) assert.equal(decoded.amplitude.buffer, buffer);
});

test("rejects malformed, truncated and inconsistent packets", () => {
    const base = packet();
    const corruptions = [
        base.slice(0, -1), base.slice(0, 7),
        packet(header => { header.arrays[2].shape = [2, 3]; }),
        packet(header => { header.arrays[2].shape = [3, Number.MAX_SAFE_INTEGER]; }),
        packet(header => { header.arrays[2].dtype = "<i4"; }),
        packet(header => { header.arrays[3].offset = 62; }),
        packet(header => { header.version = 2; }),
        packet(header => { header.byte_order = "big"; }),
        packet(header => { header.data.observation_ids.reverse(); }),
        packet(header => { header.data.polarization = "I"; }),
        packet(header => { header.data.mjd = []; }),
    ];
    for (const payload of corruptions) assert.throws(() => decode(payload, expected), /invalid/);
    assert.throws(() => decode(base, {...expected, revision: "old"}), /dataset changed/);
});

function analysisPacket(kind, fields, change = () => {}) {
    let size = 0;
    const arrays = fields.map(([name, count]) => {
        const entry = {name, dtype: "<f8", shape: [count], offset: size};
        size += count * 8;
        return entry;
    });
    const data = {
        observation_ids: ["a", "b"],
        epoch_range: {first: {id: "a"}, last: {id: "b"}, first_epoch: 2, last_epoch: 3},
    };
    if (kind === "integrated") {
        data.channel_bounds = [40, 45];
        data.sampled_channels = [41, 44];
    }
    const header = {kind, version: 1, dataset_id: "dataset", revision: "revision",
        byte_order: "little", layout: "C", missing: "nonfinite", arrays, data};
    change(header);
    const json = new TextEncoder().encode(JSON.stringify(header));
    const start = Math.ceil((8 + json.length) / 8) * 8;
    const buffer = new ArrayBuffer(start + size);
    new Uint8Array(buffer).set([82, 84, 52, 66]);
    new Uint8Array(buffer).set(json, 8);
    const view = new DataView(buffer);
    view.setUint32(4, json.length, true);
    for (let offset = 0; offset < size; offset += 8) view.setFloat64(start + offset, offset / 8 + 0.125, true);
    return buffer;
}

for (const kind of ["average", "diagnostics", "integrated"]) {
    test(`validates ${kind} dimensions, revision and explicit scientific range`, () => {
        const polarizations = ["I", "V", "LHC", "RHC"];
        const fields = kind === "average" ? [["velocity", 3]] : [["mjd", 2]];
        if (kind !== "diagnostics") fields.push(...polarizations.map(pol => [`amplitude.${pol}`, kind === "average" ? 3 : 2]));
        fields.push(...polarizations.map(pol => [`rms.${pol}`, kind === "average" ? 1 : 2]));
        if (kind === "diagnostics") fields.push(["tsys", 2]);
        if (kind === "integrated") fields.push(["velocity_start", 2], ["velocity_end", 2]);
        const range = {...expected, kind, firstEpoch: 2, lastEpoch: 3, lower: 40, upper: 45};
        const packet = analysisPacket(kind, fields);
        const data = decode(packet, range);
        assert.deepEqual(data.observation_ids, ["a", "b"]);
        assert.equal(data.rms.I.length, kind === "average" ? 1 : 2);
        assert.equal((data.velocity ?? data.mjd)[0], 0.125);
        assert.throws(() => decode(packet.slice(0, -1), range), /invalid/);
        assert.throws(() => decode(packet, {...range, revision: "expired"}), /dataset changed/);
        assert.throws(() => decode(packet, {...range, firstEpoch: 1}), /invalid/);
        assert.throws(() => decode(analysisPacket(kind, fields, header => {
            header.arrays.at(-1).shape = [fields.at(-1)[1] + 1];
        }), range), /invalid/);
        if (kind === "integrated") assert.throws(() => decode(packet, {...range, upper: 46}), /invalid/);
    });
}
