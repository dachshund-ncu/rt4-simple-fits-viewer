/* Benchmark-only instrumentation, loaded after Plotly and before viewer.js. */
"use strict";

const benchmark = window.rt4Benchmark = {timings: []};
function record(name, start, detail) {
    benchmark.timings.push({name, ms: performance.now() - start, detail});
}

const originalJson = Response.prototype.json;
Response.prototype.json = async function () {
    if (!this.ok || !this.url.includes("/api/datasets/")) return originalJson.call(this);
    const kind = this.url.includes("dynamic-spectrum") ? "matrix"
        : this.url.includes("light-curve") ? "light"
        : this.url.includes("/observations/") ? "spectrum" : "manifest";
    const text = await this.text();
    const start = performance.now();
    const data = JSON.parse(text);
    record("json.parse", start, kind);
    return data;
};

function wrap(object, method, name, detail) {
    const original = object[method];
    object[method] = function (...args) {
        const start = performance.now();
        const result = original.apply(this, args);
        const finish = () => record(name, start, detail(...args));
        if (result?.then) result.then(finish, () => {});
        else finish();
        return result;
    };
}

for (const method of ["react", "restyle", "relayout"]) {
    wrap(Plotly, method, `plotly.${method}`, node => node.id);
}
wrap(heatmapInteraction, "visibleRegion", "normalization.bins", () => null);
wrap(heatmapInteraction, "colorTrace", "color.trace", (_, bounds, logarithmic) => logarithmic);
wrap(heatmapInteraction, "updateColor", "color.update", () => null);

benchmark.stats = (region) => {
    const parsed = document.getElementById("dynamic-spectrum-chart").data[0];
    const native = parsed.customdata ?? parsed.z;
    const rms = new Array(parsed.x.length).fill(1);
    // RMS timing depends on the number of epochs and uses finite RMS values.
    return dynamicColorScale.statistics(native, rms, region);
};

benchmark.visibleRegion = (plot) => heatmapInteraction.visibleRegion(plot);
