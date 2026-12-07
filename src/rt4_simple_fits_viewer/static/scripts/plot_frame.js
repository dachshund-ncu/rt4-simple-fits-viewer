"use strict";

class PlotFrame {
    constructor(node, options) {
        this.node = node;
        this.options = options;
        this.abort = new AbortController();
        this.canvas = this.layer("plot-axes");
        this.overlay = this.layer("plot-overlay");
        this.ink = this.canvas.getContext("2d");
        this.overlayInk = this.overlay.getContext("2d");
        if (!this.ink || !this.overlayInk) throw new Error("Canvas drawing is unavailable. Enable graphics support and reload.");
        this.tooltip = document.createElement("div");
        this.tooltip.className = "plot-tooltip";
        this.tooltip.hidden = true;
        node.append(this.tooltip);
        this.mode = "zoom";
        this.manual = {};
        this.defaults = {x: [0, 1], y: [0, 1]};
        this.limits = {};
        this.range = {...this.defaults};
        this.labels = {};
        this.createToolbar();
        this.bindPointer();
        this.resize = new ResizeObserver(() => this.schedule());
        this.resize.observe(node);
        window.addEventListener("resize", () => this.schedule(), {signal: this.abort.signal});
    }

    layer(name) {
        const canvas = document.createElement("canvas");
        canvas.className = name;
        canvas.width = canvas.height = 1;
        canvas.setAttribute("aria-hidden", "true");
        this.node.append(canvas);
        return canvas;
    }

    createToolbar() {
        const bar = document.createElement("div");
        bar.className = "plot-tools";
        bar.setAttribute("role", "group");
        bar.setAttribute("aria-label", "Plot controls");
        const modes = new Map();
        const tools = [
            ["zoom", "Box zoom", "Box", () => this.setMode("zoom")],
            ["pan", "Pan", "Pan", () => this.setMode("pan")],
            ["in", "Zoom in", "+", () => this.zoom(0.8)],
            ["out", "Zoom out", "−", () => this.zoom(1.25)],
            ["reset", "Reset axes", "↺", () => this.reset()],
            ["image", "Download plot as PNG", "↓", () => this.download()],
        ];
        for (const [action, title, text, run] of tools) {
            const button = document.createElement("button");
            button.type = "button";
            button.title = title;
            button.setAttribute("aria-label", title);
            button.dataset.plotAction = action;
            button.textContent = text;
            button.addEventListener("click", run, {signal: this.abort.signal});
            bar.append(button);
            if (action === "zoom" || action === "pan") modes.set(action, button);
        }
        this.modes = modes;
        this.setMode(this.mode);
        this.node.append(bar);
    }

    setMode(mode) {
        this.mode = mode;
        this.node.dataset.plotMode = mode;
        for (const [key, button] of this.modes) button.setAttribute("aria-pressed", String(key === mode));
    }

    setDefaults(ranges, labels) {
        this.defaults = ranges;
        this.labels = labels;
        this.setRange({});
    }

    setRange(changes, notify = false) {
        for (const key of ["x", "y"]) {
            if (Object.hasOwn(changes, key)) {
                const range = changes[key];
                if (!range) delete this.manual[key];
                else if (range.every(Number.isFinite) && range[0] < range[1]) this.manual[key] = range;
            }
            this.range[key] = plotGeometry.fitRange(this.manual[key] ?? this.defaults[key], this.limits[key]);
        }
        this.schedule();
        if (notify) this.options.change?.(this);
    }

    reset() {
        this.setRange({x: null, y: null}, true);
    }

    layout() {
        const {clientWidth: width, clientHeight: height} = this.node;
        if (width < 2 || height < 2) return false;
        const ratio = Math.min(window.devicePixelRatio || 1, 3, 8192 / Math.max(width, height),
            Math.sqrt(8_000_000 / (width * height)));
        const pixelWidth = Math.max(1, Math.round(width * ratio));
        const pixelHeight = Math.max(1, Math.round(height * ratio));
        this.width = width;
        this.height = height;
        this.pixelWidth = pixelWidth;
        this.pixelHeight = pixelHeight;
        this.scaleX = pixelWidth / width;
        this.scaleY = pixelHeight / height;
        const left = Math.min(68, width / 4);
        const right = Math.max(left + 1, width - (this.options.right ?? 16));
        const top = Math.min(this.options.headerHeight?.(width, height) ?? 28, height / 3);
        const bottom = Math.max(top + 1, height - 43);
        this.rect = {left, top, right, bottom};
        this.x = plotGeometry.axis(this.range.x, left, right);
        this.y = plotGeometry.axis(this.range.y, bottom, top);
        for (const [canvas, ink] of [[this.canvas, this.ink], [this.overlay, this.overlayInk]]) {
            if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
            if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
            ink.setTransform(this.scaleX, 0, 0, this.scaleY, 0, 0);
        }
        const styles = getComputedStyle(this.node);
        this.colors = Object.fromEntries(["surface", "foreground", "muted", "plot-grid", "outline"].map(name =>
            [name, styles.getPropertyValue(`--${name}`).trim()]));
        return true;
    }

