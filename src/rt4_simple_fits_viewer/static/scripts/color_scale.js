"use strict";

const dynamicColorScale = (() => {
    const palettes = {
        Jet: [[0, 0, 0, 100], [.15, 0, 50, 255], [.35, 0, 255, 255],
            [.65, 255, 255, 0], [.85, 255, 30, 0], [1, 100, 0, 0]],
        Grayscale: [[0, 0, 0, 0], [1, 255, 255, 255]],
        Thermal: [[0, 0, 0, 50], [.15, 20, 0, 120], [.33, 200, 30, 140],
            [.6, 255, 100, 0], [.85, 255, 255, 40], [1, 255, 255, 255]],
        Polar: [[0, 50, 255, 255], [.18, 10, 70, 255], [.28, 10, 10, 190],
            [.5, 0, 0, 0], [.72, 190, 10, 10], [.82, 255, 70, 10], [1, 255, 255, 50]],
        Hot: [[0, 50, 0, 0], [.2, 180, 10, 0], [.4, 245, 50, 0],
            [.6, 255, 150, 10], [.8, 255, 255, 50], [1, 255, 255, 255]],
        Cold: [[0, 0, 0, 50], [.2, 0, 10, 180], [.4, 0, 50, 245],
            [.6, 10, 150, 255], [.8, 50, 255, 255], [1, 255, 255, 255]],
    };

    function nth(samples, length, rank) {
        let start = 0;
        let end = length - 1;
        while (start < end) {
            const pivot = samples[Math.floor((start + end) / 2)];
            let lower = start;
            let upper = end;
            for (let i = start; i <= upper;) {
                const sample = samples[i];
                if (sample < pivot) {
                    samples[i++] = samples[lower];
                    samples[lower++] = sample;
                } else if (sample > pivot) {
                    samples[i] = samples[upper];
                    samples[upper--] = sample;
                } else {
                    i++;
                }
            }
            if (rank < lower) end = lower - 1;
            else if (rank > upper) start = upper + 1;
            else return pivot;
        }
        return samples[start];
    }

    function statistics(matrix, rms, region, scratch = null) {
        if (!region) return null;
        const {columns: [first, last], channels: [bottom, top]} = region;
        let noise = 0;
        let count = 0;
        for (let column = first; column <= last; column++) {
            if (Number.isFinite(rms[column]) && rms[column] >= 0) {
                count++;
                noise += (rms[column] - noise) / count;
            }
        }
        const capacity = (last - first + 1) * (top - bottom + 1);
        const Type = matrix instanceof Float32Array ? Float32Array : Float64Array;
        const reusable = scratch && capacity * Type.BYTES_PER_ELEMENT <= 8 * 1024 * 1024;
        const samples = reusable && scratch.buffer instanceof Type && scratch.buffer.length >= capacity
            ? scratch.buffer : new Type(capacity);
        if (reusable) scratch.buffer = samples;
        let size = 0;
        for (let row = bottom; row <= top; row++) {
            for (let column = first; column <= last; column++) {
                const sample = matrix[row * rms.length + column];
                if (Number.isFinite(sample)) samples[size++] = sample;
            }
        }
        if (!size) return null;
        return {noise, percentile: nth(samples, size, size - 1 - Math.floor(size / 1000))};
    }

    function bounds(stats, logarithmic) {
        const fallback = logarithmic ? [0.1, 1] : [0, 1];
        if (!stats) return fallback;
        let lower = 2 * stats.noise;
        let upper = stats.percentile;
        if (logarithmic && lower === 0) lower = upper > 0 ? Math.max(upper * 1e-3, 1e-280) : fallback[0];
        if (upper <= lower || (logarithmic && Math.log10(upper) <= Math.log10(lower))) {
            upper = lower + Math.max(lower * 0.1, 1e-12);
        }
        const span = upper - lower;
        return upper < 1e250 && span > 1e-280 && span < 1e250 && (!lower || Number.isFinite(upper / lower))
            ? [lower, upper] : fallback;
    }

    return {palettes, statistics, bounds};
})();
