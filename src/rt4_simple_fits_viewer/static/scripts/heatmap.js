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
