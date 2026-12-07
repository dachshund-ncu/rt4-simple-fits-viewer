"use strict";

const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {resolve} = require("node:path");
const {test} = require("node:test");
const {runInThisContext} = require("node:vm");

const source = resolve(__dirname, "../src/rt4_simple_fits_viewer/static/scripts/plot_geometry.js");
const geometry = runInThisContext(readFileSync(source, "utf8") + "\nplotGeometry");

test("projects zoomed UTC MJD and reversed screen velocity in double precision", () => {
    const mjd = 59700.123456789;
    const x = geometry.axis([mjd, mjd + 0.00001], 73, 600);
    const y = geometry.axis([-7, 11], 350, 16);
    const sample = mjd + 0.000001;
    assert.equal(x.fromPixel(x.toPixel(sample)), sample);
    assert.ok(x.toPixel(sample) > 73 && x.toPixel(sample) < 600);
    assert.equal(y.toPixel(-7), 350);
    assert.equal(y.toPixel(11), 16);
    assert.ok(Math.abs(y.fromPixel(y.toPixel(8.125)) - 8.125) < 1e-12);
});

test("hits irregular cells and counts only bins overlapping the viewport", () => {
    const edges = geometry.edges([59000, 59002, 59010]);
    assert.deepEqual([...edges], [58999, 59001, 59006, 59014]);
    assert.equal(geometry.bin(edges, 58999), 0);
    assert.equal(geometry.bin(edges, 59001), 1);
    assert.equal(geometry.bin(edges, 59014), 2);
    assert.equal(geometry.bin(edges, 59014.001), -1);
    assert.deepEqual(geometry.visibleBins(edges, [59001, 59006]), [1, 1]);
    assert.deepEqual(geometry.visibleBins(edges, [59001, 59006.1]), [1, 2]);
    assert.equal(geometry.visibleBins(edges, [58000, 58999]), null);
    assert.deepEqual([...geometry.edges([59200])], [59199.5, 59200.5]);
    assert.deepEqual([...geometry.edges([1, 2, 3])], [0.5, 1.5, 2.5, 3.5]);
});

test("pan and zoom respect explicit bounds while ticks remain in the viewport", () => {
    assert.deepEqual(geometry.fitRange([-2, 1], [0, 5]), [0, 3]);
    assert.deepEqual(geometry.fitRange([3, 7], [0, 5]), [1, 5]);
    assert.deepEqual(geometry.fitRange([-9, 7], [0, 5]), [0, 5]);
    assert.deepEqual(geometry.fitRange([-9, 7]), [-9, 7]);
    assert.deepEqual(geometry.ticks([-1.1, 2.8], 4).values, [-1, 0, 1, 2]);
    assert.equal(geometry.label(59123.000001, 0.000001, 4), "59123.0000010");
});
