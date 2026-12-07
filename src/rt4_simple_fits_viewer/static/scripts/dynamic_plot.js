"use strict";

class DynamicSpectrum {
    constructor(node, options) {
        this.options = options;
        this.frame = new PlotFrame(node, {
            right: 83, grid: false,
            paint: frame => this.paint(frame),
            overlay: (frame, ink) => this.drawSelection(frame, ink),
            hover: point => this.hover(point),
            click: point => this.select(point),
            context: (point, event) => {
                const cell = this.hit(point);
                if (cell && Number.isFinite(this.sample(cell))) options.context?.(event, cell);
            },
            change: () => options.change?.(this.frame),
            error: options.error,
        });
        this.graphics = this.frame.layer("plot-graphics");
        node.prepend(this.graphics);
        this.scratch = {};
        const signal = this.frame.abort.signal;
        this.graphics.addEventListener("webglcontextlost", event => {
            event.preventDefault();
            this.contextLost = true;
            this.fallback("WebGL context lost");
            this.frame.schedule();
        }, {signal});
        this.graphics.addEventListener("webglcontextrestored", () => {
            this.contextLost = false;
            this.initializeGraphics();
            this.frame.schedule();
        }, {signal});
        this.initializeGraphics();
    }

    initializeGraphics() {
        try {
            this.gpu = new HeatmapGL(this.graphics, this.options.tileLimit);
            this.upload();
            this.frame.node.dataset.graphics = "webgl2";
            this.fallbackReason = null;
            this.graphics.hidden = false;
            this.canvas2d?.remove();
            this.canvas2d = this.bitmap = this.image = null;
        } catch (error) {
            this.fallback(error.message);
        }
    }

    upload() {
        if (this.data) this.gpu.load(this.data.amplitude, this.x.length, this.y.length);
    }

    fallback(reason) {
        this.gpu?.dispose();
        this.gpu = null;
        this.graphics.hidden = true;
        this.frame.node.dataset.graphics = "canvas2d";
        this.fallbackReason = reason;
        if (this.canvas2d) return;
        this.canvas2d = this.frame.layer("plot-graphics");
        this.frame.node.prepend(this.canvas2d);
        this.bitmap = this.canvas2d.getContext("2d");
        if (!this.bitmap) throw new Error("Graphics are unavailable. Enable browser graphics and reload the workspace.");
    }

    setData(data, x, labels) {
        this.data = data;
        this.x = x;
        this.y = data.velocity;
        this.xEdges = plotGeometry.edges(this.x);
        this.yEdges = plotGeometry.edges(this.y);
        this.lookup = null;
        this.statistics = null;
        if (this.gpu) {
            try {
                this.upload();
            } catch (error) {
                this.fallback(error.message);
            }
        } else if (!this.contextLost && this.graphics.getContext("webgl2")) {
            this.initializeGraphics();
        }
        this.frame.setDefaults({x: [this.xEdges[0], this.xEdges.at(-1)], y: [this.yEdges[0], this.yEdges.at(-1)]}, labels);
    }

    region() {
        const columns = plotGeometry.visibleBins(this.xEdges, this.frame.range.x);
        const channels = plotGeometry.visibleBins(this.yEdges, this.frame.range.y);
        return columns && channels ? {columns, channels} : null;
    }

    normalize(palette, logarithmic) {
        const region = this.region();
        const key = region && `${region.columns.join(",")}:${region.channels.join(",")}`;
        if (this.statistics?.key !== key) {
            const values = dynamicColorScale.statistics(this.data.amplitude, this.data.color_rms, region, this.scratch);
            this.statistics = {key, values};
        }
        this.color = {
            bounds: dynamicColorScale.bounds(this.statistics.values, logarithmic),
            palette: dynamicColorScale.palettes[palette], logarithmic,
        };
        this.frame.schedule();
    }

    setSelection(column, channel) {
        this.selection = {column, channel};
        this.frame.schedule(false);
    }

    hit(point) {
        const frame = this.frame;
        if (!this.data || !frame.inside(point)) return null;
        const column = plotGeometry.bin(this.xEdges, frame.x.fromPixel(point.x));
        const channel = plotGeometry.bin(this.yEdges, frame.y.fromPixel(point.y));
        return column >= 0 && channel >= 0 ? {column, channel} : null;
    }

    sample({column, channel}) {
        return this.data.amplitude[channel * this.x.length + column];
    }

    select(point) {
        const cell = this.hit(point);
        if (cell && Number.isFinite(this.sample(cell))) this.options.click?.(cell);
    }

    hover(point) {
        const cell = this.hit(point);
        if (!cell) return null;
        const value = this.sample(cell);
        return Number.isFinite(value) ? [
            `Time: ${this.data.mjd[cell.column]} MJD UTC`,
            `Velocity: ${this.y[cell.channel].toFixed(6)} km/s`,
            `Intensity: ${value}`,
        ] : null;
    }

    selectionGeometry() {
        const {column, channel} = this.selection ?? {};
        const {x, y} = this.frame;
        if (!x || !this.data || !Number.isInteger(column) || !Number.isInteger(channel) ||
            !(column >= 0 && column < this.x.length && channel >= 0 && channel < this.y.length)) return null;
        return {
            x: x.toPixel(this.x[column]), y: y.toPixel(this.y[channel]),
            left: x.toPixel(this.xEdges[column]), right: x.toPixel(this.xEdges[column + 1]),
            top: y.toPixel(this.yEdges[channel + 1]), bottom: y.toPixel(this.yEdges[channel]),
        };
    }