    schedule(full = true) {
        if (this.abort.signal.aborted) return;
        this.full ||= full;
        this.animation ??= requestAnimationFrame(() => {
            this.animation = null;
            try {
                this.draw();
            } catch (error) {
                this.options.error?.(error);
            }
        });
    }

    draw() {
        const full = this.full || !this.rect;
        this.full = false;
        if (full) {
            if (!this.layout()) return;
            this.ink.clearRect(0, 0, this.width, this.height);
            this.drawAxes();
            this.options.paint?.(this);
        }
        if (!this.rect) return;
        const ctx = this.overlayInk;
        ctx.clearRect(0, 0, this.width, this.height);
        this.clip(ctx);
        this.options.overlay?.(this, ctx);
        const drag = this.drag;
        if (drag?.moved && this.mode === "zoom") {
            const width = drag.point.x - drag.start.x;
            const height = drag.point.y - drag.start.y;
            ctx.fillStyle = "#738fbd33";
            ctx.strokeStyle = "#9bb8e8";
            ctx.lineWidth = 1;
            ctx.fillRect(drag.start.x, drag.start.y, width, height);
            ctx.strokeRect(drag.start.x, drag.start.y, width, height);
        }
        ctx.restore();
    }

    clip(ctx) {
        const {left, top, right, bottom} = this.rect;
        ctx.save();
        ctx.beginPath();
        ctx.rect(left, top, right - left, bottom - top);
        ctx.clip();
    }

    drawAxes() {
        const ctx = this.ink;
        const {left, right, top, bottom} = this.rect;
        ctx.font = "11px system-ui, sans-serif";
        ctx.lineWidth = 1;
        for (const key of ["x", "y"]) {
            const horizontal = key === "x";
            const axis = this.labels[key] ?? {};
            const count = Math.max(2, Math.floor(horizontal ? (right - left) / (axis.decimals ? 104 : 69) : (bottom - top) / 37));
            const ticks = axis.ticks?.(this.range[key], count) ?? plotGeometry.ticks(this.range[key], count);
            ctx.textAlign = horizontal ? "center" : "right";
            ctx.textBaseline = horizontal ? "top" : "middle";
            for (const value of ticks.values) {
                const position = this[key].toPixel(value);
                if (!Number.isFinite(position)) continue;
                ctx.strokeStyle = this.colors[this.options.grid === false ? "outline" : "plot-grid"];
                ctx.beginPath();
                if (horizontal) {
                    ctx.moveTo(position, this.options.grid === false ? bottom : top);
                    ctx.lineTo(position, bottom + 4);
                } else {
                    ctx.moveTo(left - 4, position);
                    ctx.lineTo(this.options.grid === false ? left : right, position);
                }
                ctx.stroke();
                ctx.fillStyle = this.colors.foreground;
                const text = axis.format?.(value) ?? plotGeometry.label(value, ticks.step, axis.decimals);
                ctx.fillText(text, horizontal ? position : left - 7, horizontal ? bottom + 7 : position,
                    horizontal ? Math.max(50, (right - left) / count) : left - 16);
            }
            ctx.save();
            ctx.fillStyle = this.colors.foreground;
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            if (horizontal) ctx.translate((left + right) / 2, this.height - 11);
            else {
                ctx.translate(10, (top + bottom) / 2);
                ctx.rotate(-Math.PI / 2);
            }
            ctx.fillText(axis.title ?? "", 0, 0, horizontal ? right - left : bottom - top);
            ctx.restore();
        }
        ctx.strokeStyle = this.colors.outline;
        ctx.strokeRect(left, top, right - left, bottom - top);
    }

    point(event) {
        const rect = this.node.getBoundingClientRect();
        return {x: event.clientX - rect.left, y: event.clientY - rect.top};
    }

    inside({x, y}) {
        const rect = this.rect;
        return Boolean(rect && x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom);
    }

    zoom(factor, point = null) {
        const ranges = Object.fromEntries(["x", "y"].map(key => {
            const [low, high] = this.range[key];
            const focus = point ? this[key].fromPixel(point[key]) : (low / 2 + high / 2);
            return [key, [focus + (low - focus) * factor, focus + (high - focus) * factor]];
        }));
        this.setRange(ranges, true);
    }

    showHover(point) {
        const lines = this.inside(point) && this.options.hover?.(point);
        this.tooltip.hidden = !lines;
        if (!lines) return;
        this.tooltip.textContent = lines.join("\n");
        this.tooltip.style.left = `${Math.max(0, Math.min(point.x + 14, this.width - this.tooltip.offsetWidth - 3))}px`;
        this.tooltip.style.top = `${Math.max(0, Math.min(point.y + 14, this.height - this.tooltip.offsetHeight - 3))}px`;
    }

