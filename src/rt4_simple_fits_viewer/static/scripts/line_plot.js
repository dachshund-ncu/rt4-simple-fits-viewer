"use strict";

class LinePlot {
    constructor(node, options = {}) {
        this.options = options;
        this.traces = [];
        this.hidden = new Set();
        this.frame = new PlotFrame(node, {
            headerHeight: (width, height) => this.legendHeight(width, height),
            paint: frame => this.paint(frame),
            overlay: (frame, ink) => this.drawMarker(frame, ink),
            hover: point => this.hover(point),
            click: point => {
                const match = this.nearest(point);
                if (match) this.options.click?.(match.index);
            },
            error: options.error,
        });
        if (options.toggleLegend) {
            this.legendControls = document.createElement("div");
            this.legendControls.className = "plot-legend";
            this.legendControls.setAttribute("role", "group");
            this.legendControls.setAttribute("aria-label", "Curve visibility");
            this.legendControls.addEventListener("click", event => {
                const button = event.target.closest("button");
                if (button) this.toggleTrace(button.dataset.traceId);
            }, {signal: this.frame.abort.signal});
            this.legendButtons = new Map();
            node.append(this.legendControls);
        }
    }

    setData(traces, labels, showLegend, selection, fitIndices = null) {
        this.traces = traces;
        this.showLegend = showLegend;
        this.selection = selection;
        this.hidden = new Set(traces.filter(trace => this.hidden.has(trace.id)).map(trace => trace.id));
        this.fit(labels, fitIndices);
    }

    fit(labels = this.frame.labels, fitIndices = null) {
        let xMin = Infinity, xMax = -Infinity, yMin = Infinity, yMax = -Infinity;
        for (const trace of this.traces) {
            if (this.hidden.has(trace.id)) continue;
            const {x, y, error} = trace;
            xMin = Math.min(xMin, x[0]);
            xMax = Math.max(xMax, x.at(-1));
            const [first, last] = fitIndices ?? this.selection?.indices ?? [0, y.length - 1];
            for (let i = first; i <= last; i++) {
                if (!Number.isFinite(y[i])) continue;
                const spread = Number.isFinite(error?.[i]) ? error[i] : 0;
                yMin = Math.min(yMin, Math.max(-Number.MAX_VALUE, y[i] - spread));
                yMax = Math.max(yMax, Math.min(Number.MAX_VALUE, y[i] + spread));
            }
        }
        const selectedX = this.selection?.range;
        this.frame.limits.x = selectedX;
        this.frame.setDefaults({
            x: selectedX ?? (Number.isFinite(xMin) ? plotGeometry.expand([xMin, xMax], xMin === xMax ? 0 : 0.035) : [0, 1]),
            y: Number.isFinite(yMin) ? plotGeometry.expand([yMin, yMax]) : [0, 1],
        }, labels);
    }

    setMarker(marker) {
        this.marker = marker;
        this.frame.schedule(false);
    }

    setConnected(connected) {
        for (const trace of this.traces) trace.connected = connected;
        this.frame.schedule();
    }

    legendHeight(width, height) {
        this.legend = [];
        this.legendOverflow = 0;
        if (!this.showLegend || !this.traces.length) {
            this.updateLegendControls();
            return 32;
        }
        const ctx = this.frame.ink;
        ctx.font = "11px system-ui, sans-serif";
        const maxWidth = Math.max(50, width - 34);
        const maxRows = Math.max(1, Math.floor((height / 3 - 32) / 20));
        let x = 10;
        let row = 0;
        for (const trace of this.traces) {
            const boxWidth = Math.min(maxWidth, ctx.measureText(trace.name).width + 30);
            if (x + boxWidth > width - 10) {
                row++;
                x = 10;
            }
            if (row === maxRows) break;
            const right = x + boxWidth;
            this.legend.push({trace, x, y: 41 + row * 20, right});
            x = right + 8;
        }
        this.legendOverflow = this.traces.length - this.legend.length;
        this.updateLegendControls();
        return 32 + Math.min(row + 1, maxRows) * 20;
    }

    updateLegendControls() {
        if (!this.legendControls) return;
        const ids = new Set();
        for (const {trace, x, y, right} of this.legend) {
            ids.add(trace.id);
            let button = this.legendButtons.get(trace.id);
            if (!button) {
                button = document.createElement("button");
                button.type = "button";
                button.dataset.traceId = trace.id;
                this.legendButtons.set(trace.id, button);
                this.legendControls.append(button);
            }
            button.title = trace.name;
            button.setAttribute("aria-label", trace.name);
            button.setAttribute("aria-pressed", String(!this.hidden.has(trace.id)));
            button.style.cssText = `left:${x - 3}px;top:${y - 9}px;width:${right - x + 5}px`;
        }
        for (const [id, button] of this.legendButtons) {
            if (ids.has(id)) continue;
            button.remove();
            this.legendButtons.delete(id);
        }
    }

    toggleTrace(id) {
        if (this.hidden.has(id)) this.hidden.delete(id);
        else this.hidden.add(id);
        this.fit();
    }

