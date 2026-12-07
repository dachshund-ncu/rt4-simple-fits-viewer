/* Benchmark-only instrumentation, loaded before viewer.js. */
"use strict";

const benchmark = window.rt4Benchmark = {timings: [], frames: new Map()};
function record(name, start, detail) {
    benchmark.timings.push({name, ms: performance.now() - start, detail});
}

function wrap(object, method, name, detail) {
    const original = object[method];
    object[method] = function (...args) {
        const start = performance.now();
        const result = original.apply(this, args);
        record(name, start, detail?.call(this, ...args));
        return result;
    };
}

wrap(DynamicSpectrum.prototype, "region", "normalization.bins");
wrap(DynamicSpectrum.prototype, "normalize", "color.update");
wrap(DynamicSpectrum.prototype, "drawColorbar", "color.colorbar");
wrap(DynamicSpectrum.prototype, "pixelBins", "heatmap.pixel_bins");
wrap(DynamicSpectrum.prototype, "paint", "heatmap.paint", function () { return this.frame.node.id; });
wrap(LinePlot.prototype, "paint", "line.paint", function () { return this.frame.node.id; });
wrap(HeatmapGL.prototype, "load", "heatmap.upload_submit", function () { return this.textureBytes; });

const frameDraw = PlotFrame.prototype.draw;
PlotFrame.prototype.draw = function () {
    const start = performance.now();
    const result = frameDraw.call(this);
    if (!this.rect) return result;
    const plot = this.node.scientificPlot;
    benchmark.frames.set(this.node.id, {
        rendering: this.canvas.width > 1, background: this.colors.surface,
        x: this.range.x[0], log: plot?.color?.logarithmic, palette: plot?.color?.palette[0],
        polarization: plot?.data?.polarization, selection: plot?.selection,
        marker: plot?.marker, traces: plot?.traces?.length, connected: plot?.traces?.[0]?.connected,
        name: plot?.traces?.[0]?.name,
    });
    record("frame.draw", start, this.node.id);
    return result;
};

const gpuTimer = new WeakMap();
const draw = HeatmapGL.prototype.draw;
HeatmapGL.prototype.draw = function (...args) {
    const gl = this.gl;
    if (!gpuTimer.has(gl)) gpuTimer.set(gl, gl.getExtension("EXT_disjoint_timer_query_webgl2"));
    const ext = gpuTimer.get(gl);
    let query;
    if (ext) {
        query = gl.createQuery();
        if (query) gl.beginQuery(ext.TIME_ELAPSED_EXT, query);
    }
    const start = performance.now();
    try {
        return draw.apply(this, args);
    } finally {
        record("heatmap.draw_submit", start, this.allocatedBytes);
        if (query) {
            gl.endQuery(ext.TIME_ELAPSED_EXT);
            let frames = 0;
            const collect = () => {
                if (gl.isContextLost()) return;
                if (gl.getQueryParameter(query, gl.QUERY_RESULT_AVAILABLE)) {
                    if (!gl.getParameter(ext.GPU_DISJOINT_EXT)) {
                        benchmark.timings.push({name: "heatmap.gpu_elapsed", ms: gl.getQueryParameter(query, gl.QUERY_RESULT) / 1e6});
                    }
                } else if (frames++ < 120) {
                    requestAnimationFrame(collect);
                    return;
                }
                gl.deleteQuery(query);
            };
            requestAnimationFrame(collect);
        }
    }
};

benchmark.stats = region => {
    const plot = document.getElementById("dynamic-spectrum-chart").scientificPlot;
    return dynamicColorScale.statistics(plot.data.amplitude, plot.data.color_rms, region);
};

benchmark.complete = async plot => {
    if (!plot.gpu) return null;
    const gl = plot.gpu.gl;
    const start = performance.now();
    plot.frame.full = true;
    plot.frame.draw();
    const fence = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0);
    if (!fence) return null;
    gl.flush();
    try {
        for (let frame = 0; frame < 60; frame++) {
            const status = gl.clientWaitSync(fence, 0, 0);
            if (status === gl.WAIT_FAILED) return null;
            if (status !== gl.TIMEOUT_EXPIRED) return performance.now() - start;
            await new Promise(resolve => requestAnimationFrame(resolve));
        }
        return null;
    } finally {
        gl.deleteSync(fence);
    }
};