    cancelZoom() {
        if (!this.drag || this.mode !== "zoom") return false;
        this.endDrag();
        this.schedule(false);
        return true;
    }

    endDrag() {
        const id = this.drag.id;
        this.drag = null;
        if (this.node.hasPointerCapture(id)) this.node.releasePointerCapture(id);
    }

    bindPointer() {
        const node = this.node;
        const signal = this.abort.signal;
        node.addEventListener("pointerdown", event => {
            const point = this.point(event);
            if (!this.inside(point) || event.button !== 0 || event.target.closest("button")) return;
            this.tooltip.hidden = true;
            this.drag = {id: event.pointerId, start: point, point, axes: {x: this.x, y: this.y}, ranges: {...this.range}};
            node.setPointerCapture(event.pointerId);
        }, {signal});
        node.addEventListener("click", event => {
            const point = this.point(event);
            if (!event.target.closest("button") && this.rect && point.y < this.rect.top) this.options.headerClick?.(point);
        }, {signal});
        node.addEventListener("pointermove", event => {
            const point = this.point(event);
            if (!this.drag) {
                this.showHover(point);
                return;
            }
            const drag = this.drag;
            if (event.pointerId !== drag.id) return;
            drag.point = point;
            drag.moved ||= Math.hypot(point.x - drag.start.x, point.y - drag.start.y) >= 4;
            if (!drag.moved) return;
            if (this.mode === "pan") {
                const ranges = Object.fromEntries(["x", "y"].map(key => {
                    const axis = drag.axes[key];
                    const shift = axis.fromPixel(drag.start[key]) - axis.fromPixel(point[key]);
                    return [key, drag.ranges[key].map(value => value + shift)];
                }));
                this.setRange(ranges);
            } else this.schedule(false);
        }, {signal});
        node.addEventListener("pointerup", event => {
            const drag = this.drag;
            if (!drag || drag.id !== event.pointerId) return;
            this.endDrag();
            if (!drag.moved) {
                this.options.click?.(this.point(event));
            } else if (this.mode === "zoom") {
                const {left, right, top, bottom} = this.rect;
                const ranges = {};
                for (const [key, low, high] of [["x", left, right], ["y", top, bottom]]) {
                    const bound = value => Math.max(low, Math.min(high, value));
                    const start = bound(drag.start[key]);
                    const finish = bound(drag.point[key]);
                    if (Math.abs(finish - start) >= 4) {
                        ranges[key] = [drag.axes[key].fromPixel(start), drag.axes[key].fromPixel(finish)].sort((a, b) => a - b);
                    }
                }
                this.setRange(ranges, true);
            } else this.options.change?.(this);
            this.schedule(false);
        }, {signal});
        for (const name of ["pointercancel", "lostpointercapture"]) node.addEventListener(name, () => {
            if (!this.drag) return;
            this.endDrag();
            if (this.mode === "pan") this.options.change?.(this);
            this.schedule(false);
        }, {signal});
        node.addEventListener("pointerleave", () => { this.tooltip.hidden = true; }, {signal});
        node.addEventListener("contextmenu", event => {
            const point = this.point(event);
            if (this.inside(point)) this.options.context?.(point, event);
        }, {signal});
        node.addEventListener("dblclick", event => {
            if (this.inside(this.point(event))) this.reset();
        }, {signal});
        node.addEventListener("wheel", event => {
            const point = this.point(event);
            if (!this.inside(point)) return;
            event.preventDefault();
            this.tooltip.hidden = true;
            const factor = Math.exp(Math.max(-0.4, Math.min(0.4, event.deltaY * 0.0025)));
            this.zoom(factor, point);
        }, {signal, passive: false});
    }

    download() {
        if (!this.rect) return;
        this.full = true;
        this.draw();
        const image = document.createElement("canvas");
        image.width = this.pixelWidth;
        image.height = this.pixelHeight;
        const ctx = image.getContext("2d");
        ctx.fillStyle = this.colors.surface;
        ctx.fillRect(0, 0, image.width, image.height);
        for (const layer of this.node.querySelectorAll("canvas")) ctx.drawImage(layer, 0, 0);
        image.toBlob(blob => {
            if (!blob || this.abort.signal.aborted) return;
            const url = URL.createObjectURL(blob);
            const link = document.createElement("a");
            link.href = url;
            link.download = `${this.node.id}.png`;
            link.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        });
    }

    dispose() {
        this.abort.abort();
        this.resize.disconnect();
        cancelAnimationFrame(this.animation);
        this.canvas.width = this.canvas.height = this.overlay.width = this.overlay.height = 1;
        this.node.replaceChildren();
    }
}