    drawSelection(frame, ctx) {
        const selected = this.selectionGeometry();
        if (!selected) return;
        const {x, y, left, right, top, bottom} = selected;
        const plot = frame.rect;
        for (const [color, width] of [["#111", 3.5], ["#fff", 1.5]]) {
            ctx.strokeStyle = color;
            ctx.lineWidth = width;
            ctx.beginPath();
            ctx.moveTo(x, plot.top);
            ctx.lineTo(x, plot.bottom);
            ctx.moveTo(plot.left, y);
            ctx.lineTo(plot.right, y);
            ctx.rect(left, top, right - left, bottom - top);
            ctx.stroke();
        }
    }

    pixelBins(frame) {
        const {pixelWidth, pixelHeight, scaleX, scaleY, rect, range} = frame;
        const key = [pixelWidth, pixelHeight, scaleX, scaleY, ...Object.values(rect), ...range.x, ...range.y].join(",");
        if (this.lookup?.key === key) return this.lookup;
        const x = new Int32Array(pixelWidth);
        const y = new Int32Array(pixelHeight);
        for (let i = 0; i < x.length; i++) {
            const point = (i + 0.5) / scaleX;
            x[i] = point < rect.left || point > rect.right ? -1 : plotGeometry.bin(this.xEdges, frame.x.fromPixel(point));
        }
        for (let i = 0; i < y.length; i++) {
            const point = (y.length - i - 0.5) / scaleY;
            y[i] = point < rect.top || point > rect.bottom ? -1 : plotGeometry.bin(this.yEdges, frame.y.fromPixel(point));
        }
        this.lookup = {x, y, key};
        return this.lookup;
    }

    paint(frame) {
        if (!this.color || !this.data) return;
        const bins = this.pixelBins(frame);
        if (this.gpu) {
            try {
                this.gpu.draw(frame, bins, this.xEdges, this.yEdges, this.region(), this.color);
            } catch (error) {
                this.fallback(error.message);
            }
        }
        if (!this.gpu) this.drawBitmap(frame, bins);
        this.drawColorbar(frame);
    }

    drawBitmap(frame, bins) {
        const {pixelWidth: width, pixelHeight: height} = frame;
        const canvas = this.canvas2d;
        if (canvas.width !== width || canvas.height !== height || !this.image) {
            canvas.width = width;
            canvas.height = height;
            this.image = this.bitmap.createImageData(width, height);
        }
        const {data} = this.image;
        data.fill(0);
        const {palette, logarithmic, bounds} = this.color;
        const [low, high] = logarithmic ? bounds.map(Math.log) : bounds;
        for (let y = 0; y < height; y++) {
            const row = bins.y[height - 1 - y];
            if (row < 0) continue;
            for (let x = 0; x < width; x++) {
                const column = bins.x[x];
                if (column < 0) continue;
                let value = this.data.amplitude[row * this.x.length + column];
                if (!Number.isFinite(value)) continue;
                if (logarithmic) value = value > 0 ? Math.log(value) : -Infinity;
                const fraction = Math.max(0, Math.min(1, (value - low) / (high - low)));
                let index = 1;
                while (index < palette.length - 1 && fraction > palette[index][0]) index++;
                const left = palette[index - 1];
                const right = palette[index];
                const t = (fraction - left[0]) / (right[0] - left[0]);
                const offset = (y * width + x) * 4;
                for (let c = 1; c <= 3; c++) data[offset + c - 1] = left[c] + t * (right[c] - left[c]);
                data[offset + 3] = 255;
            }
        }
        this.bitmap.putImageData(this.image, 0, 0);
    }

    drawColorbar(frame) {
        const {ink: ctx, rect: {top, bottom, right}} = frame;
        const {palette, logarithmic, bounds} = this.color;
        const x = right + 8;
        const width = 11;
        const gradient = ctx.createLinearGradient(x, bottom, x, top);
        for (const [stop, r, g, b] of palette) gradient.addColorStop(stop, `rgb(${r},${g},${b})`);
        ctx.fillStyle = gradient;
        ctx.fillRect(x, top, width, bottom - top);
        const [low, high] = logarithmic ? bounds.map(Math.log10) : bounds;
        const axis = plotGeometry.axis([low, high], bottom, top);
        const count = Math.max(2, Math.floor((bottom - top) / 42));
        let {values, step} = plotGeometry.ticks([low, high], count, logarithmic ? 1 : 0);
        if (values.length < 2) {
            values = [low, (low + high) / 2, high];
            step = (high - low) / 2;
        }
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillStyle = frame.colors.foreground;
        for (const value of values) {
            const label = logarithmic ? Number((10 ** value).toPrecision(6)).toString() : plotGeometry.label(value, step);
            ctx.fillText(label, x + width + 4, axis.toPixel(value), 43);
        }
        ctx.save();
        ctx.textAlign = "center";
        ctx.translate(frame.width - 6, (top + bottom) / 2);
        ctx.rotate(-Math.PI / 2);
        ctx.fillText(this.options.amplitudeLabel(this.data), 0, 0, bottom - top);
        ctx.restore();
    }

    dispose() {
        const gl = this.gpu?.gl ?? this.graphics.getContext("webgl2");
        this.frame.dispose();
        this.gpu?.dispose();
        // Release the backing surfaces even when a detached canvas is retained by the driver.
        this.graphics.width = this.graphics.height = 1;
        if (this.canvas2d) this.canvas2d.width = this.canvas2d.height = 1;
        gl?.getExtension("WEBGL_lose_context")?.loseContext();
        this.data = this.image = this.lookup = this.scratch = this.gpu = null;
        this.x = this.y = this.xEdges = this.yEdges = null;
    }
}