    paint(frame) {
        const ctx = frame.ink;
        frame.clip(ctx);
        for (const trace of this.traces) {
            if (!this.hidden.has(trace.id)) this.drawTrace(frame, trace);
        }
        ctx.restore();
        ctx.font = "11px system-ui, sans-serif";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        for (const {x, y, right, trace} of this.legend) {
            ctx.globalAlpha = this.hidden.has(trace.id) ? 0.45 : 1;
            ctx.strokeStyle = ctx.fillStyle = trace.color;
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            if (trace.connected) {
                ctx.moveTo(x, y);
                ctx.lineTo(x + 19, y);
                ctx.stroke();
            }
            if (trace.points) {
                ctx.beginPath();
                ctx.arc(x + 9.5, y, 3, 0, Math.PI * 2);
                ctx.fill();
            }
            ctx.fillStyle = frame.colors.foreground;
            const available = right - x - 24;
            let label = trace.name;
            if (ctx.measureText(label).width > available) {
                const characters = Array.from(label);
                do {
                    characters.pop();
                    label = characters.join("") + "…";
                } while (characters.length && ctx.measureText(label).width > available);
            }
            ctx.fillText(label, x + 24, y);
        }
        ctx.globalAlpha = 1;
        if (this.legendOverflow) {
            ctx.fillStyle = frame.colors.muted;
            ctx.fillText(`+${this.legendOverflow} curves`, 6, 12);
        }
    }

    drawTrace(frame, {x, y, error, color, connected, points}) {
        const ctx = frame.ink;
        const [low, high] = frame.range.x;
        const first = Math.max(0, plotGeometry.boundary(x, low) - Number(connected));
        const end = Math.min(x.length, plotGeometry.boundary(x, high, true) + Number(connected));
        const xPixel = frame.x.toPixel;
        const yPixel = frame.y.toPixel;
        ctx.strokeStyle = ctx.fillStyle = color;
        if (connected) {
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            let started = false;
            for (let i = first; i < end; i++) {
                if (!Number.isFinite(y[i])) {
                    started = false;
                    continue;
                }
                if (started) ctx.lineTo(xPixel(x[i]), yPixel(y[i]));
                else ctx.moveTo(xPixel(x[i]), yPixel(y[i]));
                started = true;
            }
            ctx.stroke();
        }
        if (error) {
            ctx.save();
            ctx.globalAlpha = frame.errorOpacity;
            ctx.lineWidth = 1;
            ctx.beginPath();
            for (let i = first; i < end; i++) {
                if (!Number.isFinite(y[i]) || !Number.isFinite(error[i])) continue;
                const px = xPixel(x[i]);
                const top = yPixel(y[i] + error[i]);
                const bottom = yPixel(y[i] - error[i]);
                ctx.moveTo(px - 3, top);
                ctx.lineTo(px + 3, top);
                ctx.moveTo(px, top);
                ctx.lineTo(px, bottom);
                ctx.moveTo(px - 3, bottom);
                ctx.lineTo(px + 3, bottom);
            }
            ctx.stroke();
            ctx.restore();
        }
        if (points) {
            ctx.beginPath();
            for (let i = first; i < end; i++) {
                if (!Number.isFinite(y[i])) continue;
                const px = xPixel(x[i]);
                const py = yPixel(y[i]);
                ctx.moveTo(px + 3, py);
                ctx.arc(px, py, 3, 0, Math.PI * 2);
            }
            ctx.fill();
        }
    }

    drawMarker(frame, ctx) {
        if (!this.marker) return;
        const {x, y} = this.marker;
        if (!Number.isFinite(x) || !Number.isFinite(y)) return;
        ctx.fillStyle = "#ff53ac";
        ctx.strokeStyle = "#641239";
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.arc(frame.x.toPixel(x), frame.y.toPixel(y), 5.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
    }

    nearest(point) {
        const frame = this.frame;
        if (!frame.inside(point)) return null;
        let nearest = null;
        let best = 100;
        for (const trace of this.traces) {
            if (this.hidden.has(trace.id)) continue;
            const first = plotGeometry.boundary(trace.x, frame.x.fromPixel(point.x - 10));
            const end = plotGeometry.boundary(trace.x, frame.x.fromPixel(point.x + 10), true);
            for (let i = first; i < end; i++) {
                if (!Number.isFinite(trace.y[i])) continue;
                const dx = frame.x.toPixel(trace.x[i]) - point.x;
                const dy = frame.y.toPixel(trace.y[i]) - point.y;
                const distance = dx * dx + dy * dy;
                if (distance < best) {
                    best = distance;
                    nearest = {trace, index: i};
                }
            }
        }
        return nearest;
    }

    hover(point) {
        const match = this.nearest(point);
        if (!match) return null;
        const {trace, index} = match;
        return [
            trace.name,
            trace.mjd ? `Time: ${trace.mjd[index]} MJD UTC` : `Velocity: ${trace.x[index]} km/s`,
            `${trace.valueLabel ?? "Intensity"}: ${trace.y[index]}`,
            ...(Number.isFinite(trace.error?.[index]) ? [`${trace.errorLabel ?? "RMS"}: ${trace.error[index]}`] : []),
        ];
    }

    dispose() {
        this.frame.dispose();
        this.traces = [];
        this.legend = [];
        this.legendButtons?.clear();
        this.marker = null;
    }
}
