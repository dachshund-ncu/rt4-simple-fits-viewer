"use strict";

// Plotly's calculated heatmap axes describe the exact displayed cell boundaries.
const heatmapInteraction = {
    hit(plot, event) {
        const grid = plot.calcdata?.[0]?.[0];
        const layout = plot._fullLayout;
        if (!grid || !layout) return null;
        const rect = plot.getBoundingClientRect();
        const binAt = (edges, axis, offset) => {
            const pixel = offset - axis._offset;
            if (pixel < 0 || pixel > axis._length) return -1;
            const value = axis.p2d(pixel);
            if (!(value >= edges[0] && value <= edges.at(-1))) return -1;
            let first = 0;
            let last = edges.length - 1;
            while (last - first > 1) {
                const mid = Math.floor((first + last) / 2);
                if (edges[mid] <= value) first = mid;
                else last = mid;
            }
            return first;
        };
        const column = binAt(grid.x, layout.xaxis, event.clientX - rect.left);
        const channel = binAt(grid.y, layout.yaxis, event.clientY - rect.top);
        return column >= 0 && channel >= 0 ? {column, channel} : null;
    },

    shapes(plot, column, channel) {
        const edges = plot.calcdata?.[0]?.[0];
        if (!edges || column < 0 || channel === null) return [];
        const {x, y} = plot.data[0];
        const outlines = [
            {type: "line", x0: x[column], x1: x[column], y0: 0, y1: 1, yref: "paper"},
            {type: "line", x0: 0, x1: 1, y0: y[channel], y1: y[channel], xref: "paper"},
            {type: "rect", x0: edges.x[column], x1: edges.x[column + 1],
                y0: edges.y[channel], y1: edges.y[channel + 1]},
        ];
        return [
            ...outlines.map(shape => ({...shape, line: {color: "#111", width: 3.5}})),
            ...outlines.map((shape, index) => ({
                ...shape, name: index === 2 ? "selected-cell" : "selection-crosshair",
                line: {color: "#fff", width: 1.5},
            })),
        ];
    },
};

// The viewport is in rendered cells, including irregular times and duplicate-epoch ordinals.
heatmapInteraction.visibleRegion = function (plot) {
    const edges = plot.calcdata?.[0]?.[0];
    const layout = plot._fullLayout;
    if (!edges || !layout) return null;

    function visibleBins(axisEdges, range) {
        const [low, high] = [...range].sort((a, b) => a - b);
        if (high <= axisEdges[0] || low >= axisEdges.at(-1)) return null;
        const boundary = (value, includeEqual) => {
            let first = 0;
            let last = axisEdges.length;
            while (first < last) {
                const mid = Math.floor((first + last) / 2);
                if (axisEdges[mid] < value || (includeEqual && axisEdges[mid] === value)) first = mid + 1;
                else last = mid;
            }
            return first;
        };
        return [Math.max(0, boundary(low, true) - 1), Math.min(axisEdges.length - 2, boundary(high, false) - 1)];
    }

    const columns = visibleBins(edges.x, layout.xaxis.range);
    const channels = visibleBins(edges.y, layout.yaxis.range);
    return columns && channels ? {columns, channels} : null;
};

heatmapInteraction.selectionRange = function (plot, axis, [first, last]) {
    const edges = plot.calcdata?.[0]?.[0]?.[axis];
    return edges && [edges[first], edges[last + 1]];
};

heatmapInteraction.bindContextMenu = function (plot, openMenu, signal) {
    // Plotly's mouse handler can count right clicks towards its double-click zoom reset.
    plot.addEventListener("mousedown", event => {
        if (event.button === 2) event.stopPropagation();
    }, {capture: true, signal});
    plot.addEventListener("contextmenu", openMenu, {signal});
};

const logarithmicMatrices = new WeakMap();

heatmapInteraction.colorTrace = function (matrix, bounds, logarithmic, palette) {
    const [lower, upper] = bounds;
    let z = matrix;
    let tickvals = null;
    let ticktext = null;
    let zmin = lower;
    let zmax = upper;
    if (logarithmic) {
        if (!logarithmicMatrices.has(matrix)) {
            logarithmicMatrices.set(matrix, matrix.map(row => row.map(sample => {
                if (!Number.isFinite(sample)) return null;
                // Nonpositive cells use the first palette color, with native signed hover values.
                return sample > 0 ? Math.log10(sample) : -324;
            })));
        }
        z = logarithmicMatrices.get(matrix);
        zmin = Math.log10(lower);
        zmax = Math.log10(upper);
        const first = Math.ceil(zmin);
        const last = Math.floor(zmax);
        const step = Math.max(1, Math.ceil((last - first) / 6));
        tickvals = [];
        for (let power = first; power <= last; power += step) tickvals.push(power);
        if (tickvals.length < 2) tickvals = [zmin, (zmin + zmax) / 2, zmax];
        ticktext = tickvals.map(power => Number((10 ** power).toPrecision(6)).toString());
    }
    const value = logarithmic ? "customdata" : "z";
    const colorscale = dynamicColorScale.palettes[palette].map(([position, ...rgb]) =>
        [position, `rgb(${rgb.join(",")})`]);
    return {
        z, zmin, zmax, zauto: false, colorscale,
        customdata: logarithmic ? matrix : null,
        hovertemplate: `Time: %{x}<br>Velocity: %{y} km/s<br>Intensity: %{${value}}<extra></extra>`,
        colorbar: {tickmode: logarithmic ? "array" : "auto", tickvals, ticktext, tickformat: ".6~g"},
    };
};

heatmapInteraction.updateColor = function (plot, current, previous) {
    const update = {
        zmin: current.zmin, zmax: current.zmax, "colorbar.tickmode": current.colorbar.tickmode,
        "colorbar.tickvals": [current.colorbar.tickvals], "colorbar.ticktext": [current.colorbar.ticktext],
    };
    if (current.z !== previous.z) {
        Object.assign(update, {
            z: [current.z], customdata: [current.customdata], hovertemplate: current.hovertemplate,
        });
    }
    if (current.colorscale.join() !== previous.colorscale.join()) update.colorscale = [current.colorscale];
    return Plotly.restyle(plot, update, [0]);
};

function cancelPlotlyBoxZoom(plot) {
    const box = plot.querySelectorAll(".zoombox, .zoombox-corners");
    if (!plot._dragging || !box.length) return false;
    // Let Plotly release its drag listeners without committing the rectangle.
    plot._dragging = false;
    document.dispatchEvent(new MouseEvent("mouseup", {bubbles: true}));
    box.forEach(element => element.remove());
    return true;
}
